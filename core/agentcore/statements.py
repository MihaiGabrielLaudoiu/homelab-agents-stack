"""Parse real bank exports into a uniform movement list.

Supports:
  * Revolut CSV exports (Spanish headers, BOM, comma-delimited)
  * Spanish bank statement text (Baninter/CaixaBank layout: date, operation,
    amount, balance) as produced by the PDF text layer or OCR.

Everything is deterministic: no LLM here. The agent reviews and categorises.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

DATE_RE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})\b")
ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})")
AMOUNT_RE = re.compile(r"(?<![\d.,])(-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+\.\d{2}|-?\d+)(?![\d.,])")

# Revolut movements that merely move money between the user's own pockets.
INTERNAL_HINTS = (
    "a cuenta de inversión",
    "a cuenta de inversion",
    "savings vault",
    "revolut digital assets",
    "transfer to revolute",
    "transferencia propia",
    "traspaso",
    "transferencia a mi",
)
_EXTRA_OWNER_HINTS = tuple(
    h.strip().lower() for h in os.environ.get("OWNER_BANK_HINTS", "").split(",") if h.strip()
)
SAVINGS_HINTS = ("savings vault", "hucha", "cuenta de ahorro", "traspaso a saldo")
INVEST_HINTS = ("inversión", "inversion", "digital assets", "stocks", "cripto", "crypto", "fondo")

# Revolut "Tipo" → movement kind.
REVOLUT_KINDS = {
    "pago con tarjeta": "expense",
    "pago de revolut": "transfer",
    "transferir": "transfer",
    "recargas": "income",
    "cambio": "transfer",
    "comisiones de apertura por adelantado": "fee",
    "reembolso": "refund",
    "reembolso de tarjeta": "refund",
    "disputa cargo de tarjeta": "refund",
}


@dataclass
class Movement:
    date: str | None
    description: str
    amount: float
    currency: str = "EUR"
    kind: str = "expense"
    account: str | None = None
    counter_account: str | None = None
    category: str | None = None
    balance: float | None = None
    source: str = ""
    fingerprint: str = ""
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _fingerprint(
    date: str | None, amount: float, description: str, account: str | None, ordinal: int = 0
) -> str:
    seed = (
        f"{(date or '')[:10]}|{amount:.2f}|{description.lower().strip()[:60]}|{account or ''}|{ordinal}"
    )
    # Same day/amount/description twice is a genuine duplicate; different days
    # are different movements, which the date already separates.
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _parse_amount(text: str) -> float | None:
    match = AMOUNT_RE.search(_normalise_unicode(text))
    if not match:
        return None
    raw = match.group(1)
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        return float(raw)
    except ValueError:
        return None



TYPOGRAPHIC_MINUS = ("\u2212", "\u2013", "\u2014", "\u2010", "\u2011")


def _normalise_unicode(text) -> str:
    """Bank exports use a typographic minus (U+2212), which float() rejects."""
    if text is None:
        return ""
    value = str(text)
    for dash in TYPOGRAPHIC_MINUS:
        value = value.replace(dash, "-")
    return value.replace("\ufeff", "").replace("\u00a0", " ").strip()


def _numeric_cell(value) -> float | None:
    """Accept '−0,45', '-0.45', '1.043,06' and plain numbers from a spreadsheet."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = _normalise_unicode(value)
    if not text:
        return None
    cleaned = re.sub(r"[^\d.,-]", "", text)
    if not cleaned or cleaned in {"-", ".", ","}:
        return None
    if "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_date(text: str) -> str | None:
    text = _normalise_unicode(text)
    iso = ISO_DATE_RE.search(text or "")
    if iso:
        return f"{iso.group(1)}-{iso.group(2)}-{iso.group(3)}"
    match = DATE_RE.search(text or "")
    if not match:
        return None
    day, month, year = match.groups()
    year = year if len(year) == 4 else f"20{year}"
    return f"{year}-{int(month):02d}-{int(day):02d}"


def _classify(description: str, amount: float) -> tuple[str, str | None]:
    lowered = description.lower()
    if any(hint in lowered for hint in INVEST_HINTS) and any(hint in lowered for hint in INTERNAL_HINTS + INVEST_HINTS):
        return "investment", "Inversión"
    if any(hint in lowered for hint in SAVINGS_HINTS):
        return "transfer", "Ahorro"
    if any(hint in lowered for hint in INTERNAL_HINTS):
        if any(word in lowered for word in ("transferencia propia", "to self", "pago de mi", "mi nombre", *_EXTRA_OWNER_HINTS)):
            return "internal", None
        if "conversión" in lowered or "conversion" in lowered or "cambio" in lowered:
            return "internal", None
        return "transfer", None
    if amount > 0:
        return "income", None
    return "expense", None


