from __future__ import annotations

import os
from pathlib import Path

BUNDLED = Path(__file__).parent / "personas"
_cache: dict[str, tuple[float, str]] = {}


def persona_path(role: str) -> Path:
    custom = Path(os.environ.get("PERSONA_DIR", "/data/personas"))
    candidate = custom / f"{role}.md"
    if candidate.exists():
        return candidate
    return BUNDLED / f"{role}.md"


def load(role: str) -> str:
    path = persona_path(role)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return ""
    cached = _cache.get(role)
    if cached and cached[0] == mtime:
        return cached[1]
    text = path.read_text(encoding="utf-8")
    _cache[role] = (mtime, text)
    return text
