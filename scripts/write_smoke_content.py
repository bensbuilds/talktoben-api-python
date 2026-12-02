"""Write the synthetic content bundle used by the image smoke test."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from app.models import KNOWLEDGE_ORDER

PROFILE = {
    "name": "Smoke Test",
    "displayName": "Smoke",
    "headline": "Engineer",
    "location": "Remote",
    "summary": "Synthetic profile for the image smoke test.",
    "photoUrl": "/images/portraits/portrait.jpg",
    "disclosure": "AI representation",
    "placeholder": True,
    "focusAreas": [{"title": "Build", "detail": "Ships software"}],
    "skills": ["Python"],
    "starters": ["Is this working?"],
    "openingMessage": "Hi.",
    "links": {},
}


def write_smoke_content(root: Path) -> None:
    """Write a loadable profile and knowledge bundle under `root`.

    Modes are opened up so the image user can read a root-owned bind mount.
    """
    root.mkdir(parents=True, exist_ok=True)
    (root / "profile.json").write_text(json.dumps(PROFILE), encoding="utf-8")
    knowledge = root / "knowledge"
    knowledge.mkdir()
    for name in KNOWLEDGE_ORDER:
        (knowledge / name).write_text(f"# {name}\nplaceholder note\n", encoding="utf-8")
    (root / "audiences").mkdir()
    root.chmod(0o755)
    for path in root.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)


def main() -> None:
    """Write the bundle to the directory given as the first argument."""
    if len(sys.argv) != 2:
        raise SystemExit("usage: write_smoke_content.py DIRECTORY")
    write_smoke_content(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
