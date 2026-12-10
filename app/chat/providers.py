"""Chat completers (stub and OpenAI) plus SSE helpers."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Protocol

from openai import AsyncOpenAI

from app.content.loader import with_audience_guidance
from app.content.store import ContentStore
from app.models import ChatMessage, ChatRequest
from app.roleoverlay import OverlayStore

MAX_MESSAGES = 40
MAX_MESSAGE_RUNES = 4000
MAX_TOTAL_RUNES = 24_000


class Completer(Protocol):
    """Streams chat events for a transcript."""

    def stream(self, messages: list[ChatMessage], audience_id: str) -> AsyncIterator[dict]:
        """Yield `{event, data}` dicts ending with a `done` event."""
        ...


def validate_chat_request(req: ChatRequest) -> None:
    """Raise `ValueError` when the chat request violates size or shape limits."""
    if req.audience:
        aud = req.audience.strip()
        if len(aud) > 64 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in aud):
            raise ValueError("audience is invalid")
    if not req.messages:
        raise ValueError("messages must not be empty")
    if len(req.messages) > MAX_MESSAGES:
        raise ValueError("too many messages")
    total = 0
    for msg in req.messages:
        n = len(msg.content)
        if n == 0 or n > MAX_MESSAGE_RUNES:
            raise ValueError("message length is invalid")
        total += n
    if total > MAX_TOTAL_RUNES:
        raise ValueError("transcript is too large")
    if req.messages[-1].role != "user":
        raise ValueError("last message must be from the user")


class StubCompleter:
    """Canned completer used when no OpenAI key is configured."""

    async def stream(self, messages: list[ChatMessage], audience_id: str) -> AsyncIterator[dict]:
        """Stream a canned reply word by word."""
        question = next(
            (m.content for m in reversed(messages) if m.role == "user"), "your question"
        )
        q = question.strip() or "your question"
        if len(q) > 120:
            q = q[:117] + "..."
        reply = (
            f'Thanks for asking about "{q}". This process is running the stub chat provider, '
            "so the reply is canned. Set OPENAI_API_KEY to use OpenAI with Benjamin's approved career notes. "
            "I will not invent employers, titles, or projects."
        )
        if audience_id:
            reply += f' Audience overlay "{audience_id}" is set for this turn.'
        words = reply.split(" ")
        for i, word in enumerate(words):
            await asyncio.sleep(0.01)
            token = word if i == 0 else f" {word}"
            yield {"event": "token", "data": {"text": token}}
        yield {"event": "done", "data": {}}


class OpenAICompleter:
    """Completer that streams replies from OpenAI."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        max_output_tokens: int,
        content: ContentStore,
        overlays: OverlayStore | None = None,
    ) -> None:
        """Create the OpenAI client. Prompts come from `content` on each reply."""
        self._client = AsyncOpenAI(api_key=api_key)
        self._model = model
        self._max_output_tokens = max_output_tokens
        self._content = content
        self._overlays = overlays

    async def stream(self, messages: list[ChatMessage], audience_id: str) -> AsyncIterator[dict]:
        """Stream OpenAI completion tokens for the transcript."""
        bundle = self._content.current
        prompt = bundle.knowledge.system_prompt()
        audience = bundle.lookup_audience(audience_id)
        if audience is None and self._overlays is not None:
            audience = self._overlays.lookup(audience_id)
        if audience:
            prompt = with_audience_guidance(prompt, audience)
        openai_messages = [{"role": "system", "content": prompt}]
        openai_messages.extend({"role": m.role, "content": m.content} for m in messages)
        stream = await self._client.chat.completions.create(
            model=self._model,
            messages=openai_messages,
            max_completion_tokens=self._max_output_tokens,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content if chunk.choices else None
            if delta:
                yield {"event": "token", "data": {"text": delta}}
        yield {"event": "done", "data": {}}


def sse_pack(event: str, data: dict) -> str:
    """Format one server-sent event frame."""
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
