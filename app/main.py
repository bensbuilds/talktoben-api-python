"""FastAPI application, routes, and CORS middleware."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from openai import AsyncOpenAI

from app.chat.providers import OpenAICompleter, StubCompleter, sse_pack, validate_chat_request
from app.config import Settings, get_settings
from app.content import load_content
from app.content.loader import Bundle
from app.content.store import ContentStore, watch
from app.models import AskBenRequest, ChatRequest, ErrorBody, Health, Profile

logger = logging.getLogger("talktoben")

# Upload size cap for audio sent to transcription (25 MiB).
MAX_AUDIO_BYTES = 25 * 1024 * 1024

# Serializes appends to the JSONL logs. Writes run in worker threads, so two
# requests could otherwise interleave their lines.
_jsonl_lock = threading.Lock()


def _setup_logging(settings: Settings) -> None:
    """Configure root logging from settings."""
    level = getattr(logging, settings.log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(message)s" if settings.log_format == "json" else "%(levelname)s %(message)s",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Load content and the chat completer at startup, then watch S3 for updates."""
    settings = get_settings()
    _setup_logging(settings)
    bundle = load_content(
        bucket=settings.content_s3_bucket,
        region=settings.aws_region,
        content_dir=settings.content_dir,
    )
    store = ContentStore(bundle)
    provider = settings.resolved_provider()
    completer: OpenAICompleter | StubCompleter
    if provider == "openai":
        completer = OpenAICompleter(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            max_output_tokens=settings.openai_max_output_tokens,
            content=store,
        )
    else:
        completer = StubCompleter()
    app.state.settings = settings
    app.state.content = store
    app.state.completer = completer
    logger.info(
        "ready provider=%s content=%s revision=%s audiences=%s",
        provider,
        bundle.source,
        bundle.revision,
        len(bundle.audiences),
    )
    watcher = None
    bucket = settings.content_s3_bucket.strip()
    if bucket:
        watcher = asyncio.create_task(
            watch(
                store,
                bucket=bucket,
                region=settings.aws_region,
                interval_seconds=settings.content_poll_seconds,
            )
        )
    try:
        yield
    finally:
        if watcher is not None:
            watcher.cancel()


app = FastAPI(title="TalkToBen API", version="0.4.0", lifespan=lifespan)


@app.middleware("http")
async def single_origin_cors(request: Request, call_next):
    """Apply single-origin CORS headers and answer preflight requests."""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    if request.method == "OPTIONS":
        origin = request.headers.get("origin", "")
        headers = {"Vary": "Origin"}
        if origin == settings.cors_allowed_origin:
            headers.update(
                {
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type, Accept",
                    "Access-Control-Max-Age": "600",
                }
            )
        return JSONResponse(status_code=204, content=None, headers=headers)

    response = await call_next(request)
    response.headers["Vary"] = "Origin"
    origin = request.headers.get("origin", "")
    if origin == settings.cors_allowed_origin:
        response.headers["Access-Control-Allow-Origin"] = origin
    return response


def _profile_for(bundle: Bundle, audience_id: str | None) -> Profile:
    """Return the profile, merged with the audience overlay when one matches."""
    doc = bundle.profile.model_copy(deep=True)
    doc.audience = None
    audience = bundle.lookup_audience(audience_id)
    if not audience:
        return doc
    merged = audience.apply_to_profile(doc)
    merged.audience = audience.meta()
    return merged


@app.get("/health", response_model=Health)
def health() -> Health:
    """Liveness probe."""
    return Health()


@app.get("/api/profile", response_model=Profile, response_model_exclude_none=True)
def get_profile(for_: str | None = Query(default=None, alias="for")) -> Profile:
    """Return the public profile, optionally tailored via `?for=<audience>`."""
    return _profile_for(app.state.content.current, for_)


@app.post("/api/chat")
async def post_chat(req: ChatRequest) -> StreamingResponse:
    """Validate the transcript and stream the reply as server-sent events."""
    try:
        validate_chat_request(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    bundle: Bundle = app.state.content.current
    audience = bundle.lookup_audience(req.audience)
    audience_id = audience.id if audience else ""
    await asyncio.to_thread(
        _append_jsonl,
        app.state.settings.chat_question_log_path,
        {
            "id": uuid.uuid4().hex,
            "createdAt": datetime.now(UTC).isoformat(),
            "question": req.messages[-1].content,
            "audience": audience_id,
        },
    )

    async def event_stream():
        """Yield SSE frames, emitting an `error` event on failure."""
        try:
            async for item in app.state.completer.stream(req.messages, audience_id):
                yield sse_pack(item["event"], item["data"])
        except Exception:
            logger.exception("chat stream failed")
            yield sse_pack("error", {"error": "the reply was interrupted"})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/ask-ben")
async def post_ask_ben(req: AskBenRequest):
    """Record a question for the real Ben."""
    settings: Settings = app.state.settings
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    entry = {
        "id": uuid.uuid4().hex,
        "createdAt": datetime.now(UTC).isoformat(),
        "question": question,
        "reply": req.reply,
        "audience": (req.audience or "").strip(),
    }
    await asyncio.to_thread(_append_jsonl, settings.ask_ben_log_path, entry)
    if settings.ask_ben_webhook_url:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(settings.ask_ben_webhook_url, json=entry)
        except Exception:
            logger.exception("ask-ben webhook failed")
    return {"ok": True}


@app.post("/api/transcribe")
async def post_transcribe(audio: UploadFile = File(...)):
    """Transcribe an uploaded audio clip with OpenAI Whisper."""
    settings: Settings = app.state.settings
    if not settings.openai_api_key.strip():
        raise HTTPException(status_code=503, detail="transcription is not configured")
    # Read one byte past the cap so an oversized upload is rejected, not truncated.
    raw = await audio.read(MAX_AUDIO_BYTES + 1)
    if len(raw) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="audio payload too large")
    if not raw:
        raise HTTPException(status_code=400, detail="missing audio field")
    client = AsyncOpenAI(api_key=settings.openai_api_key)
    try:
        result = await client.audio.transcriptions.create(
            model="whisper-1",
            file=(
                audio.filename or "audio.webm",
                raw,
                audio.content_type or "application/octet-stream",
            ),
        )
    except Exception as exc:
        logger.exception("transcribe failed")
        raise HTTPException(status_code=502, detail="transcription provider failed") from exc
    return {"text": result.text}


@app.exception_handler(HTTPException)
async def http_error_handler(_request: Request, exc: HTTPException):
    """Render HTTP errors as the shared `{error}` JSON envelope."""
    detail = exc.detail if isinstance(exc.detail, str) else "request failed"
    return JSONResponse(status_code=exc.status_code, content=ErrorBody(error=detail).model_dump())


def _append_jsonl(path: str, entry: dict) -> None:
    """Append one JSON line to `path`. Safe to call from worker threads."""
    target = Path(path)
    line = json.dumps(entry, separators=(",", ":")) + "\n"
    with _jsonl_lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line)


def run() -> None:
    """Run the app with uvicorn."""
    import uvicorn

    settings = get_settings()
    host, port = settings.listen_host_port()
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    run()
