"""HTTP-level tests: chat SSE, validation, CORS, ask-ben, lifespan."""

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
from app.ratelimit import DynamoLimiter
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


def test_chat_continues_when_question_log_is_unwritable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog
):
    """A question-log write error is logged and the reply still streams."""

    def refuse_write(path: str, entry: dict) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(main, "_append_jsonl", refuse_write)
    with caplog.at_level(logging.WARNING, logger="talktoben"):
        text = stream_chat(client, chat_body("Still there?"))
    assert "event: token" in text
    assert text.rstrip().endswith("event: done\ndata: {}")
    assert "chat question log failed" in caplog.text
    assert "read-only file system" in caplog.text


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
def test_chat_schema_errors_return_400(client: TestClient, body):
    """Malformed bodies are rejected with 400 and the shared error envelope."""
    response = client.post("/api/chat", json=body)
    assert response.status_code == 400
    assert "error" in response.json()


def test_chat_malformed_json_returns_400(client: TestClient):
    """Non-JSON bodies are rejected with 400."""
    response = client.post(
        "/api/chat", content="{not json", headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 400
    assert "error" in response.json()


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


def test_cors_allows_each_listed_origin(make_client):
    """Each origin in a comma-separated list is allowed."""
    with make_client(
        CORS_ALLOWED_ORIGIN="https://talktoben.ai,https://angular.talktoben.ai"
    ) as client:
        first = client.get("/health", headers={"Origin": "https://talktoben.ai"})
        second = client.get("/health", headers={"Origin": "https://angular.talktoben.ai"})
        other = client.get("/health", headers={"Origin": "https://evil.example"})
    assert first.headers["access-control-allow-origin"] == "https://talktoben.ai"
    assert second.headers["access-control-allow-origin"] == "https://angular.talktoben.ai"
    assert "access-control-allow-origin" not in other.headers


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
        pytest.raises(ValueError, match="explicit origin"),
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


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_generated_schema_routes_are_not_served(client: TestClient, path: str):
    """The public host does not advertise FastAPI's generated schema or docs UIs."""
    response = client.get(path)
    assert response.status_code == 404
    assert response.json() == {"error": "Not Found"}


# --- ask-ben ---------------------------------------------------------------


def test_ask_ben_records_question(client: TestClient, log_dir: Path):
    """A question is trimmed and appended to the ask-ben log."""
    response = client.post(
        "/api/ask-ben",
        json={"question": "  What about X?  ", "reply": "  Not sure  "},
    )
    assert response.status_code == 202
    body = response.json()
    assert body["id"]
    assert body["message"]
    [entry] = read_jsonl(log_dir / "ask-ben.jsonl")
    assert entry["id"] == body["id"]
    assert entry["question"] == "What about X?"
    assert entry["reply"] == "Not sure"


def test_ask_ben_defaults_and_truncates_reply(client: TestClient, log_dir: Path):
    """Reply is optional and truncated at 8,000 characters."""
    assert client.post("/api/ask-ben", json={"question": "Hi"}).status_code == 202
    assert (
        client.post("/api/ask-ben", json={"question": "Long", "reply": "x" * 9000}).status_code
        == 202
    )
    entries = read_jsonl(log_dir / "ask-ben.jsonl")
    assert entries[0]["reply"] == ""
    assert len(entries[1]["reply"]) == 8000


def test_ask_ben_blank_or_oversized_question(client: TestClient, log_dir: Path):
    """Blank or overly long questions are rejected and not logged."""
    response = client.post("/api/ask-ben", json={"question": "   "})
    assert response.status_code == 400
    assert response.json() == {"error": "question is required"}
    too_long = client.post("/api/ask-ben", json={"question": "a" * 4001})
    assert too_long.status_code == 400
    assert too_long.json() == {"error": "question is too long"}
    assert not (log_dir / "ask-ben.jsonl").exists()


def test_ask_ben_missing_question_returns_400(client: TestClient):
    """A missing question fails schema validation with 400."""
    assert client.post("/api/ask-ben", json={}).status_code == 400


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
        assert client.post("/api/ask-ben", json={"question": "Hi"}).status_code == 202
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
    assert response.status_code == 202
    assert "id" in response.json()
    assert "ask-ben webhook failed" in caplog.text


def test_ask_ben_without_webhook_does_not_post(client: TestClient, fake_httpx):
    """No webhook URL means no outbound call."""
    client.post("/api/ask-ben", json={"question": "Hi"})
    assert fake_httpx.posts == []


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


def test_lifespan_records_the_rate_limit_table(make_client, monkeypatch: pytest.MonkeyPatch):
    """A configured table name is the shared counter, not the in-process fallback."""
    monkeypatch.setattr("app.ratelimit.boto3.client", lambda *args, **kwargs: object())
    with make_client(RATE_LIMIT_TABLE="talktoben-rate-limit") as client:
        assert client.get("/health").status_code == 200
        assert isinstance(client.app.state.limiter, DynamoLimiter)


def test_chat_rate_limit_is_per_address(client: TestClient):
    """The eleventh chat from one address waits, and a different address does not."""
    headers = {"X-Forwarded-For": "198.51.100.1, 203.0.113.8"}
    for _ in range(10):
        assert client.post("/api/chat", json=chat_body(), headers=headers).status_code == 200
    blocked = client.post("/api/chat", json=chat_body(), headers=headers)
    assert blocked.status_code == 429
    assert blocked.json() == {"error": "too many requests"}
    other = client.post(
        "/api/chat",
        json=chat_body(),
        headers={"X-Forwarded-For": "203.0.113.9"},
    )
    assert other.status_code == 200


def test_chat_continues_when_the_counter_is_down(client: TestClient):
    """A counter outage does not fail the chat turn."""

    class Down:
        """Counter that cannot be reached."""

        def allow(self, caller_ip: str, route: str) -> bool:
            """Raise the outage the handler treats as fail-open for chat."""
            raise main.RateLimitError("down")

    client.app.state.limiter = Down()
    assert client.post("/api/chat", json=chat_body()).status_code == 200


def test_ask_ben_rate_limit_and_outage(client: TestClient, log_dir: Path):
    """Ask Ben stops at three an hour and refuses the call when the counter is down."""
    for _ in range(3):
        assert client.post("/api/ask-ben", json={"question": "q?"}).status_code == 202
    blocked = client.post("/api/ask-ben", json={"question": "q?"})
    assert blocked.status_code == 429
    assert len(read_jsonl(log_dir / "ask-ben.jsonl")) == 3

    class Down:
        """Counter that cannot be reached."""

        def allow(self, caller_ip: str, route: str) -> bool:
            """Raise the outage the handler treats as fail-closed for Ask Ben."""
            raise main.RateLimitError("down")

    client.app.state.limiter = Down()
    down = client.post("/api/ask-ben", json={"question": "q?"})
    assert down.status_code == 503
    assert down.json()["error"] == "rate limit is unavailable"


def test_remote_host_when_the_peer_is_missing():
    """A request with no peer address does not invent one."""
    from starlette.requests import Request

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [],
        "client": None,
        "server": ("test", 80),
    }
    assert main._remote_host(Request(scope)) == ""
    scope["client"] = ("", 0)
    assert main._remote_host(Request(scope)) == ""
    scope["client"] = ("127.0.0.1", 9)
    assert main._remote_host(Request(scope)) == "127.0.0.1"


