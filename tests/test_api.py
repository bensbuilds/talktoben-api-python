"""HTTP-level tests: chat SSE, validation, CORS, ask-ben, transcribe, lifespan."""

from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main
from app.chat.providers import OpenAICompleter, StubCompleter
from tests.helpers import read_jsonl

ORIGIN = "http://localhost:3000"
OTHER_ORIGIN = "https://evil.example"


def chat_body(content: str = "Hello", **extra) -> dict:
    """Build a minimal chat request body."""
    return {"messages": [{"role": "user", "content": content}], **extra}


def stream_chat(client: TestClient, body: dict) -> str:
    """POST to /api/chat and return the full SSE text."""
    with client.stream("POST", "/api/chat", json=body) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        return "".join(response.iter_text())


# --- chat ------------------------------------------------------------------


def test_chat_stub_sse(client: TestClient):
    """The stub provider streams token events then done."""
    text = stream_chat(client, chat_body())
    assert "event: token" in text
    assert text.rstrip().endswith("event: done\ndata: {}")


def test_chat_logs_question_and_audience(client: TestClient, log_dir: Path):
    """Each chat appends the latest question and resolved audience to the log."""
    stream_chat(client, chat_body("Known audience?", audience=" example "))
    stream_chat(client, chat_body("Unknown audience?", audience="nobody"))
    entries = read_jsonl(log_dir / "chat.jsonl")
    assert [e["question"] for e in entries] == ["Known audience?", "Unknown audience?"]
    assert [e["audience"] for e in entries] == ["example", ""]
    assert all(e["id"] and e["createdAt"] for e in entries)


def test_chat_stub_mentions_resolved_audience(client: TestClient):
    """The resolved audience id is passed to the completer."""
    text = stream_chat(client, chat_body(audience="example"))
    assert "overlay" in text


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"messages": []}, "messages must not be empty"),
        (chat_body("hi", audience="BAD"), "audience is invalid"),
        (chat_body(""), "message length is invalid"),
        (
            {
                "messages": [
                    {"role": "user", "content": "q"},
                    {"role": "assistant", "content": "a"},
                ]
            },
            "last message must be from the user",
        ),
    ],
)
def test_chat_validation_errors_use_error_envelope(client: TestClient, body, message):
    """Semantic validation failures return 400 with the shared error body."""
    response = client.post("/api/chat", json=body)
    assert response.status_code == 400
    assert response.json() == {"error": message}


def test_chat_invalid_does_not_log(client: TestClient, log_dir: Path):
    """Rejected requests are not written to the question log."""
    client.post("/api/chat", json={"messages": []})
    assert not (log_dir / "chat.jsonl").exists()


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"messages": [{"role": "system", "content": "x"}]},
        {"messages": [{"role": "user"}]},
        {"messages": "nope"},
    ],
)
def test_chat_schema_errors_return_422(client: TestClient, body):
    """Malformed bodies are rejected by FastAPI schema validation."""
    assert client.post("/api/chat", json=body).status_code == 422


