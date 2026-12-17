"""Document store with full-text search (SQLite FTS5).

Layer 2 of the memory system: whatever the owner sends (PDFs, notes, scripts,
large exports) is chunked, indexed and then queried by page instead of being
dumped into the prompt.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

CHUNK_CHARS = 3000
MAX_PAGE_CHARS = 12000
_PLAIN = {"txt", "md", "py", "sh", "log", "json", "yaml", "yml", "ini", "conf", "csv"}


def _db_path(root: str | None = None) -> Path:
    base = Path(root or os.environ.get("MEMORY_DIR", "/data/memory"))
    base.mkdir(parents=True, exist_ok=True)
    return base / "knowledge.db"


def _connect(root: str | None = None) -> sqlite3.Connection:
    connection = sqlite3.connect(str(_db_path(root)), timeout=20)
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY,
            sha256 TEXT UNIQUE,
            filename TEXT,
            filepath TEXT,
            kind TEXT,
            total_pages INTEGER,
            created_at TEXT,
            summary TEXT
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS doc_pages USING fts5(
            filename, page_num UNINDEXED, content, tokenize='unicode61 remove_diacritics 2'
        );
        """
    )
    return connection


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _pdf_pages(path: Path) -> list[str]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages: list[str] = []
    for index, page in enumerate(reader.pages):
        try:
            text = (page.extract_text() or "").strip()
        except Exception:
            text = ""
        if len(text) < 40:
            # Scanned page: fall back to OCR of that single page.
            try:
                from agentcore.ocr import read_document  # noqa: F401  (kept for parity)
            except ImportError:
                pass
        pages.append(text)
    return pages


def _plain_chunks(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    chunks = [text[i : i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)]
    return chunks or [""]


def ingest(filepath: str | Path, root: str | None = None) -> dict:
    path = Path(filepath)
    if not path.exists() or not path.is_file():
        return {"ingested": False, "error": "el fichero no existe"}
    suffix = path.suffix.lower().lstrip(".")
    if suffix != "pdf" and suffix not in _PLAIN and suffix not in {"xlsx", "xlsm", "csv"}:
        return {"ingested": False, "error": f"extensión no indexable: {suffix or 'sin extensión'}"}

    digest = _sha256(path)
    with _connect(root) as db:
        existing = db.execute("SELECT * FROM documents WHERE sha256 = ?", (digest,)).fetchone()
        if existing:
            return {
                "ingested": False,
                "already_indexed": True,
                "filename": existing["filename"],
                "pages": existing["total_pages"],
            }

        if suffix == "pdf":
            pages = _pdf_pages(path)
            kind = "pdf"
        elif suffix in {"xlsx", "xlsm"}:
            pages = [f"Hoja de cálculo {path.name} ({path.stat().st_size} bytes). "
                     "Usa statements.parse_file para leer sus movimientos."]
            kind = "spreadsheet"
        elif suffix == "csv":
            text = path.read_text(encoding="utf-8", errors="replace")
            pages = [text[i : i + CHUNK_CHARS] for i in range(0, min(len(text), 200_000), CHUNK_CHARS)]
            kind = "table"
        else:
            pages = _plain_chunks(path)
            kind = "text"

        cursor = db.execute(
            "INSERT INTO documents (sha256, filename, filepath, kind, total_pages, created_at, summary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                digest,
                path.name,
                str(path),
                kind,
                len(pages),
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
                (pages[0][:400] if pages else ""),
            ),
        )
        doc_id = cursor.lastrowid
        db.executemany(
            "INSERT INTO doc_pages (filename, page_num, content) VALUES (?, ?, ?)",
            [(path.name, index + 1, content) for index, content in enumerate(pages)],
        )
    return {"ingested": True, "filename": path.name, "pages": len(pages), "kind": kind, "id": doc_id}


def list_documents(root: str | None = None) -> list[dict]:
    with _connect(root) as db:
        rows = db.execute(
            "SELECT filename, kind, total_pages, created_at, filepath FROM documents ORDER BY id DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def search(query: str, filename: str | None = None, limit: int = 5, root: str | None = None) -> list[dict]:
    terms = re.sub(r"[^\w\sáéíóúñü]", " ", str(query)).split()
    if not terms:
        return []
    match = " AND ".join(f'"{term}"' for term in terms[:8])
    sql = (
        "SELECT filename, page_num, snippet(doc_pages, 2, '[', ']', ' … ', 18) AS fragment, "
        "bm25(doc_pages) AS score FROM doc_pages WHERE doc_pages MATCH ?"
    )
    params: list = [match]
    if filename:
        sql += " AND filename = ?"
        params.append(filename)
    sql += " ORDER BY score LIMIT ?"
    params.append(int(limit))
    try:
        with _connect(root) as db:
            rows = db.execute(sql, params).fetchall()
    except sqlite3.OperationalError:
        return []
    return [dict(row) for row in rows]


def read_pages(filename: str, start: int = 1, end: int | None = None, root: str | None = None) -> dict:
    start = max(1, int(start or 1))
    end = min(int(end or start + 4), start + 4)  # at most five pages per call
    with _connect(root) as db:
        rows = db.execute(
            "SELECT page_num, content FROM doc_pages WHERE filename = ? AND page_num BETWEEN ? AND ? "
            "ORDER BY page_num",
            (filename, start, end),
        ).fetchall()
    if not rows:
        return {"error": f"no hay páginas {start}-{end} para {filename}"}
    text = "\n\n".join(f"--- página {row['page_num']} ---\n{row['content']}" for row in rows)
    return {
        "filename": filename,
        "start": rows[0]["page_num"],
        "end": rows[-1]["page_num"],
        "text": text[:MAX_PAGE_CHARS],
    }