def parse_revolut_csv(text: str, account: str = "Revolut") -> list[Movement]:
    text = text.lstrip("﻿")
    reader = csv.DictReader(io.StringIO(text))
    movements: list[Movement] = []
    seen: dict[str, int] = {}
    for row in reader:
        description = (row.get("Descripción") or row.get("Description") or "").strip()
        amount = _parse_amount(row.get("Importe") or row.get("Amount") or "")
        if amount is None or not description:
            continue
        state = (row.get("State") or "").upper()
        if state in {"DEVUELTO", "REVERTIDO", "CANCELADO"}:
            kind = "reversed"
        else:
            kind = REVOLUT_KINDS.get((row.get("Tipo") or "").strip().lower(), "")
            if not kind:
                kind, _ = _classify(description, amount)
            guessed, category = _classify(description, amount)
            if kind in {"transfer", "income"} and guessed in {"transfer", "investment"}:
                kind = guessed
            elif kind == "transfer" and category:
                kind = guessed
        date = _parse_date(row.get("Fecha de inicio") or "")
        base = f"{date}|{amount:.2f}|{description.lower()[:60]}"
        ordinal = seen.get(base, 0)
        seen[base] = ordinal + 1
        balance = _parse_amount(row.get("Saldo") or "")
        movements.append(
            Movement(
                date=date,
                description=description[:160],
                amount=round(abs(amount), 2),
                currency=(row.get("Divisa") or "EUR").strip() or "EUR",
                kind=kind,
                account=account,
                category=_classify(description, amount)[1],
                balance=balance,
                source="revolut-csv",
                fingerprint=_fingerprint(date, amount, description, account, ordinal),
                raw={k: v for k, v in row.items() if k},
            )
        )
    return movements


def _line_is_movement(line: str) -> bool:
    return bool(DATE_RE.search(line) or ISO_DATE_RE.search(line)) and _parse_amount(line) is not None


def parse_statement_text(text: str, account: str | None = None) -> list[Movement]:
    """Parse the Spanish layout: "dd/mm/yyyy  operation text   -1.234,56   1.234,56"."""
    movements: list[Movement] = []
    pending: list[str] = []
    for raw_line in text.splitlines():
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if not _line_is_movement(line):
            if len(line) > 3 and not DATE_RE.search(line):
                pending.append(line)
            continue
        date = _parse_date(line)
        amounts = AMOUNT_RE.findall(line)
        if not amounts:
            continue
        value = _parse_amount(amounts[0])
        balance = _parse_amount(amounts[1]) if len(amounts) > 1 else None
        if value is None:
            continue
        description = DATE_RE.sub("", line)
        for amount_text in amounts:
            description = description.replace(amount_text, " ")
        description = re.sub(r"\s{2,}", " ", description).strip()
        if pending:
            description = f"{' '.join(pending[-2:])} {description}".strip()
            pending = []
        kind, category = _classify(description, value)
        movements.append(
            Movement(
                date=date,
                description=description[:160] or "Movimiento",
                amount=round(abs(value), 2),
                kind=kind,
                account=account,
                category=category,
                balance=balance,
                source="statement-text",
                fingerprint=_fingerprint(date, value, description, account),
                raw={"line": line[:300]},
            )
        )
    return movements



_HEADER_HINTS = ("fecha", "concepto", "importe", "saldo", "divisa", "descrip", "operaci", "amount", "date")


def _looks_like_header(cells: list[str]) -> bool:
    joined = " ".join(c.lower() for c in cells)
    hits = sum(1 for hint in _HEADER_HINTS if hint in joined)
    return hits >= 2


def _find_column(header: list[str], *names: str) -> int | None:
    """Best match only: an exact/starts-with hit beats a loose substring.

    Without the ranking, "Fecha operación" matched the amount search because
    it contains "operaci" (from "operación").
    """
    lowered = [_normalise_unicode(cell).lower() for cell in header]
    for name in names:
        for index, cell in enumerate(lowered):
            if cell == name:
                return index
        for index, cell in enumerate(lowered):
            if cell.startswith(name):
                return index
    for name in names:
        for index, cell in enumerate(lowered):
            if name in cell:
                return index
    return None


