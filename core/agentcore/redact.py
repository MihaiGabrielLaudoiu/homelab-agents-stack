from __future__ import annotations

from typing import Any

SECRET_MARKERS = ("key", "token", "secret", "password", "passwd", "auth")


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: "***" if any(marker in str(key).lower() for marker in SECRET_MARKERS) else redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value