OWNER = "https://www.owner.com/careers/role?=0b373b8f-ca11-4a4a-ad68-76ffd79a35d6"


def test_role_overlay_streams_progress_and_profile(client: TestClient):
    """A posting URL becomes an audience the profile and chat can load."""
    with client.stream("POST", "/api/role-overlays", json={"url": OWNER}) as response:
        assert response.status_code == 200
        body = "".join(response.iter_text())
    assert "event: done" in body
    assert "role-0e3663d616e3abbc" in body
    with client.stream("POST", "/api/role-overlays", json={"url": OWNER}) as again:
        saved = "".join(again.iter_text())
    assert "Using the saved overlay" in saved
    profile = client.get("/api/profile", params={"for": "role-0e3663d616e3abbc"})
    assert profile.json()["audience"]["company"] == "Example.com"
    chat = stream_chat(client, chat_body(audience="role-0e3663d616e3abbc"))
    assert "role-0e3663d616e3abbc" in chat
    curated = client.get("/api/profile", params={"for": "example"}).json()
    assert curated["audience"]["company"] == "Example Co"


def test_role_overlay_rejects_bad_requests(client: TestClient):
    """Invalid JSON, extra fields, and unsafe URLs fail before the stream starts."""
    assert client.post("/api/role-overlays", content=b"{").status_code == 400
    assert (
        client.post("/api/role-overlays", json={"url": "https://x", "extra": 1}).status_code == 400
    )
    assert client.post("/api/role-overlays", json={"url": 1}).status_code == 400
    assert client.post("/api/role-overlays", json={"url": "http://example.com"}).status_code == 400
    assert (
        client.post("/api/role-overlays", content=b'{"url":"' + b"x" * 9000 + b'"}').status_code
        == 413
    )


def test_role_overlay_reports_fetch_failures(client: TestClient):
    """A failed or empty posting becomes an SSE error, including unexpected exceptions."""
    from app.roleoverlay import FETCH_FAILED, RoleOverlayError

    client.app.state.fetch_posting = lambda _url: (_ for _ in ()).throw(
        RoleOverlayError(FETCH_FAILED)
    )
    with client.stream(
        "POST", "/api/role-overlays", json={"url": "https://example.com/jobs/1"}
    ) as response:
        assert FETCH_FAILED in "".join(response.iter_text())
    client.app.state.fetch_posting = lambda _url: (_ for _ in ()).throw(RuntimeError("boom"))
    with client.stream(
        "POST", "/api/role-overlays", json={"url": "https://example.com/jobs/2"}
    ) as response:
        assert FETCH_FAILED in "".join(response.iter_text())
    client.app.state.overlays = None
    missing = client.get("/api/profile", params={"for": "role-missing"})
    assert "audience" not in missing.json()


def test_role_overlay_hides_unexpected_generator_errors(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    """An unexpected failure inside the generator is still a safe SSE error."""

    def boom(*_args):
        raise RuntimeError("boom")
        yield None

    monkeypatch.setattr(main, "create_overlay", boom)
    with client.stream(
        "POST", "/api/role-overlays", json={"url": "https://example.com/jobs/9"}
    ) as response:
        assert "the posting could not be fetched" in "".join(response.iter_text())


def test_role_overlay_rate_limit(client: TestClient):
    """The sixth create in an hour is refused, and a counter outage is 503."""

    class Down:
        def allow(self, _ip: str, _route: str) -> bool:
            raise main.RateLimitError("down")

    for i in range(5):
        response = client.post("/api/role-overlays", json={"url": f"https://example.com/jobs/{i}"})
        assert response.status_code == 200
    blocked = client.post("/api/role-overlays", json={"url": "https://example.com/jobs/z"})
    assert blocked.status_code == 429
    client.app.state.limiter = Down()
    down = client.post("/api/role-overlays", json={"url": "https://example.com/jobs/y"})
    assert down.status_code == 503
