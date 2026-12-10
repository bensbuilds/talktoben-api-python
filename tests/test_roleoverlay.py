"""Role overlay URL checks, fetching, and audience drafts."""

from __future__ import annotations

import ipaddress
import socket

import httpx
import pytest

from app.roleoverlay import (
    FETCH_FAILED,
    INVALID_URL,
    NOT_POSTING,
    PRIVATE_HOST,
    OverlayStore,
    RoleOverlayError,
    _assert_public,
    _company_from_url,
    _draft,
    _lookup_ips,
    canonical_url,
    create_overlay,
    fetch_posting,
    read_posting,
    role_id,
)

OWNER = "https://www.owner.com/careers/role?=0b373b8f-ca11-4a4a-ad68-76ffd79a35d6"
ASHBY = "https://jobs.ashbyhq.com/owner/0b373b8f-ca11-4a4a-ad68-76ffd79a35d6"
ROLE = "role-0e3663d616e3abbc"
PAGE = "<title>Senior Backend Engineer @ Example.com</title><p>" + ("systems " * 30) + "</p>"


def test_canonical_url_rewrites_owner_and_rejects_private_hosts():
    """Owner careers links become the Ashby posting, and unsafe URLs are refused."""
    assert canonical_url(OWNER) == ASHBY
    assert role_id(ASHBY) == ROLE
    assert canonical_url("https://EXAMPLE.com:443/jobs/1#top") == "https://example.com/jobs/1"
    assert canonical_url("https://example.com:8443/jobs/1") == "https://example.com:8443/jobs/1"
    assert canonical_url("https://8.8.8.8/jobs") == "https://8.8.8.8/jobs"
    assert canonical_url("https://owner.com/careers") == "https://owner.com/careers"
    for raw in (
        "",
        "   ",
        "http://example.com/jobs",
        "https://user:pass@example.com/jobs",
        "https://",
        "https://" + ("a" * 2100),
        "https://localhost/jobs",
        "https://api.localhost/jobs",
        "https://metadata.google.internal/latest",
        "https://127.0.0.1/jobs",
        "https://10.1.2.3/jobs",
        "https://169.254.169.254/latest",
        "https://0.0.0.0/jobs",
        "https://224.0.0.1/jobs",
        "https://100.64.1.1/jobs",
        "https://[::1]/jobs",
    ):
        with pytest.raises(RoleOverlayError):
            canonical_url(raw)
    with pytest.raises(RoleOverlayError, match=PRIVATE_HOST):
        canonical_url("https://127.0.0.1/jobs")
    with pytest.raises(RoleOverlayError, match=INVALID_URL):
        canonical_url("notaurl")


def test_assert_public_host(monkeypatch: pytest.MonkeyPatch):
    """DNS results must all be public addresses."""
    with pytest.raises(RoleOverlayError, match=PRIVATE_HOST):
        _assert_public(" ")
    _assert_public("8.8.8.8")
    monkeypatch.setattr(
        "app.roleoverlay._lookup_ips", lambda _host: (_ for _ in ()).throw(OSError("dns"))
    )
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        _assert_public("example.com")
    monkeypatch.setattr("app.roleoverlay._lookup_ips", lambda _host: [])
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        _assert_public("example.com")
    monkeypatch.setattr(
        "app.roleoverlay._lookup_ips",
        lambda _host: [ipaddress.ip_address("1.1.1.1"), ipaddress.ip_address("10.0.0.1")],
    )
    with pytest.raises(RoleOverlayError, match=PRIVATE_HOST):
        _assert_public("example.com")
    monkeypatch.setattr(
        "app.roleoverlay._lookup_ips", lambda _host: [ipaddress.ip_address("1.1.1.1")]
    )
    _assert_public("example.com")
    assert _lookup_ips("localhost")


class _Response:
    def __init__(self, status: int, text: str = "", location: str = ""):
        self.status_code = status
        self.text = text
        self.headers = {"location": location} if location else {}


class _Client:
    def __init__(self, responses: list[_Response]):
        self.responses = list(responses)
        self.urls: list[str] = []

    def get(self, url: str, headers: dict | None = None):
        self.urls.append(url)
        if not self.responses:
            raise httpx.ConnectError("dial")
        return self.responses.pop(0)


