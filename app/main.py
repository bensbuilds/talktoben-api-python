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
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.chat.providers import OpenAICompleter, StubCompleter, sse_pack, validate_chat_request
from app.config import Settings, get_settings
from app.content import load_content
from app.content.loader import Bundle
from app.content.store import ContentStore, watch
from app.models import AskBenRequest, AskBenResponse, ChatRequest, ErrorBody, Health, Profile
from app.ratelimit import (
    ROUTE_ASK_BEN,
    ROUTE_CHAT,
    ROUTE_ROLE_OVERLAY,
    RateLimitError,
    build_limiter,
    client_ip,
)
from app.roleoverlay import (
    FETCH_FAILED,
    OverlayStore,
    RoleOverlayError,
    canonical_url,
    create_overlay,
    fetch_posting,
)

logger = logging.getLogger("talktoben")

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
    overlays = OverlayStore()
    provider = settings.resolved_provider()
    completer: OpenAICompleter | StubCompleter
    if provider == "openai":
        completer = OpenAICompleter(
            api_key=settings.openai_api_key,
            model=settings.openai_model,
            max_output_tokens=settings.openai_max_output_tokens,
            content=store,
            overlays=overlays,
        )
    else:
        completer = StubCompleter()
    app.state.settings = settings
    app.state.content = store
    app.state.completer = completer
    app.state.overlays = overlays
    app.state.fetch_posting = fetch_posting
    app.state.limiter = build_limiter(settings.rate_limit_table, settings.aws_region)
    logger.info(
        "ready provider=%s content=%s revision=%s audiences=%s rate_limit=%s",
        provider,
        bundle.source,
        bundle.revision,
        len(bundle.audiences),
        settings.rate_limit_table.strip() or "memory",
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


# Leave FastAPI's generated schema and UIs unmounted. They describe these
# Python models, while the Go API serves only the routes in openapi.yaml.
app = FastAPI(
    title="TalkToBen API",
    version="0.4.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def single_origin_cors(request: Request, call_next):
    """Apply allowlisted CORS headers and answer preflight requests."""
    settings: Settings = getattr(request.app.state, "settings", None) or get_settings()
    allowed = settings.allowed_origins()
    if request.method == "OPTIONS":
        origin = request.headers.get("origin", "")
        headers = {"Vary": "Origin"}
        if origin in allowed:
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
    if origin in allowed:
        response.headers["Access-Control-Allow-Origin"] = origin
    return response


def _resolve_audience(bundle: Bundle, audience_id: str | None):
    """Return a curated audience, else a generated role overlay."""
    audience = bundle.lookup_audience(audience_id)
    if audience is not None:
        return audience
    overlays: OverlayStore | None = getattr(app.state, "overlays", None)
    if overlays is None:
        return None
    return overlays.lookup(audience_id)


def _profile_for(bundle: Bundle, audience_id: str | None) -> Profile:
    """Return the profile, merged with the audience overlay when one matches."""
    doc = bundle.profile.model_copy(deep=True)
    doc.audience = None
    audience = _resolve_audience(bundle, audience_id)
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


@app.post("/api/role-overlays")
async def post_role_overlay(request: Request) -> StreamingResponse:
    """Read a job posting and stream progress while the overlay is stored."""
    raw = await request.body()
    if len(raw) > 8192:
        raise HTTPException(status_code=413, detail="request body is too large")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="request body must be JSON with a url") from exc
    if (
        not isinstance(payload, dict)
        or set(payload) != {"url"}
        or not isinstance(payload.get("url"), str)
    ):
        raise HTTPException(status_code=400, detail="request body must be JSON with a url")
    try:
        canonical = canonical_url(payload["url"])
    except RoleOverlayError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_rate_limit(request, ROUTE_ROLE_OVERLAY, fail_closed=True)

    def events():
        """Yield SSE frames for this posting."""
        try:
            for event, data in create_overlay(
                canonical, app.state.fetch_posting, app.state.overlays
            ):
                yield sse_pack(event, data)
        except RoleOverlayError as exc:
            logger.warning("role overlay failed")
            yield sse_pack("error", {"error": str(exc)})
        except Exception:
            logger.exception("role overlay failed")
            yield sse_pack("error", {"error": FETCH_FAILED})

    return StreamingResponse(events(), media_type="text/event-stream")


@app.post("/api/chat")
async def post_chat(req: ChatRequest, request: Request) -> StreamingResponse:
    """Validate the transcript and stream the reply as server-sent events."""
    try:
        validate_chat_request(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _enforce_rate_limit(request, ROUTE_CHAT, fail_closed=False)

    bundle: Bundle = app.state.content.current
    audience = _resolve_audience(bundle, req.audience)
    audience_id = audience.id if audience else ""
    # Best-effort, same as the Go API: a missing or read-only log must not fail the reply.
    # The image runs as nobody and cannot create directories under root-owned /app.
    try:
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
    except OSError:
        logger.warning("chat question log failed", exc_info=True)

    async def event_stream():
        """Yield SSE frames, emitting an `error` event on failure."""
        try:
            async for item in app.state.completer.stream(req.messages, audience_id):
                yield sse_pack(item["event"], item["data"])
        except Exception:
            logger.exception("chat stream failed")
            yield sse_pack("error", {"error": "the reply was interrupted"})

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/ask-ben", status_code=202, response_model=AskBenResponse)
async def post_ask_ben(req: AskBenRequest, request: Request) -> AskBenResponse:
    """Record a question for the real Ben."""
    settings: Settings = app.state.settings
    question = req.question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    if len(question) > 4000:
        raise HTTPException(status_code=400, detail="question is too long")
    _enforce_rate_limit(request, ROUTE_ASK_BEN, fail_closed=True)
    reply = req.reply.strip()[:8000]
    entry = {
        "id": uuid.uuid4().hex,
        "createdAt": datetime.now(UTC).isoformat(),
        "question": question,
        "reply": reply,
    }
    await asyncio.to_thread(_append_jsonl, settings.ask_ben_log_path, entry)
    if settings.ask_ben_webhook_url:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                await client.post(settings.ask_ben_webhook_url, json=entry)
        except Exception:
            logger.exception("ask-ben webhook failed")
    return AskBenResponse(id=entry["id"], message="Thanks — this was sent to Ben to review.")


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, _exc: RequestValidationError):
    """Render schema and JSON errors as 400 with `{error}`, matching the Go API."""
    return JSONResponse(
        status_code=400, content=ErrorBody(error="invalid request body").model_dump()
    )


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException):
    """Render HTTP errors as the shared `{error}` JSON envelope."""
    detail = exc.detail if isinstance(exc.detail, str) else "request failed"
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorBody(error=detail).model_dump(),
        headers=exc.headers,
    )


def _enforce_rate_limit(request: Request, route: str, *, fail_closed: bool) -> None:
    """Stop the caller when their window is exhausted.

    A counter outage stops Ask Ben. Chat continues so a store blip does not take
    the conversation down; the OpenAI project cap still bounds spend.
    """
    ip = client_ip(request.headers.get("x-forwarded-for", ""), _remote_host(request))
    try:
        allowed = app.state.limiter.allow(ip, route)
    except RateLimitError:
        logger.warning("rate limit unavailable route=%s", route, exc_info=True)
        if fail_closed:
            raise HTTPException(status_code=503, detail="rate limit is unavailable") from None
        return
    if not allowed:
        logger.warning("rate limit exceeded route=%s ip=%s", route, ip)
        raise HTTPException(status_code=429, detail="too many requests")


def _remote_host(request: Request) -> str:
    """Return the direct peer address, or an empty string when it is unknown."""
    if request.client is not None and request.client.host:
        return request.client.host
    return ""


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
