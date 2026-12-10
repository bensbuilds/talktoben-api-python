"""Shared fixtures: synthetic content directories and configured test clients."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from tests.helpers import write_content

ENV_KEYS = (
    "ADDR",
    "PORT",
    "CORS_ALLOWED_ORIGIN",
    "LOG_LEVEL",
    "LOG_FORMAT",
    "CHAT_PROVIDER",
    "OPENAI_API_KEY",
    "OPENAI_MODEL",
    "OPENAI_MAX_OUTPUT_TOKENS",
    "ASK_BEN_LOG_PATH",
    "ASK_BEN_WEBHOOK_URL",
    "CHAT_QUESTION_LOG_PATH",
    "CONTENT_S3_BUCKET",
    "CONTENT_DIR",
    "AWS_REGION",
    "RATE_LIMIT_TABLE",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Isolate every test from ambient settings, `.env`, and the settings cache."""
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    # Run from a directory with no `.env` so a developer's local file is never read.
    monkeypatch.chdir(Path(__file__).parent)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture()
def content_dir(tmp_path: Path) -> Path:
    """Synthetic content directory (never real knowledge)."""
    root = tmp_path / "content"
    root.mkdir()
    return write_content(root)


@pytest.fixture()
def log_dir(tmp_path: Path) -> Path:
    """Directory holding the chat and ask-ben JSONL logs."""
    return tmp_path / "logs"


def _fixture_posting(_url: str) -> str:
    """Posting HTML used by the test client so contract cases do not fetch the network."""
    return "<title>Senior Backend Engineer @ Example.com</title><p>" + ("systems " * 30) + "</p>"


@pytest.fixture()
def make_client(
    content_dir: Path, log_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., AbstractContextManager[TestClient]]:
    """Return a context manager factory booting the app with env overrides."""

    @contextmanager
    def _make(**env: str) -> Iterator[TestClient]:
        base = {
            "CONTENT_DIR": str(content_dir),
            "CHAT_PROVIDER": "stub",
            "CHAT_QUESTION_LOG_PATH": str(log_dir / "chat.jsonl"),
            "ASK_BEN_LOG_PATH": str(log_dir / "ask-ben.jsonl"),
        }
        for key, value in {**base, **env}.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()
        from app.main import app

        with TestClient(app) as test_client:
            app.state.fetch_posting = _fixture_posting
            yield test_client

    return _make


@pytest.fixture()
def client(make_client) -> Iterator[TestClient]:
    """Test client using the stub chat provider and temp logs."""
    with make_client() as test_client:
        yield test_client