def test_read_posting_follows_public_redirects_and_stops(monkeypatch: pytest.MonkeyPatch):
    """Redirects are checked again, and a private hop or a long chain fails."""
    monkeypatch.setattr(
        "app.roleoverlay._lookup_ips", lambda _host: [ipaddress.ip_address("1.1.1.1")]
    )
    page = _Client([_Response(302, location="https://example.com/final"), _Response(200, PAGE)])
    assert "Senior Backend Engineer" in read_posting("https://example.com/start", page)
    missing = _Client([_Response(404, "no")])
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        read_posting("https://example.com/missing", missing)
    empty_hop = _Client([_Response(302)])
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        read_posting("https://example.com/hop", empty_hop)
    private = _Client([_Response(302, location="https://127.0.0.1/secret")])
    with pytest.raises(RoleOverlayError, match=PRIVATE_HOST):
        read_posting("https://example.com/hop", private)
    loop = _Client([_Response(302, location="https://example.com/again")] * 4)
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        read_posting("https://example.com/loop", loop)
    down = _Client([])
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        read_posting("https://example.com/down", down)


def test_fetch_posting_uses_httpx(monkeypatch: pytest.MonkeyPatch):
    """The production helper opens and closes an httpx client."""
    monkeypatch.setattr(
        "app.roleoverlay._lookup_ips", lambda _host: [ipaddress.ip_address("1.1.1.1")]
    )

    class _Opened:
        def __enter__(self):
            return _Client([_Response(200, PAGE)])

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr("app.roleoverlay.httpx.Client", lambda timeout: _Opened())
    assert "systems" in fetch_posting("https://example.com/jobs/1")


def test_create_overlay_stores_and_reuses():
    """The first call stores an audience. The second call reports the saved copy."""
    store = OverlayStore()
    assert store.lookup(None) is None
    assert store.lookup("  ") is None
    events = list(create_overlay(ASHBY, lambda _url: PAGE, store))
    assert [event for event, _data in events] == [
        "progress",
        "progress",
        "progress",
        "progress",
        "done",
    ]
    assert events[-1][1]["id"] == ROLE
    assert store.lookup(f"  {ROLE} ") is not None
    assert len(store.list()) == 1
    saved = list(
        create_overlay(ASHBY, lambda _url: (_ for _ in ()).throw(AssertionError("fetched")), store)
    )
    assert saved[0][1]["step"] == "saved"
    with pytest.raises(RoleOverlayError, match=NOT_POSTING):
        list(create_overlay("https://com/jobs", lambda _url: "<p>short</p>", store))
    fallback = list(
        create_overlay(
            "https://com/jobs", lambda _url: "<div>" + ("platform " * 20) + "</div>", store
        )
    )
    assert fallback[-1][1]["company"] == "the company"
    assert "this role" in fallback[-1][1]["label"]
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        list(
            create_overlay(
                ASHBY, lambda _url: (_ for _ in ()).throw(RuntimeError("down")), OverlayStore()
            )
        )
    with pytest.raises(RoleOverlayError, match=FETCH_FAILED):
        list(
            create_overlay(
                ASHBY,
                lambda _url: (_ for _ in ()).throw(RoleOverlayError(FETCH_FAILED)),
                OverlayStore(),
            )
        )
    assert _company_from_url("https://jobs.ashbyhq.com/owner/abc") == "Owner"
    assert _company_from_url("https://job-boards.greenhouse.io/seesaw/jobs/1") == "Seesaw"
    assert _company_from_url("https://jobs.ashbyhq.com") == "Ashbyhq"
    assert _company_from_url("https://boards.greenhouse.io") == "Greenhouse"
    with pytest.raises(RoleOverlayError, match=NOT_POSTING):
        _draft("BAD", {"title": "Role", "company": "Co", "text": "notes"})


def test_lookup_ips_reads_getaddrinfo(monkeypatch: pytest.MonkeyPatch):
    """Address info tuples become ipaddress values."""
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("1.1.1.1", 443))],
    )
    assert _lookup_ips("example.com") == [ipaddress.ip_address("1.1.1.1")]
