from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def content_dir(tmp_path: Path) -> Path:
    profile = {
        "name": "Benjamin Gregg",
        "displayName": "Ben",
        "headline": "Engineer",
        "location": "Remote",
        "summary": "Summary",
        "photoUrl": "/images/portraits/portrait.jpg",
        "disclosure": "AI representation",
        "placeholder": True,
        "focusAreas": [{"title": "Build", "detail": "Ships software"}],
        "skills": ["Go", "Python"],
        "starters": ["What have you built recently?"],
        "openingMessage": "Hi — ask me anything public.",
        "links": {},
    }
    (tmp_path / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
    knowledge = tmp_path / "knowledge"
    knowledge.mkdir()
    for name in [
        "persona.md",
        "summary.md",
        "site.md",
        "personal.md",
        "employment.md",
        "skills.md",
        "projects.md",
        "engineering.md",
        "interview.md",
        "interests.md",
    ]:
        (knowledge / name).write_text(f"# {name}\nplaceholder note", encoding="utf-8")
    audiences = tmp_path / "audiences"
    audiences.mkdir()
    (audiences / "example.json").write_text(
        json.dumps(
            {
                "id": "example",
                "label": "Example recruiter",
                "company": "Example Co",
                "headline": "Tailored headline",
                "summary": "Tailored summary",
                "openingMessage": "Hello for Example Co",
                "starters": ["Why Example Co?"],
                "guidance": "Prioritize backend work without inventing facts.",
            }
        ),
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture()
def client(content_dir: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CONTENT_DIR", str(content_dir))
    monkeypatch.setenv("CHAT_PROVIDER", "stub")
    monkeypatch.delenv("CONTENT_S3_BUCKET", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from app.config import get_settings
    from app.main import app

    get_settings.cache_clear()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()


def test_health(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_profile_default_and_audience(client: TestClient):
    default = client.get("/api/profile")
    assert default.status_code == 200
    body = default.json()
    assert body["displayName"] == "Ben"
    assert body.get("audience") is None

    overlay = client.get("/api/profile", params={"for": "example"})
    assert overlay.status_code == 200
    tailored = overlay.json()
    assert tailored["headline"] == "Tailored headline"
    assert tailored["audience"]["id"] == "example"


def test_chat_stub_sse(client: TestClient):
    with client.stream(
        "POST",
        "/api/chat",
        json={"messages": [{"role": "user", "content": "Hello"}]},
    ) as response:
        assert response.status_code == 200
        text = "".join(response.iter_text())
    assert "event: token" in text
    assert "event: done" in text