def parse_delimited_grid(rows: list[list], account: str | None = None) -> list[Movement]:
    """Parse any tabular bank export whose header names the columns.

    Works for the Santander/XLSX layout (header after a cover block) and for
    quoted CSV exports of the same data.
    """
    raw_rows = [[_normalise_unicode(c) for c in row] for row in rows]
    header_index = None
    for index, row in enumerate(raw_rows[:30]):
        if _looks_like_header(row):
            header_index = index
            break
    if header_index is None:
        return []

    header = raw_rows[header_index]
    date_col = _find_column(header, "fecha operacion", "fecha operación", "fecha", "date")
    concept_col = _find_column(header, "concepto", "descripcion", "descripción", "operacion", "operation")
    amount_col = _find_column(header, "importe", "amount", "cargo", "abono", "valor")
    balance_col = _find_column(header, "saldo", "balance")
    currency_col = _find_column(header, "divisa", "currency")
    if amount_col is None:
        return []

    movements: list[Movement] = []
    seen: dict[str, int] = {}
    for row in raw_rows[header_index + 1:]:
        if not row or len(row) <= amount_col:
            continue
        amount = _numeric_cell(row[amount_col])
        if amount is None:
            continue
        description = row[concept_col].strip() if concept_col is not None and concept_col < len(row) else "Movimiento"
        if not description:
            description = "Movimiento"
        date = _parse_date(row[date_col]) if date_col is not None and date_col < len(row) else None
        balance = _numeric_cell(row[balance_col]) if balance_col is not None and balance_col < len(row) else None
        currency = (row[currency_col] or "EUR") if currency_col is not None and currency_col < len(row) else "EUR"
        base = f"{date}|{amount:.2f}|{description.lower()[:60]}"
        ordinal = seen.get(base, 0)
        seen[base] = ordinal + 1
        kind, category = _classify(description, amount)
        movements.append(
            Movement(
                date=date,
                description=description[:160],
                amount=round(abs(amount), 2),
                currency=_normalise_unicode(currency)[:3] or "EUR",
                kind=kind,
                account=account,
                category=category,
                balance=balance,
                source="grid",
                fingerprint=_fingerprint(date, amount, description, account, ordinal),
                raw={"row": [_normalise_unicode(c)[:120] for c in row]},
            )
        )
    return movements


def parse_xlsx(path: str | Path, account: str | None = None) -> dict:
    """Read an .xlsx/.xlsm export with openpyxl and parse the first sheet."""
    try:
        from openpyxl import load_workbook
    except ImportError:
        return {"error": "openpyxl no está instalado", "count": 0, "movements": []}
    workbook = load_workbook(str(path), read_only=True, data_only=True)
    try:
        sheet = workbook[workbook.sheetnames[0]]
        rows = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()
    movements = parse_delimited_grid(rows, account)
    kinds: dict[str, int] = {}
    for movement in movements:
        kinds[movement.kind] = kinds.get(movement.kind, 0) + 1
    balances = [m.balance for m in movements if m.balance is not None]
    return {
        "file": str(path),
        "account": account,
        "count": len(movements),
        "kinds": kinds,
        "current_balance": balances[0] if balances else None,
        "initial_balance": balances[-1] if balances else None,
        "total_expense": round(sum(m.amount for m in movements if m.kind == "expense"), 2),
        "total_income": round(sum(m.amount for m in movements if m.kind == "income"), 2),
        "movements": [m.to_dict() for m in movements],
    }



