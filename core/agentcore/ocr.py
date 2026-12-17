from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

MAX_PAGES = 12
MAX_CHARS = 20000


def _run(args: list[str], timeout: int = 120) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def ocr_image(path: str, language: str = "spa") -> str:
    return _run(["tesseract", path, "stdout", "-l", language, "--psm", "6"])


def _pdf_text_layer(path: str) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(path)
        pages = [page.extract_text() or "" for page in reader.pages[:MAX_PAGES]]
        return "\n".join(pages).strip()
    except Exception:
        return ""


def _pdf_with_pdftotext(path: str) -> str:
    if shutil.which("pdftotext") is None:
        return ""
    return _run(["pdftotext", "-layout", "-l", str(MAX_PAGES), path, "-"])


def read_document(path: str, suffix: str, language: str = "spa") -> str:
    """Extract text from a PDF, image, or plain-text file sent by the user."""
    suffix = suffix.lower().lstrip(".")
    if suffix == "pdf":
        text = _pdf_text_layer(path) or _pdf_with_pdftotext(path)
        if text:
            return text[:MAX_CHARS]
        # Scanned PDF without a text layer: rasterise and OCR the first pages.
        stem = Path(path).with_suffix("")
        _run(["pdftoppm", "-r", "200", "-png", "-l", str(MAX_PAGES), path, str(stem)])
        pages = sorted(Path(stem).parent.glob(Path(stem).name + "*.png"))
        if not pages:
            return ""
        chunks = [ocr_image(str(page), language) for page in pages[:MAX_PAGES]]
        for page in pages:
            page.unlink(missing_ok=True)
        return "\n".join(chunks)[:MAX_CHARS]
    if suffix in {"png", "jpg", "jpeg", "webp", "tif", "tiff", "bmp"}:
        return ocr_image(path, language)[:MAX_CHARS]
    if suffix in {"csv", "txt", "md", "json"}:
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")[:MAX_CHARS]
        except OSError:
            return ""
    return ""
