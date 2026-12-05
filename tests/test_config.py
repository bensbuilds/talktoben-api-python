"""Settings parsing and provider resolution."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings, get_settings


def make(**kwargs) -> Settings:
    """Build settings without reading any `.env` file."""
    return Settings(_env_file=None, **kwargs)


def test_cors_wildcard_rejected():
    """`*` is never an acceptable CORS origin."""
    with pytest.raises(ValidationError, match="explicit origin"):
        make(cors_allowed_origin="*")
    with pytest.raises(ValidationError, match="explicit origin"):
        make(cors_allowed_origin="https://talktoben.ai,*")
    with pytest.raises(ValidationError, match="explicit origin"):
        make(cors_allowed_origin="https://talktoben.ai,")


def test_cors_blank_defaults_to_localhost():
    """A blank origin falls back to the local dev origin."""
    assert make(cors_allowed_origin="  ").cors_allowed_origin == "http://localhost:3000"


def test_cors_origin_is_trimmed():
    """Surrounding whitespace is stripped from the origin."""
    assert make(cors_allowed_origin=" https://x.test ").cors_allowed_origin == "https://x.test"


def test_cors_joins_distinct_origins():
    """A comma-separated list keeps each distinct origin."""
    settings = make(cors_allowed_origin=" https://a.test, https://b.test,https://a.test ")
    assert settings.cors_allowed_origin == "https://a.test,https://b.test"
    assert settings.allowed_origins() == frozenset({"https://a.test", "https://b.test"})


def test_provider_auto_selects_stub_without_key():
    """No provider and no key resolves to stub."""
    assert make().resolved_provider() == "stub"


def test_provider_auto_selects_openai_with_key():
    """No provider but a key resolves to openai."""
    assert make(openai_api_key="sk-test").resolved_provider() == "openai"


def test_provider_explicit_values_are_case_insensitive():
    """Explicit providers are normalized."""
    assert make(chat_provider=" STUB ").resolved_provider() == "stub"
    assert make(chat_provider="OpenAI", openai_api_key="sk").resolved_provider() == "openai"


def test_provider_invalid_rejected():
    """Unknown providers are rejected."""
    with pytest.raises(ValueError, match='must be "openai" or "stub"'):
        make(chat_provider="bedrock").resolved_provider()


def test_provider_openai_requires_key():
    """The openai provider needs an API key."""
    with pytest.raises(ValueError, match="OPENAI_API_KEY is required"):
        make(chat_provider="openai").resolved_provider()


@pytest.mark.parametrize(
    ("kwargs", "env_port", "expected"),
    [
        ({"addr": ":9000"}, None, ("0.0.0.0", 9000)),
        ({"addr": ":", "port": 7000}, None, ("0.0.0.0", 7000)),
        ({"addr": "127.0.0.1:9001"}, None, ("127.0.0.1", 9001)),
        ({"addr": "localhost", "port": 7001}, None, ("localhost", 7001)),
        ({}, "4321", ("0.0.0.0", 4321)),
        ({}, None, ("0.0.0.0", 8080)),
    ],
)
def test_listen_host_port(monkeypatch, kwargs, env_port, expected):
    """ADDR wins, then PORT, then the default port."""
    if env_port:
        monkeypatch.setenv("PORT", env_port)
    assert make(**kwargs).listen_host_port() == expected


def test_get_settings_is_cached(monkeypatch):
    """get_settings returns the same instance until the cache is cleared."""
    monkeypatch.setenv("CHAT_PROVIDER", "stub")
    first = get_settings()
    assert get_settings() is first


def test_get_settings_validates_provider(monkeypatch):
    """Bad provider config fails at settings load time."""
    monkeypatch.setenv("CHAT_PROVIDER", "openai")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        get_settings()