def _parse_header_csv(text: str, account: str | None) -> list[Movement]:
    """CSV whose columns are named; handles quoted Santander exports and plain ones."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    header_line = lines[0]
    delimiter = ";" if header_line.count(";") > header_line.count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    movements = parse_delimited_grid(rows, account)
    if movements:
        return movements
    return parse_generic_csv(text, account)



_MONTHS = {
    "ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6,
    "jul": 7, "ago": 8, "sep": 9, "oct": 10, "nov": 11, "dic": 12,
    "jan": 1, "apr": 4, "aug": 8, "dec": 12,
}
SPANISH_DATE_RE = re.compile(r"\b(\d{1,2})\s+([a-z]{3})[a-z]*\.?\s+(\d{4})\b", re.I)
EURO_AMOUNT_RE = re.compile(r"(-?\d{1,3}(?:\.\d{3})*,\d{2}|-?\d+,\d{2})\s*€")


def _parse_spanish_date(text: str) -> str | None:
    match = SPANISH_DATE_RE.search(text or "")
    if not match:
        return None
    day, month, year = match.groups()
    number = _MONTHS.get(month.lower()[:3])
    if not number:
        return None
    return f"{year}-{number:02d}-{int(day):02d}"


def parse_bank_text_layout(text: str, account: str | None = None) -> list[Movement]:
    """Parse the PDF-to-text layout: "19 oct 2026  Concepto...  −0,45€  4,09€".

    Detail lines ("F. valor: ...") extend the previous movement's description.
    """
    movements: list[Movement] = []
    seen: dict[str, int] = {}
    for raw_line in _normalise_unicode(text).splitlines():
        line = re.sub(r"\s{2,}", "  ", raw_line).strip()
        if not line:
            continue
        lowered_line = line.lower()
        if "saldo disponible" in lowered_line or lowered_line.startswith(("titular", "cuenta")):
            continue
        if re.match(r"^f\.?\s*valor", lowered_line):
            detail = re.sub(r"^f\.?\s*valor:?", "", lowered_line).strip()
            detail = SPANISH_DATE_RE.sub("", detail).strip(" ,.")
            if detail and movements and len(movements[-1].description) < 180:
                movements[-1].description = f"{movements[-1].description} | {detail}"[:180]
            continue
        date = _parse_spanish_date(line)
        amounts = EURO_AMOUNT_RE.findall(line)
        if date is None or not amounts:
            continue
        value = _numeric_cell(amounts[0])
        if value is None:
            continue
        balance = _numeric_cell(amounts[1]) if len(amounts) > 1 else None
        description = line
        for amount_text in amounts:
            description = description.replace(amount_text, " ").replace(amount_text + "€", " ")
        description = SPANISH_DATE_RE.sub("", description)
        description = description.replace("€", " ")
        description = re.sub(r"\s{2,}", " ", description).strip(" ,.")
        description = description or "Movimiento"
        base = f"{date}|{value:.2f}|{description.lower()[:60]}"
        ordinal = seen.get(base, 0)
        seen[base] = ordinal + 1
        kind, category = _classify(description, value)
        movements.append(
            Movement(
                date=date,
                description=description[:160],
                amount=round(abs(value), 2),
                kind=kind,
                account=account,
                category=category,
                balance=balance,
                source="bank-text",
                fingerprint=_fingerprint(date, value, description, account, ordinal),
                raw={"line": line[:200]},
            )
        )
    return movements


def parse_file(path: str | Path, account: str | None = None) -> dict:
    path = Path(path)
    suffix = path.suffix.lower().lstrip(".")
    if suffix in {"xlsx", "xlsm", "xls"}:
        return parse_xlsx(path, account)
    if suffix == "csv":
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        first = text.splitlines()[0] if text.splitlines() else ""
        if "Descripción" in first or "Tipo,Producto" in first:
            movements = parse_revolut_csv(text, account or "Revolut")
        else:
            movements = parse_bank_text_layout(text, account) or _parse_header_csv(text, account)
    else:
        from agentcore.ocr import read_document

        text = read_document(str(path), suffix or "txt")
        movements = parse_statement_text(text, account)

    kinds: dict[str, int] = {}
    for movement in movements:
        kinds[movement.kind] = kinds.get(movement.kind, 0) + 1
    return {
        "file": str(path),
        "account": account,
        "count": len(movements),
        "kinds": kinds,
        "total_expense": round(sum(m.amount for m in movements if m.kind == "expense"), 2),
        "total_income": round(sum(m.amount for m in movements if m.kind == "income"), 2),
        "movements": [m.to_dict() for m in movements],
    }


def parse_generic_csv(text: str, account: str | None) -> list[Movement]:
    """Fallback for other bank CSVs: locate date/amount/description columns by header."""
    text = text.lstrip("﻿")
    lines = text.splitlines()
    if not lines:
        return []
    delimiter = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    fields = [f or "" for f in (reader.fieldnames or [])]
    date_key = next((f for f in fields if re.search(r"fecha|date", f, re.I)), None)
    amount_key = next((f for f in fields if re.search(r"importe|amount|valor", f, re.I)), None)
    desc_key = next((f for f in fields if re.search(r"concepto|descrip|operaci", f, re.I)), None)
    if not amount_key:
        return []
    movements: list[Movement] = []
    for row in reader:
        amount = _parse_amount(row.get(amount_key) or "")
        if amount is None:
            continue
        description = (row.get(desc_key) or "Movimiento").strip() if desc_key else "Movimiento"
        date = _parse_date(row.get(date_key) or "") if date_key else None
        kind, category = _classify(description, amount)
        movements.append(
            Movement(
                date=date,
                description=description[:160],
                amount=round(abs(amount), 2),
                kind=kind,
                account=account,
                category=category,
                source="generic-csv",
                fingerprint=_fingerprint(date, amount, description, account),
                raw={k: v for k, v in row.items() if k and v},
            )
        )
    return movements
