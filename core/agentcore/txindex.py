"""Local index of imported transactions.

Firefly accepts the same `external_id` twice and its search endpoint is slow
and fuzzy, so deduplication is decided here first: a SQLite table keyed by a
deterministic hash of the movement. Re-importing a statement is then free.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


def _db_path(root: str | None = None) -> Path:
    base = Path(root or os.environ.get("MEMORY_DIR", "/data/memory"))
    base.mkdir(parents=True, exist_ok=True)
    return base / "imported_tx.sqlite"


def _connect(root: str | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(str(_db_path(root)), timeout=20)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS imported (
            tx_hash TEXT PRIMARY KEY,
            account TEXT,
            date TEXT,
            amount REAL,
            description TEXT,
            firefly_id TEXT,
            imported_at TEXT
        );
        """
    )
    return connection


def movement_hash(
    date: str | None,
    amount: float,
    balance: float | None,
    description: str,
    account: str | None,
) -> str:
    seed = "|".join(
        [
            (date or "")[:10],
            f"{float(amount):.2f}",
            "" if balance is None else f"{float(balance):.2f}",
            " ".join(str(description or "").lower().split())[:120],
            (account or "").lower(),
        ]
    )
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]


def already_imported(tx_hash: str, root: str | None = None) -> bool:
    if not tx_hash:
        return False
    with _connect(root) as db:
        return db.execute("SELECT 1 FROM imported WHERE tx_hash = ?", (tx_hash,)).fetchone() is not None


def remember(
    tx_hash: str,
    *,
    account: str | None = None,
    date: str | None = None,
    amount: float = 0.0,
    description: str = "",
    firefly_id: str | None = None,
    root: str | None = None,
) -> None:
    if not tx_hash:
        return
    with _connect(root) as db:
        db.execute(
            "INSERT OR REPLACE INTO imported "
            "(tx_hash, account, date, amount, description, firefly_id, imported_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                tx_hash,
                account,
                date,
                float(amount),
                str(description)[:160],
                firefly_id,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )


def stats(root: str | None = None) -> dict:
    with _connect(root) as db:
        row = db.execute("SELECT COUNT(*) AS n FROM imported").fetchone()
    return {"indexed": row["n"] if row else 0}
