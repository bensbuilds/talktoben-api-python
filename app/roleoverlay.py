"""Build an audience overlay from a public job-posting URL.

The overlay re-ranks approved facts. It does not add biography.
"""

from __future__ import annotations

import hashlib
import html
import ipaddress
import re
import socket
import threading
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.models import Audience

MAX_URL_BYTES = 2000
MAX_POSTING_BYTES = 1 << 20
MAX_REDIRECTS = 3
MIN_POSTING_CHARS = 40
MAX_TITLE_CHARS = 140
MAX_EXCERPT_CHARS = 1200

INVALID_URL = "url must be an https link"
PRIVATE_HOST = "url host is not public"
FETCH_FAILED = "the posting could not be fetched"
NOT_POSTING = "that page did not include a job posting"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_HIDDEN = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.I | re.S)
_TAGS = re.compile(r"<[^>]+>", re.S)
_SPACE = re.compile(r"\s+")
_SKIP_LABELS = frozenset(
    {
        "www",
        "jobs",
        "job-boards",
        "boards",
        "careers",
        "api",
        "com",
        "io",
        "ai",
        "dev",
        "org",
        "net",
    }
)


class RoleOverlayError(Exception):
    """A visitor-safe failure while reading a posting or writing an overlay."""


class OverlayStore:
    """Generated overlays for profile and chat lookups."""

    def __init__(self) -> None:
        """Start with no overlays."""
        self._lock = threading.Lock()
        self._by_id: dict[str, Audience] = {}

    def put(self, audience: Audience) -> None:
        """Save an overlay, replacing any earlier one with the same id."""
        with self._lock:
            self._by_id[audience.id] = audience

    def lookup(self, audience_id: str | None) -> Audience | None:
        """Return a generated overlay, or None when the id is blank or unknown."""
        if not audience_id or not audience_id.strip():
            return None
        with self._lock:
            return self._by_id.get(audience_id.strip())

    def list(self) -> list[Audience]:
        """Return the generated overlays."""
        with self._lock:
            return list(self._by_id.values())


def canonical_url(raw: str) -> str:
    """Return the posting URL the overlay id is hashed from.

    An Owner.com careers link that carries an Ashby job id is read from Ashby,
    because the marketing page does not include the posting.
    """
    raw = raw.strip()
    if not raw or len(raw) > MAX_URL_BYTES:
        raise RoleOverlayError(INVALID_URL)
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        raise RoleOverlayError(INVALID_URL)
    if _blocked_host(host):
        raise RoleOverlayError(PRIVATE_HOST)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        _public_ip(ip)
    port = parsed.port
    netloc = host if port in (None, 443) else f"{host}:{port}"
    if host == "owner.com" or host == "www.owner.com":
        found = _UUID.search(raw)
        if found:
            netloc = "jobs.ashbyhq.com"
            path = f"/owner/{found.group(0).lower()}"
            return urlunsplit(("https", netloc, path, "", ""))
    return urlunsplit(("https", netloc, parsed.path, parsed.query, ""))


def role_id(canonical: str) -> str:
    """Return the audience id for a canonical posting URL."""
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    return f"role-{digest[:16]}"


def fetch_posting(url: str) -> str:
    """Download a public https posting."""
    with httpx.Client(timeout=20.0) as client:
        return read_posting(url, client)


def read_posting(url: str, client: httpx.Client) -> str:
    """Download `url` with `client` after the host is checked."""
    canonical = canonical_url(url)
    _assert_public(urlsplit(canonical).hostname or "")
    return _follow(client, canonical, 0)


def create_overlay(canonical: str, fetch, store: OverlayStore) -> Iterator[tuple[str, dict]]:
    """Yield progress events and a done event, storing the overlay once."""
    existing = store.lookup(role_id(canonical))
    if existing is not None:
        yield "progress", {"step": "saved", "label": "Using the saved overlay"}
        yield "done", _done(existing)
        return
    yield "progress", {"step": "check", "label": "Checking the link"}
    yield "progress", {"step": "fetch", "label": "Fetching the posting"}
    try:
        body = fetch(canonical)
    except RoleOverlayError:
        raise
    except Exception as exc:
        raise RoleOverlayError(FETCH_FAILED) from exc
    yield "progress", {"step": "read", "label": "Reading the role"}
    posting = _extract(canonical, body)
    yield "progress", {"step": "write", "label": "Writing the overlay"}
    audience = _draft(role_id(canonical), posting)
    store.put(audience)
    yield "done", _done(audience)


def _done(audience: Audience) -> dict:
    """Return the public id, label, and company for a done event."""
    return {"id": audience.id, "label": audience.label, "company": audience.company}


def _follow(client: httpx.Client, url: str, hops: int) -> str:
    """GET `url`, following a few public redirects."""
    if hops >= MAX_REDIRECTS:
        raise RoleOverlayError(FETCH_FAILED)
    try:
        response = client.get(
            url,
            headers={
                "Accept": "text/html, text/plain;q=0.9",
                "User-Agent": "TalkToBen role overlay",
            },
        )
    except httpx.HTTPError as exc:
        raise RoleOverlayError(FETCH_FAILED) from exc
    if response.status_code in {301, 302, 303, 307, 308}:
        location = response.headers.get("location") or ""
        if not location:
            raise RoleOverlayError(FETCH_FAILED)
        nxt = str(httpx.URL(url).join(location))
        canonical = canonical_url(nxt)
        _assert_public(urlsplit(canonical).hostname or "")
        return _follow(client, canonical, hops + 1)
    if response.status_code != 200:
        raise RoleOverlayError(FETCH_FAILED)
    return response.text[:MAX_POSTING_BYTES]


