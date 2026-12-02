"""The image smoke fixture must be a bundle the API can load."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from app.content.loader import load_dir
from app.models import KNOWLEDGE_ORDER

ROOT = Path(__file__).resolve().parents[1]


def test_write_smoke_content_loads(tmp_path: Path) -> None:
    """Synthetic smoke content satisfies the loader used at container startup."""
    script = ROOT / "scripts" / "write_smoke_content.py"
    subprocess.run([sys.executable, str(script), str(tmp_path)], check=True)
    bundle = load_dir(tmp_path)
    assert bundle.profile.displayName == "Smoke"
    assert bundle.profile.placeholder is True
    assert [name for name, _ in bundle.knowledge.documents] == KNOWLEDGE_ORDER
    assert bundle.audiences == {}
