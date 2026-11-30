"""Synthetic content builders shared across tests (never real knowledge)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from app.models import KNOWLEDGE_ORDER

PROFILE: dict = {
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

AUDIENCE: dict = {
    "id": "example",
    "label": "Example recruiter",
    "company": "Example Co",
    "headline": "Tailored headline",
    "summary": "Tailored summary",
    "openingMessage": "Hello for Example Co",
    "starters": ["Why Example Co?"],
    "guidance": "Prioritize backend work without inventing facts.",
}


def profile_doc(**overrides) -> dict:
    """Return a fresh valid profile document with `overrides` applied."""
    doc = copy.deepcopy(PROFILE)
    doc.update(overrides)
    return doc


def audience_doc(**overrides) -> dict:
    """Return a fresh valid audience document with `overrides` applied."""
    doc = copy.deepcopy(AUDIENCE)
    doc.update(overrides)
    return doc


def knowledge_files() -> dict[str, str]:
    """Return a complete synthetic knowledge map."""
    return {name: f"# {name}\nplaceholder note" for name in KNOWLEDGE_ORDER}


def write_content(root: Path) -> Path:
    """Write synthetic profile, knowledge, and audience files under `root`."""
    (root / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    knowledge = root / "knowledge"
    knowledge.mkdir()
    for name, content in knowledge_files().items():
        (knowledge / name).write_text(content, encoding="utf-8")
    audiences = root / "audiences"
    audiences.mkdir()
    (audiences / "example.json").write_text(json.dumps(AUDIENCE), encoding="utf-8")
    return root


def read_jsonl(path: Path) -> list[dict]:
    """Parse a JSONL file into a list of dicts."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
