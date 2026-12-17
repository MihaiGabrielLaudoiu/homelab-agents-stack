"""Permanent facts the agents keep about the owner and their setup.

Layer 1 of the three-layer memory: a small Markdown file that is injected into
every system prompt, so nothing important is ever lost to the sliding window.
"""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.Lock()
MAX_CHARS = 6000
DEFAULT_SECTIONS = ("Usuario y preferencias", "Infraestructura", "Finanzas", "Proyectos", "Estudio")


def _path(root: str | None = None) -> Path:
    base = Path(root or os.environ.get("MEMORY_DIR", "/data/memory"))
    base.mkdir(parents=True, exist_ok=True)
    return base / "facts.md"


def load(root: str | None = None) -> str:
    path = _path(root)
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")[:MAX_CHARS].strip()
    except OSError:
        return ""


def remember(section: str, fact: str, root: str | None = None) -> dict:
    fact = " ".join(str(fact).split())[:400]
    section = (section or "Usuario y preferencias").strip()[:60] or "Usuario y preferencias"
    if not fact:
        return {"saved": False, "error": "hecho vacío"}

    path = _path(root)
    with _lock:
        text = path.read_text(encoding="utf-8") if path.exists() else "# Hechos permanentes\n"
        lines = text.splitlines()
        header = f"## {section}"
        bullet = f"- {fact} ({datetime.now():%Y-%m-%d})"

        if any(line.strip() == bullet[:400] for line in lines):
            return {"saved": False, "reason": "ya estaba registrado", "section": section}

        try:
            start = next(i for i, line in enumerate(lines) if line.strip().lower() == header.lower())
        except StopIteration:
            lines += ["", header, bullet]
        else:
            end = len(lines)
            for index in range(start + 1, len(lines)):
                if lines[index].startswith("## "):
                    end = index
                    break
            lines.insert(end, bullet)

        path.write_text("\n".join(lines).strip() + "\n", encoding="utf-8")
    return {"saved": True, "section": section, "fact": fact}


def forget(query: str, root: str | None = None) -> dict:
    needle = " ".join(str(query).lower().split())
    if not needle:
        return {"removed": 0}
    path = _path(root)
    if not path.exists():
        return {"removed": 0}
    with _lock:
        lines = path.read_text(encoding="utf-8").splitlines()
        kept = [line for line in lines if not (line.startswith("- ") and needle in line.lower())]
        removed = len(lines) - len(kept)
        if removed:
            path.write_text("\n".join(kept).strip() + "\n", encoding="utf-8")
    return {"removed": removed}


def render_for_prompt(root: str | None = None) -> str:
    """Block appended to the system prompt; empty string when there is nothing."""
    content = load(root)
    if not content:
        return ""
    body = re.sub(r"^#+ .*$", "", content, flags=re.M).strip()
    if not body:
        return ""
    return (
        "## Hechos permanentes sobre el propietario (no los contradigas; amplíalos con remember_fact)\n"
        f"{body}"
    )
