"""Unit tests for the shared request counter."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from botocore.exceptions import BotoCoreError, ClientError

from app.ratelimit import (
    ROUTE_ASK_BEN,
    ROUTE_CHAT,
    DynamoLimiter,
    MemoryLimiter,
    RateLimitError,
    build_limiter,
    client_ip,
)


def test_client_ip_uses_the_last_forwarded_hop():
    """The load balancer appends the address it accepted."""
    assert client_ip("198.51.100.9, 203.0.113.8", "10.0.0.1") == "203.0.113.8"
    assert client_ip(" , ", "10.0.0.1") == "10.0.0.1"
    assert client_ip("", " 10.0.0.1 ") == "10.0.0.1"


def test_memory_blocks_at_the_window_and_keeps_addresses_apart():
    """Ten chats per minute, three Ask Ben calls per hour, counted per address."""
    now = datetime.fromtimestamp(1_700_000_000, UTC)
    limiter = MemoryLimiter(now=lambda: now)
    for _ in range(10):
        assert limiter.allow("203.0.113.8", ROUTE_CHAT)
    assert limiter.allow("203.0.113.8", ROUTE_CHAT) is False
    assert limiter.allow("203.0.113.9", ROUTE_CHAT)
    for _ in range(3):
        assert limiter.allow("203.0.113.8", ROUTE_ASK_BEN)
    assert limiter.allow("203.0.113.8", ROUTE_ASK_BEN) is False


def test_memory_rollover_keeps_the_five_minute_window():
    """A new minute does not reset the five-minute chat budget."""
    # 1700000100 is on both a minute and a five-minute boundary.
    base = 1_700_000_100
    now = {"t": datetime.fromtimestamp(base, UTC)}
    limiter = MemoryLimiter(now=lambda: now["t"])
    for minute in range(3):
        now["t"] = datetime.fromtimestamp(base + 61 * minute, UTC)
        for _ in range(10):
            assert limiter.allow("203.0.113.8", ROUTE_CHAT)
    now["t"] = datetime.fromtimestamp(base + 61 * 3, UTC)
    assert limiter.allow("203.0.113.8", ROUTE_CHAT) is False


def test_memory_rejects_bad_input_and_defaults_the_clock():
    """A blank address or unknown route is an outage, not a quiet allow."""
    limiter = MemoryLimiter()
    assert limiter.allow("203.0.113.8", ROUTE_ASK_BEN)
    with pytest.raises(RateLimitError, match="address"):
        limiter.allow("  ", ROUTE_CHAT)
    with pytest.raises(RateLimitError, match="unknown"):
        limiter.allow("203.0.113.8", "nope")


class ScriptDynamo:
    """UpdateItem stand-in that returns scripted results."""

    def __init__(self, results: list[object]) -> None:
        """Queue each update_item result. None means success."""
        self._results = results
        self.calls: list[dict] = []

    def update_item(self, **kwargs: object) -> None:
        """Record the call and raise or return the next scripted result."""
        self.calls.append(kwargs)
        result = self._results.pop(0)
        if isinstance(result, Exception):
            raise result


def test_dynamo_allow_writes_both_chat_windows():
    """A chat turn increments the one-minute and five-minute keys."""
    now = datetime.fromtimestamp(1_700_000_100, UTC)
    fake = ScriptDynamo([None, None])
    limiter = DynamoLimiter("talktoben-rate-limit", fake, now=lambda: now)
    assert limiter.allow("203.0.113.8", ROUTE_CHAT)
    assert len(fake.calls) == 2
    start = int(now.timestamp()) // 60 * 60
    assert fake.calls[0]["Key"] == {"pk": {"S": f"203.0.113.8#chat#60#{start}"}}
    assert fake.calls[0]["TableName"] == "talktoben-rate-limit"
    assert fake.calls[0]["ExpressionAttributeValues"][":limit"] == {"N": "10"}


def test_dynamo_stops_when_a_window_is_exhausted():
    """A conditional check is a block, and later windows are not incremented."""
    denied = ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "no"}},
        "UpdateItem",
    )
    fake = ScriptDynamo([denied])
    limiter = DynamoLimiter("t", fake, now=lambda: datetime.fromtimestamp(1_700_000_100, UTC))
    assert limiter.allow("203.0.113.8", ROUTE_CHAT) is False
    assert len(fake.calls) == 1


def test_dynamo_outage_and_blank_address():
    """Store errors and a missing address surface as RateLimitError."""
    throttled = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "no"}},
        "UpdateItem",
    )
    limiter = DynamoLimiter("t", ScriptDynamo([throttled]))
    with pytest.raises(RateLimitError, match="update rate limit"):
        limiter.allow("203.0.113.8", ROUTE_ASK_BEN)
    broken = ClientError({"Error": {"Code": "X", "Message": "no"}}, "UpdateItem")
    broken.response = "nope"
    with pytest.raises(RateLimitError):
        DynamoLimiter("t", ScriptDynamo([broken])).allow("203.0.113.8", ROUTE_ASK_BEN)
    with pytest.raises(RateLimitError):
        DynamoLimiter("t", ScriptDynamo([BotoCoreError()])).allow("203.0.113.8", ROUTE_ASK_BEN)
    with pytest.raises(RateLimitError, match="address"):
        DynamoLimiter("t", ScriptDynamo([])).allow("", ROUTE_CHAT)


def test_build_limiter_selects_memory_or_dynamo(monkeypatch: pytest.MonkeyPatch):
    """An empty table stays in-process. A name builds a DynamoDB client."""
    assert isinstance(build_limiter("  ", "us-east-2"), MemoryLimiter)
    seen: list[str] = []

    def fake_client(name: str, region_name: str) -> object:
        """Record the region and return a stand-in client."""
        assert name == "dynamodb"
        seen.append(region_name)
        return object()

    monkeypatch.setattr("app.ratelimit.boto3.client", fake_client)
    assert isinstance(build_limiter(" talktoben-rate-limit ", " eu-west-1 "), DynamoLimiter)
    assert isinstance(build_limiter("t", " "), DynamoLimiter)
    injected = object()
    limiter = build_limiter("t", "us-east-2", client=injected)
    assert isinstance(limiter, DynamoLimiter)
    assert limiter._client is injected
    assert seen == ["eu-west-1", "us-east-2"]