def test_chat_malformed_json_returns_422(client: TestClient):
    """Non-JSON bodies are rejected."""
    response = client.post(
        "/api/chat", content="{not json", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 422


def test_chat_stream_failure_emits_error_event(client: TestClient, caplog):
    """A completer failure surfaces as an SSE error event, not a broken response."""

    class Boom:
        def stream(self, messages, audience_id):
            raise_error = RuntimeError("provider exploded")
            return self._gen(raise_error)

        async def _gen(self, exc):
            yield {"event": "token", "data": {"text": "partial"}}
            raise exc

    main.app.state.completer = Boom()
    with caplog.at_level(logging.ERROR, logger="talktoben"):
        text = stream_chat(client, chat_body())
    assert "event: token" in text
    assert 'event: error\ndata: {"error":"the reply was interrupted"}' in text
    assert "provider exploded" not in text
    assert "chat stream failed" in caplog.text


# --- CORS ------------------------------------------------------------------


def test_cors_preflight_allowed_origin(client: TestClient):
    """Preflight from the configured origin gets full CORS headers."""
    response = client.options(
        "/api/chat",
        headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST"},
    )
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["access-control-allow-methods"] == "GET,POST,OPTIONS"
    assert response.headers["access-control-allow-headers"] == "Content-Type, Accept"
    assert response.headers["access-control-max-age"] == "600"
    assert response.headers["vary"] == "Origin"


def test_cors_preflight_disallowed_origin(client: TestClient):
    """Preflight from another origin gets no allow headers."""
    response = client.options("/api/chat", headers={"Origin": OTHER_ORIGIN})
    assert response.status_code == 204
    assert "access-control-allow-origin" not in response.headers
    assert response.headers["vary"] == "Origin"


def test_cors_preflight_without_origin(client: TestClient):
    """Preflight with no Origin header gets no allow headers."""
    response = client.options("/api/chat")
    assert response.status_code == 204
    assert "access-control-allow-origin" not in response.headers


def test_cors_simple_request_allowed_origin(client: TestClient):
    """Normal responses echo the allowed origin."""
    response = client.get("/health", headers={"Origin": ORIGIN})
    assert response.headers["access-control-allow-origin"] == ORIGIN
    assert response.headers["vary"] == "Origin"


def test_cors_simple_request_disallowed_origin(client: TestClient):
    """Normal responses omit allow-origin for other origins."""
    response = client.get("/health", headers={"Origin": OTHER_ORIGIN})
    assert "access-control-allow-origin" not in response.headers
    assert response.headers["vary"] == "Origin"


def test_cors_custom_origin(make_client):
    """CORS_ALLOWED_ORIGIN replaces the default origin."""
    with make_client(CORS_ALLOWED_ORIGIN="https://talktoben.ai") as client:
        ok = client.get("/health", headers={"Origin": "https://talktoben.ai"})
        no = client.get("/health", headers={"Origin": ORIGIN})
    assert ok.headers["access-control-allow-origin"] == "https://talktoben.ai"
    assert "access-control-allow-origin" not in no.headers


def test_cors_wildcard_rejected_at_startup(make_client):
    """A wildcard origin prevents the app from starting."""
    with (
        pytest.raises(ValueError, match="one explicit origin"),
        make_client(CORS_ALLOWED_ORIGIN="*"),
    ):
        pass  # pragma: no cover


def test_cors_falls_back_to_settings_before_lifespan(
    content_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    """Without lifespan state the middleware reads cached settings."""
    monkeypatch.setenv("CONTENT_DIR", str(content_dir))
    monkeypatch.setenv("CHAT_PROVIDER", "stub")
    monkeypatch.delattr(main.app.state, "settings", raising=False)
    plain = TestClient(main.app)  # no `with`: lifespan is not run
    response = plain.get("/health", headers={"Origin": ORIGIN})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ORIGIN


# --- error handler ---------------------------------------------------------


async def test_http_error_handler_non_string_detail():
    """Non-string details collapse to a generic message."""
    response = await main.http_error_handler(None, HTTPException(status_code=418, detail={"x": 1}))
    assert response.status_code == 418
    assert json.loads(response.body) == {"error": "request failed"}


def test_unknown_route_returns_404(client: TestClient):
    """Unknown routes 404 (Starlette's default body; the custom handler is FastAPI-only)."""
    assert client.get("/nope").status_code == 404


# --- ask-ben ---------------------------------------------------------------


def test_ask_ben_records_question(client: TestClient, log_dir: Path):
    """A question is trimmed and appended to the ask-ben log."""
    response = client.post(
        "/api/ask-ben",
        json={"question": "  What about X?  ", "reply": "Not sure", "audience": " example "},
    )
    assert response.status_code == 200
    assert response.json() == {"ok": True}
    [entry] = read_jsonl(log_dir / "ask-ben.jsonl")
    assert entry["question"] == "What about X?"
    assert entry["reply"] == "Not sure"
    assert entry["audience"] == "example"


def test_ask_ben_defaults(client: TestClient, log_dir: Path):
    """Reply and audience are optional."""
    assert client.post("/api/ask-ben", json={"question": "Hi"}).status_code == 200
    [entry] = read_jsonl(log_dir / "ask-ben.jsonl")
    assert entry["reply"] == ""
    assert entry["audience"] == ""


def test_ask_ben_blank_question(client: TestClient, log_dir: Path):
    """A blank question is rejected and not logged."""
    response = client.post("/api/ask-ben", json={"question": "   "})
    assert response.status_code == 400
    assert response.json() == {"error": "question is required"}
    assert not (log_dir / "ask-ben.jsonl").exists()


def test_ask_ben_missing_question_returns_422(client: TestClient):
    """A missing question fails schema validation."""
    assert client.post("/api/ask-ben", json={}).status_code == 422


class FakeHttpxClient:
    """Stand-in for httpx.AsyncClient recording webhook posts."""

    posts: list[tuple[str, dict]] = []
    fail = False

    def __init__(self, *, timeout: float) -> None:
        self.timeout = timeout

    async def __aenter__(self) -> FakeHttpxClient:
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def post(self, url: str, *, json: dict) -> None:
        """Record the webhook call, optionally failing."""
        if FakeHttpxClient.fail:
            raise RuntimeError("webhook down")
        FakeHttpxClient.posts.append((url, json))


@pytest.fixture()
def fake_httpx(monkeypatch: pytest.MonkeyPatch) -> type[FakeHttpxClient]:
    """Replace httpx.AsyncClient used by the app."""
    FakeHttpxClient.posts = []
    FakeHttpxClient.fail = False
    monkeypatch.setattr(main.httpx, "AsyncClient", FakeHttpxClient)
    return FakeHttpxClient


def test_ask_ben_webhook_called(make_client, fake_httpx):
    """When configured, the entry is also posted to the webhook."""
    with make_client(ASK_BEN_WEBHOOK_URL="https://hooks.example/ben") as client:
        assert client.post("/api/ask-ben", json={"question": "Hi"}).status_code == 200
    [(url, payload)] = fake_httpx.posts
    assert url == "https://hooks.example/ben"
    assert payload["question"] == "Hi"


def test_ask_ben_webhook_failure_is_swallowed(make_client, fake_httpx, caplog):
    """Webhook errors are logged but do not fail the request."""
    fake_httpx.fail = True
    with (
        caplog.at_level(logging.ERROR, logger="talktoben"),
        make_client(ASK_BEN_WEBHOOK_URL="https://hooks.example/ben") as client,
    ):
        response = client.post("/api/ask-ben", json={"question": "Hi"})
    assert response.json() == {"ok": True}
    assert "ask-ben webhook failed" in caplog.text


def test_ask_ben_without_webhook_does_not_post(client: TestClient, fake_httpx):
    """No webhook URL means no outbound call."""
    client.post("/api/ask-ben", json={"question": "Hi"})
    assert fake_httpx.posts == []


# --- transcribe ------------------------------------------------------------


class FakeTranscriptions:
    """Fake `audio.transcriptions` resource."""

    calls: list[dict] = []
    error: Exception | None = None

    async def create(self, **kwargs):
        """Return canned text or raise the configured error."""
        FakeTranscriptions.calls.append(kwargs)
        if FakeTranscriptions.error:
            raise FakeTranscriptions.error
        return SimpleNamespace(text="hello world")


class FakeAsyncOpenAI:
    """Stand-in for AsyncOpenAI exposing only transcription."""

    def __init__(self, *, api_key: str) -> None:
        self.api_key = api_key
        self.audio = SimpleNamespace(transcriptions=FakeTranscriptions())


@pytest.fixture()
def fake_transcribe(monkeypatch: pytest.MonkeyPatch) -> type[FakeTranscriptions]:
    """Replace AsyncOpenAI used by the transcribe route."""
    FakeTranscriptions.calls = []
    FakeTranscriptions.error = None
    monkeypatch.setattr(main, "AsyncOpenAI", FakeAsyncOpenAI)
    return FakeTranscriptions


def test_transcribe_not_configured(client: TestClient):
    """Without an OpenAI key transcription is unavailable."""
    response = client.post("/api/transcribe", files={"audio": ("a.webm", b"data", "audio/webm")})
    assert response.status_code == 503
    assert response.json() == {"error": "transcription is not configured"}


def test_transcribe_success(make_client, fake_transcribe):
    """Audio is forwarded to Whisper and the text returned."""
    with make_client(OPENAI_API_KEY="sk-test") as client:
        response = client.post(
            "/api/transcribe", files={"audio": ("clip.webm", b"bytes", "audio/webm")}
        )
    assert response.status_code == 200
    assert response.json() == {"text": "hello world"}
    [call] = fake_transcribe.calls
    assert call["model"] == "whisper-1"
    assert call["file"] == ("clip.webm", b"bytes", "audio/webm")


def test_transcribe_missing_field_returns_422(make_client, fake_transcribe):
    """The multipart `audio` field is required."""
    with make_client(OPENAI_API_KEY="sk-test") as client:
        assert client.post("/api/transcribe", data={"x": "y"}).status_code == 422


def test_transcribe_empty_audio(make_client, fake_transcribe):
    """An empty upload is rejected."""
    with make_client(OPENAI_API_KEY="sk-test") as client:
        response = client.post("/api/transcribe", files={"audio": ("a.webm", b"", "audio/webm")})
    assert response.status_code == 400
    assert response.json() == {"error": "missing audio field"}
    assert fake_transcribe.calls == []


def test_transcribe_too_large(make_client, fake_transcribe):
    """Uploads over 25 MiB are rejected before reaching OpenAI."""
    big = b"\0" * (25 * 1024 * 1024 + 1)
    with make_client(OPENAI_API_KEY="sk-test") as client:
        response = client.post("/api/transcribe", files={"audio": ("a.webm", big, "audio/webm")})
    assert response.status_code == 413
    assert response.json() == {"error": "audio payload too large"}
    assert fake_transcribe.calls == []


def test_transcribe_at_limit_is_accepted(make_client, fake_transcribe):
    """Exactly 25 MiB is allowed."""
    ok = b"\0" * (25 * 1024 * 1024)
    with make_client(OPENAI_API_KEY="sk-test") as client:
        response = client.post("/api/transcribe", files={"audio": ("a.webm", ok, "audio/webm")})
    assert response.status_code == 200


def test_transcribe_provider_failure(make_client, fake_transcribe, caplog):
    """Provider errors become a generic 502 without leaking details."""
    fake_transcribe.error = RuntimeError("secret upstream detail")
    with (
        caplog.at_level(logging.ERROR, logger="talktoben"),
        make_client(OPENAI_API_KEY="sk-test") as client,
    ):
        response = client.post("/api/transcribe", files={"audio": ("a.webm", b"x", "audio/webm")})
    assert response.status_code == 502
    assert response.json() == {"error": "transcription provider failed"}
    assert "secret upstream detail" not in response.text
    assert "transcribe failed" in caplog.text


# --- lifespan / runtime ----------------------------------------------------


def test_lifespan_stub_provider(client: TestClient):
    """The stub provider is wired when no key is configured."""
    assert isinstance(main.app.state.completer, StubCompleter)
    assert main.app.state.content.current.profile.displayName == "Ben"


def test_lifespan_openai_provider(make_client):
    """An API key (or CHAT_PROVIDER=openai) wires the OpenAI completer."""
    with make_client(CHAT_PROVIDER="openai", OPENAI_API_KEY="sk-test"):
        assert isinstance(main.app.state.completer, OpenAICompleter)


def test_lifespan_missing_content_fails(make_client):
    """Startup fails fast when no content source is configured."""
    with (
        pytest.raises(ValueError, match="set CONTENT_S3_BUCKET or CONTENT_DIR"),
        make_client(CONTENT_DIR=""),
    ):
        pass  # pragma: no cover


@pytest.mark.parametrize(
    ("fmt", "level", "expected_level"),
    [("json", "debug", logging.DEBUG), ("text", "bogus", logging.INFO)],
)
def test_setup_logging(monkeypatch: pytest.MonkeyPatch, fmt, level, expected_level):
    """Log level and format come from settings, defaulting to INFO."""
    captured: dict = {}
    monkeypatch.setattr(main.logging, "basicConfig", lambda **kw: captured.update(kw))
    settings = SimpleNamespace(log_level=level, log_format=fmt)
    main._setup_logging(settings)
    assert captured["level"] == expected_level
    assert captured["format"] == ("%(message)s" if fmt == "json" else "%(levelname)s %(message)s")


def test_append_jsonl_creates_parent_dirs(tmp_path: Path):
    """Log files and their directories are created on demand."""
    target = tmp_path / "a" / "b" / "log.jsonl"
    main._append_jsonl(str(target), {"k": "é"})
    main._append_jsonl(str(target), {"k": 2})
    assert read_jsonl(target) == [{"k": "é"}, {"k": 2}]


def test_append_jsonl_keeps_lines_whole_under_concurrency(tmp_path: Path):
    """Appends from many worker threads each land as one complete line."""
    target = tmp_path / "log.jsonl"
    padding = "x" * 4000
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda n: main._append_jsonl(str(target), {"n": n, "pad": padding}), range(200)
            )
        )
    entries = read_jsonl(target)
    assert sorted(entry["n"] for entry in entries) == list(range(200))


def test_run_invokes_uvicorn(monkeypatch: pytest.MonkeyPatch):
    """run() resolves host/port from settings and starts uvicorn."""
    import uvicorn

    monkeypatch.setenv("CHAT_PROVIDER", "stub")
    monkeypatch.setenv("ADDR", "127.0.0.1:9123")
    captured: dict = {}
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: captured.update(args=a, kwargs=kw))
    main.run()
    assert captured["args"] == ("app.main:app",)
    assert captured["kwargs"] == {"host": "127.0.0.1", "port": 9123, "reload": False}
