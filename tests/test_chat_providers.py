"""Chat request validation, completers, and SSE framing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.chat import providers
from app.chat.providers import (
    MAX_MESSAGE_RUNES,
    MAX_MESSAGES,
    MAX_TOTAL_RUNES,
    OpenAICompleter,
    StubCompleter,
    sse_pack,
    validate_chat_request,
)
from app.content.loader import load_dir
from app.content.store import ContentStore
from app.models import ChatMessage, ChatRequest


def req(*contents: str, audience: str = "", last_role: str = "user") -> ChatRequest:
    """Build a request of alternating roles ending with `last_role`."""
    roles = [last_role]
    for _ in contents[:-1]:
        roles.insert(0, "assistant" if roles[0] == "user" else "user")
    return ChatRequest(
        messages=[ChatMessage(role=r, content=c) for r, c in zip(roles, contents, strict=True)],
        audience=audience,
    )


async def collect(stream) -> list[dict]:
    """Drain an async event iterator."""
    return [item async for item in stream]


@pytest.fixture(autouse=True)
def _fast_sleep(monkeypatch: pytest.MonkeyPatch):
    """Skip the stub's per-word delay."""

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr(providers.asyncio, "sleep", no_sleep)


# --- validation ------------------------------------------------------------


def test_validate_ok():
    """A normal request passes."""
    validate_chat_request(req("hi", audience="example-1"))


def test_validate_blank_audience_is_ignored():
    """An empty audience string is treated as absent."""
    validate_chat_request(req("hi", audience=""))


@pytest.mark.parametrize("audience", ["Upper", "has space", "a" * 65, "bad_id"])
def test_validate_invalid_audience(audience):
    """Audience must be a short lowercase slug."""
    with pytest.raises(ValueError, match="audience is invalid"):
        validate_chat_request(req("hi", audience=audience))


def test_validate_empty_messages():
    """At least one message is required."""
    with pytest.raises(ValueError, match="must not be empty"):
        validate_chat_request(ChatRequest(messages=[]))


def test_validate_too_many_messages():
    """The transcript is capped by message count."""
    contents = ["x"] * (MAX_MESSAGES + 1)
    with pytest.raises(ValueError, match="too many messages"):
        validate_chat_request(req(*contents))


def test_validate_message_at_limit_ok():
    """Exactly the max message length is allowed."""
    validate_chat_request(req("x" * MAX_MESSAGE_RUNES))


@pytest.mark.parametrize("content", ["", "x" * (MAX_MESSAGE_RUNES + 1)])
def test_validate_message_length(content):
    """Empty and oversized messages are rejected."""
    with pytest.raises(ValueError, match="message length is invalid"):
        validate_chat_request(req(content))


def test_validate_total_too_large():
    """The summed transcript size is capped."""
    chunk = "x" * MAX_MESSAGE_RUNES
    count = MAX_TOTAL_RUNES // MAX_MESSAGE_RUNES + 1
    with pytest.raises(ValueError, match="transcript is too large"):
        validate_chat_request(req(*([chunk] * count)))


def test_validate_last_message_must_be_user():
    """The final turn must come from the user."""
    with pytest.raises(ValueError, match="last message must be from the user"):
        validate_chat_request(req("a", "b", last_role="assistant"))


# --- SSE -------------------------------------------------------------------


def test_sse_pack():
    """Events are framed with compact JSON data."""
    assert sse_pack("token", {"text": "hi"}) == 'event: token\ndata: {"text":"hi"}\n\n'


# --- stub ------------------------------------------------------------------


async def test_stub_streams_tokens_then_done():
    """The stub reply is word-chunked and terminated by done."""
    events = await collect(StubCompleter().stream([ChatMessage(role="user", content="Hi")], ""))
    assert events[-1] == {"event": "done", "data": {}}
    tokens = [e["data"]["text"] for e in events[:-1]]
    text = "".join(tokens)
    assert text.startswith('Thanks for asking about "Hi".')
    assert "Audience overlay" not in text
    assert not tokens[0].startswith(" ")
    assert tokens[1].startswith(" ")


async def test_stub_mentions_audience():
    """An audience id is echoed in the canned reply."""
    events = await collect(
        StubCompleter().stream([ChatMessage(role="user", content="Hi")], "example")
    )
    text = "".join(e["data"]["text"] for e in events[:-1])
    assert 'Audience overlay "example" is set' in text


async def test_stub_truncates_long_question():
    """Long questions are truncated to 120 characters with an ellipsis."""
    events = await collect(
        StubCompleter().stream([ChatMessage(role="user", content="q" * 500)], "")
    )
    text = "".join(e["data"]["text"] for e in events[:-1])
    assert "q" * 117 + '..."' in text
    assert "q" * 118 not in text


