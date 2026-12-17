from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

MAX_TURNS = 16
# A pasted bank export or a huge tool dump must not follow the bot forever.
MAX_STORED_CHARS = 1200
MAX_TOTAL_CHARS = 18000
_lock = threading.Lock()


def _dir(root: str | None = None) -> Path:
    path = Path(root or os.environ.get("MEMORY_DIR", "/data/memory"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _path(role: str, user_id: int, root: str | None = None) -> Path:
    return _dir(root) / f"{role}-{user_id}.jsonl"


def load(role: str, user_id: int, root: str | None = None) -> list[dict]:
    path = _path(role, user_id, root)
    if not path.exists():
        return []
    exchanges: list[list[dict]] = []
    with _lock, path.open(encoding="utf-8") as fh:
        for line in fh:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            user = dict(record["user"])
            assistant = dict(record["assistant"])
            user["content"] = _trim(user.get("content", ""))
            assistant["content"] = _trim(assistant.get("content", ""))
            if "reasoning_content" in assistant:
                assistant["reasoning_content"] = _trim(assistant["reasoning_content"])
            exchanges.append([user, assistant])

    # Newest-first budget: pasted statements or long replies never flood the prompt.
    kept: list[list[dict]] = []
    budget = MAX_TOTAL_CHARS
    for exchange in reversed(exchanges[-MAX_TURNS:]):
        cost = sum(len(m.get("content", "")) for m in exchange)
        if cost > budget and kept:
            break
        kept.append(exchange)
        budget -= cost
    kept.reverse()

    messages: list[dict] = []
    for exchange in kept:
        messages.extend(exchange)
    return messages


def _trim(text: str, limit: int = MAX_STORED_CHARS) -> str:
    """Keep the head and tail of oversized content, never a torn mid-sentence."""
    text = text or ""
    if len(text) <= limit:
        return text
    head = int(limit * 0.65)
    tail = limit - head - 20
    return f"{text[:head]}\n[...recortado {len(text) - limit} caracteres...]\n{text[-tail:]}"


def save_exchange(
    role: str,
    user_id: int,
    user_text: str,
    answer: str,
    reasoning: str | None = None,
    root: str | None = None,
) -> None:
    assistant: dict = {"role": "assistant", "content": answer}
    if reasoning is not None:
        assistant["reasoning_content"] = reasoning
    record = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "user": {"role": "user", "content": _trim(user_text)},
        "assistant": {**assistant, "content": _trim(answer)},
    }
    if "reasoning_content" in record["assistant"]:
        record["assistant"]["reasoning_content"] = _trim(record["assistant"]["reasoning_content"])
    path = _path(role, user_id, root)
    with _lock, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def reset(role: str, user_id: int, root: str | None = None) -> None:
    path = _path(role, user_id, root)
    with _lock:
        path.unlink(missing_ok=True)


def search(role: str, query: str, limit: int = 5, root: str | None = None) -> list[dict]:
    """Recall older exchanges beyond the sliding window.

    The full history lives on disk; load() only returns the last turns. This
    keyword-scores every stored exchange for `role` (all users) so a bot can
    remember something said long ago. Returns newest-first on ties.
    """
    terms = [t for t in "".join(c.lower() if c.isalnum() else " " for c in str(query)).split() if len(t) > 2]
    if not terms:
        return []
    scored: list[tuple[float, str, str, str]] = []
    for path in _dir(root).glob(f"{role}-*.jsonl"):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            u = str(record.get("user", {}).get("content", ""))
            a = str(record.get("assistant", {}).get("content", ""))
            hay = f"{u}\n{a}".lower()
            score = sum(hay.count(t) for t in terms)
            if score:
                scored.append((score, record.get("ts", ""), u, a))
    scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
    out = []
    for score, ts, u, a in scored[:limit]:
        out.append({"fecha": ts[:10], "tú": _trim(u, 300), "respuesta": _trim(a, 500)})
    return out