def _assert_public(host: str) -> None:
    """Raise when `host` is local, private, or cannot be resolved."""
    host = host.strip().lower().rstrip(".")
    if not host or _blocked_host(host):
        raise RoleOverlayError(PRIVATE_HOST)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        _public_ip(ip)
        return
    try:
        ips = _lookup_ips(host)
    except OSError as exc:
        raise RoleOverlayError(FETCH_FAILED) from exc
    if not ips:
        raise RoleOverlayError(FETCH_FAILED)
    for item in ips:
        _public_ip(item)


def _lookup_ips(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve `host` to IP addresses."""
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [ipaddress.ip_address(info[4][0]) for info in infos]


def _public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    """Raise when `ip` is not a public address."""
    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    ):
        raise RoleOverlayError(PRIVATE_HOST)
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        raise RoleOverlayError(PRIVATE_HOST)


def _blocked_host(host: str) -> bool:
    """Return true for loopback names and the cloud metadata host."""
    host = host.lower().rstrip(".")
    return host == "localhost" or host.endswith(".localhost") or host == "metadata.google.internal"


def _extract(page_url: str, body: str) -> dict[str, str]:
    """Pull a title, company, and plain-text excerpt from a posting page."""
    title, company = _split_title(_page_title(body))
    text = _plain_text(body)
    if len(text) < MIN_POSTING_CHARS:
        raise RoleOverlayError(NOT_POSTING)
    if not company:
        company = _company_from_url(page_url) or "the company"
    if not title:
        title = "this role"
    return {"title": title, "company": company, "text": text[:MAX_EXCERPT_CHARS].strip()}


def _draft(audience_id: str, posting: dict[str, str]) -> Audience:
    """Build a validated audience document from an extracted posting."""
    title = posting["title"]
    company = posting["company"]
    try:
        audience = Audience(
            id=audience_id,
            label=f"{company} — {title}",
            company=company,
            summary=(
                f"This view is tuned for the {title} role at {company}. "
                "It re-ranks approved experience toward what that posting describes."
            ),
            openingMessage=(
                f"Hey — this view is tuned for {company}'s {title} posting. "
                "Ask how my background overlaps that role, including where it does not."
            ),
            starters=[
                f"How does your experience map to the {title} role at {company}?",
                "Which parts of this posting overlap with your background?",
                "Where would you be a weaker match for this role?",
            ],
            guidance=_guidance(posting),
        )
        audience.validate_document()
    except ValueError as exc:
        raise RoleOverlayError(NOT_POSTING) from exc
    return audience


def _guidance(posting: dict[str, str]) -> str:
    """Write the prompt guidance that may only re-rank approved notes."""
    return (
        f"The visitor opened a link framed for {posting['company']}'s {posting['title']} posting.\n\n"
        "Role context, for framing only. This is not new biography:\n"
        f"{posting['text']}\n\n"
        "Voice and framing:\n"
        "- Lead with overall experience and capabilities, not with a single employer as the story.\n"
        "- Name an employer when the visitor asks where something happened. "
        "Do not invent employers, titles, projects, metrics, or personal details to fit this posting.\n"
        "- When the posting asks for a technology the approved notes do not show as Ben's primary stack, "
        "say that gap plainly.\n"
        "- Do not claim that Ben applied, interviewed, or has an offer.\n"
        "- Leave compensation, equity, and visa details out of Ben's story.\n\n"
        "Prioritize approved notes that overlap the posting. "
        "If the notes do not support a claim, say so in the usual unknown style."
    )


def _page_title(body: str) -> str:
    """Return the plain text of the first title element."""
    match = _TITLE.search(body)
    if not match:
        return ""
    return _plain_text(match.group(1))[:MAX_TITLE_CHARS].strip()


def _split_title(title: str) -> tuple[str, str]:
    """Split a title into a role and a company when a separator is present."""
    title = title.strip()
    for sep in (" @ ", " | ", " — ", " - "):
        role, separator, company = title.partition(sep)
        if separator and role.strip() and company.strip():
            return role.strip(), company.strip()
    return title, ""


def _plain_text(raw: str) -> str:
    """Drop tags and scripts and collapse whitespace."""
    without_hidden = _HIDDEN.sub(" ", raw)
    without_tags = _TAGS.sub(" ", without_hidden)
    return _SPACE.sub(" ", html.unescape(without_tags)).strip()


def _company_from_url(raw: str) -> str:
    """Guess a company label from an Ashby, Greenhouse, or other host."""
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    parts = [part for part in parsed.path.split("/") if part]
    if host.endswith("ashbyhq.com") and parts:
        return _display_name(parts[0])
    if "greenhouse.io" in host and parts:
        return _display_name(parts[0])
    for label in host.split("."):
        if label and label not in _SKIP_LABELS:
            return _display_name(label)
    return ""


def _display_name(label: str) -> str:
    """Turn a url label into a short display name."""
    words = label.replace("-", " ").split()
    return " ".join(word[:1].upper() + word[1:].lower() for word in words)
