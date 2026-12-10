"""Per-address limits for chat and Ask Ben.

Production counts in one DynamoDB table shared with the Go API.
An empty table name keeps the counts in memory for local runs and tests.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any, Protocol

import boto3
from botocore.exceptions import BotoCoreError, ClientError

ROUTE_CHAT = "chat"
ROUTE_ASK_BEN = "ask-ben"
ROUTE_ROLE_OVERLAY = "role-overlay"

# Chat windows match the WAF rules. Ask Ben is tighter here because WAF cannot
# count fewer than 10 requests in a window.
_WINDOWS: dict[str, tuple[tuple[int, int], ...]] = {
    ROUTE_CHAT: ((60, 10), (300, 30)),
    ROUTE_ASK_BEN: ((3600, 3),),
    ROUTE_ROLE_OVERLAY: ((3600, 5),),
}


class RateLimitError(Exception):
    """The request counter could not be updated."""


class Limiter(Protocol):
    """Decides whether one caller may proceed for a route."""

    def allow(self, caller_ip: str, route: str) -> bool:
        """Return False when a window is exhausted. Raise RateLimitError on an outage."""


def client_ip(forwarded_for: str, remote: str) -> str:
    """Return the address the Express load balancer accepted.

    The balancer appends that address to X-Forwarded-For, so earlier values are ignored.
    Without a usable header, `remote` is the direct peer.
    """
    if forwarded_for:
        ip = forwarded_for.split(",")[-1].strip()
        if ip:
            return ip
    return remote.strip()


def _slots(caller_ip: str, route: str, now: datetime) -> list[tuple[str, int, int]]:
    """Return `(key, limit, expires)` for each window, or raise RateLimitError."""
    if not caller_ip.strip():
        raise RateLimitError("client address is missing")
    windows = _WINDOWS.get(route)
    if windows is None:
        raise RateLimitError(f"unknown rate limit route {route!r}")
    unix = int(now.timestamp())
    slots: list[tuple[str, int, int]] = []
    for seconds, limit in windows:
        start = unix // seconds * seconds
        slots.append((f"{caller_ip}#{route}#{seconds}#{start}", limit, start + seconds))
    return slots


class MemoryLimiter:
    """Process-local counter used when RATE_LIMIT_TABLE is unset."""

    def __init__(self, now: Any | None = None) -> None:
        """Count with `now`, or the wall clock when it is omitted."""
        self._now = now or (lambda: datetime.now(UTC))
        self._counts: dict[str, int] = {}
        self._expiry: dict[str, int] = {}
        self._lock = threading.Lock()

    def allow(self, caller_ip: str, route: str) -> bool:
        """Return whether `caller_ip` may call `route`."""
        now = self._now()
        slots = _slots(caller_ip, route, now)
        with self._lock:
            self._prune(int(now.timestamp()))
            for key, limit, _expires in slots:
                if self._counts.get(key, 0) >= limit:
                    return False
            for key, _limit, expires in slots:
                self._counts[key] = self._counts.get(key, 0) + 1
                self._expiry[key] = expires
        return True

    def _prune(self, unix: int) -> None:
        """Drop windows that have already ended."""
        expired = [key for key, expires in self._expiry.items() if expires <= unix]
        for key in expired:
            del self._counts[key]
            del self._expiry[key]


class DynamoLimiter:
    """Counter in the shared talktoben-rate-limit table."""

    def __init__(self, table: str, client: Any, now: Any | None = None) -> None:
        """Count in `table` using a DynamoDB client."""
        self._table = table
        self._client = client
        self._now = now or (lambda: datetime.now(UTC))

    def allow(self, caller_ip: str, route: str) -> bool:
        """Return whether `caller_ip` may call `route`."""
        for key, limit, expires in _slots(caller_ip, route, self._now()):
            if not self._increment(key, limit, expires):
                return False
        return True

    def _increment(self, key: str, limit: int, expires: int) -> bool:
        """Add one hit. A failed condition means the window is exhausted."""
        try:
            self._client.update_item(
                TableName=self._table,
                Key={"pk": {"S": key}},
                UpdateExpression="ADD hits :one SET expires = :exp",
                ConditionExpression="attribute_not_exists(hits) OR hits < :limit",
                ExpressionAttributeValues={
                    ":one": {"N": "1"},
                    ":limit": {"N": str(limit)},
                    ":exp": {"N": str(expires)},
                },
            )
        except ClientError as exc:
            code = (
                exc.response.get("Error", {}).get("Code", "")
                if isinstance(exc.response, dict)
                else ""
            )
            if code == "ConditionalCheckFailedException":
                return False
            raise RateLimitError("update rate limit") from exc
        except BotoCoreError as exc:
            raise RateLimitError("update rate limit") from exc
        return True


def build_limiter(table: str, region: str, client: Any | None = None) -> Limiter:
    """Return the shared counter, or an in-process one when no table is configured."""
    name = table.strip()
    if not name:
        return MemoryLimiter()
    if client is None:
        client = boto3.client("dynamodb", region_name=region.strip() or "us-east-2")
    return DynamoLimiter(name, client)