async def test_stub_uses_latest_user_message():
    """The most recent user turn is quoted."""
    messages = [
        ChatMessage(role="user", content="first"),
        ChatMessage(role="assistant", content="ok"),
        ChatMessage(role="user", content="second"),
    ]
    events = await collect(StubCompleter().stream(messages, ""))
    assert '"second"' in "".join(e["data"]["text"] for e in events[:-1])


async def test_stub_fallbacks_when_no_question():
    """With no user turn or blank content the stub uses a generic phrase."""
    no_user = await collect(
        StubCompleter().stream([ChatMessage(role="assistant", content="hello")], "")
    )
    blank = await collect(StubCompleter().stream([ChatMessage(role="user", content="  ")], ""))
    for events in (no_user, blank):
        assert '"your question"' in "".join(e["data"]["text"] for e in events[:-1])


# --- OpenAI (faked client) -------------------------------------------------


def chunk(content: str | None) -> SimpleNamespace:
    """Build a fake streaming chunk with one choice."""
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=content))])


class FakeOpenAI:
    """Records completion requests and streams canned chunks."""

    instances: list[FakeOpenAI] = []

    def __init__(self, *, api_key: str) -> None:
        self.api_key = api_key
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))
        FakeOpenAI.instances.append(self)

    async def _create(self, **kwargs):
        self.calls.append(kwargs)

        async def gen():
            yield chunk("Hel")
            yield SimpleNamespace(choices=[])  # keep-alive chunk without choices
            yield chunk(None)  # role-only delta
            yield chunk("")  # empty delta is skipped
            yield chunk("lo")

        return gen()


@pytest.fixture()
def fake_openai(monkeypatch: pytest.MonkeyPatch) -> type[FakeOpenAI]:
    """Swap AsyncOpenAI for the fake."""
    FakeOpenAI.instances = []
    monkeypatch.setattr(providers, "AsyncOpenAI", FakeOpenAI)
    return FakeOpenAI


def make_completer(content_dir: Path) -> OpenAICompleter:
    """Create a completer over the synthetic content bundle."""
    return OpenAICompleter(
        api_key="sk-test",
        model="m",
        max_output_tokens=123,
        content=ContentStore(load_dir(content_dir)),
    )


async def test_openai_streams_tokens(content_dir: Path, fake_openai):
    """Non-empty deltas become token events followed by done."""
    completer = make_completer(content_dir)
    events = await collect(completer.stream([ChatMessage(role="user", content="Hi")], ""))
    assert events == [
        {"event": "token", "data": {"text": "Hel"}},
        {"event": "token", "data": {"text": "lo"}},
        {"event": "done", "data": {}},
    ]
    client = fake_openai.instances[0]
    assert client.api_key == "sk-test"
    call = client.calls[0]
    assert call["model"] == "m"
    assert call["max_completion_tokens"] == 123
    assert call["stream"] is True
    assert call["messages"][0]["role"] == "system"
    assert "Audience overlay" not in call["messages"][0]["content"]
    assert call["messages"][1:] == [{"role": "user", "content": "Hi"}]


async def test_openai_applies_audience_overlay(content_dir: Path, fake_openai):
    """A known audience appends its guidance to the system prompt."""
    completer = make_completer(content_dir)
    await collect(completer.stream([ChatMessage(role="user", content="Hi")], "example"))
    system = fake_openai.instances[0].calls[0]["messages"][0]["content"]
    assert "# Audience overlay" in system
    assert "Prioritize backend work" in system


async def test_openai_unknown_audience_uses_base_prompt(content_dir: Path, fake_openai):
    """An unknown audience id leaves the base prompt untouched."""
    completer = make_completer(content_dir)
    await collect(completer.stream([ChatMessage(role="user", content="Hi")], "nobody"))
    system = fake_openai.instances[0].calls[0]["messages"][0]["content"]
    assert "# Audience overlay" not in system


async def test_openai_uses_a_generated_role_overlay(content_dir: Path, fake_openai):
    """A role overlay is appended when the curated catalog does not have that id."""
    from app.models import Audience
    from app.roleoverlay import OverlayStore

    overlays = OverlayStore()
    overlays.put(
        Audience(
            id="role-abc",
            label="Example — Role",
            company="Example",
            openingMessage="Hi",
            guidance="Focus on APIs.",
        )
    )
    completer = OpenAICompleter(
        api_key="sk-test",
        model="m",
        max_output_tokens=20,
        content=ContentStore(load_dir(content_dir)),
        overlays=overlays,
    )
    await collect(completer.stream([ChatMessage(role="user", content="Hi")], "role-abc"))
    system = fake_openai.instances[0].calls[0]["messages"][0]["content"]
    assert "Focus on APIs." in system
