"""Persistent behavioural preferences, à la "contéstame siempre con audio":
said once, applied from then on without repeating it. Scoped per role, same
as ``pending``/``audit.log`` — one user (the owner) talks to each bot."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

KNOWN_KEYS = ("voice_default",)


def _path(data_dir: str, role: str) -> Path:
    base = Path(data_dir) / "preferences"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{role}.json"


def get(data_dir: str, role: str) -> dict:
    try:
        return json.loads(_path(data_dir, role).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def set_preference(data_dir: str, role: str, key: str, value: bool) -> dict:
    if key not in KNOWN_KEYS:
        return {"refused": True, "error": f"preferencia desconocida: {key}. Válidas: {', '.join(KNOWN_KEYS)}"}
    path = _path(data_dir, role)
    prefs = get(data_dir, role)
    prefs[key] = bool(value)

    # Atomic write, same pattern as ops.OpsMixin._save_pending.
    fd, tmp = tempfile.mkstemp(dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(prefs, handle, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return {"saved": True, "key": key, "value": bool(value)}
