"""Turn an uploaded file into plain text for the workflows."""
from __future__ import annotations

import io
import logging
import shutil

from .engine import EngineError

log = logging.getLogger("handoff.ingest")

MAX_BYTES = 5 * 1024 * 1024
MIN_TEXT_CHARS = 20       # fewer characters than this means the PDF has no usable text layer
OCR_MAX_PAGES = 6
OCR_SCALE = 3.0           # 3x of 72 dpi = 216 dpi, a good size for tesseract
TEXT_EXTENSIONS = (".txt", ".eml", ".md", ".csv", ".json", ".log")


def extract_text(filename: str, data: bytes, max_bytes: int = MAX_BYTES) -> str:
    if len(data) > max_bytes:
        raise EngineError(f"File too large (limit {max_bytes / 1_048_576:g} MB)", 413)
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        from pypdf import PdfReader

        try:
            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception as exc:
            raise EngineError(f"Could not read PDF: {exc}", 422) from exc
        if len(text.strip()) < MIN_TEXT_CHARS:
            text = ocr_pdf(data)
        return text
    if name.endswith(TEXT_EXTENSIONS):
        return data.decode("utf-8", errors="replace")
    raise EngineError(f"Unsupported file type: {filename}", 415)


def ocr_available() -> bool:
    return shutil.which("tesseract") is not None


def ocr_pdf(data: bytes) -> str:
    """Read a scanned PDF: render each page to an image and run Tesseract over it."""
    if not ocr_available():
        raise EngineError(
            "This PDF is a scan and the OCR engine (Tesseract) is not installed on the server. "
            "Install tesseract-ocr, or paste the text instead.", 422)
    try:
        import pypdfium2 as pdfium
        import pytesseract
    except ImportError as exc:  # pragma: no cover - dependency problem, not user error
        raise EngineError(f"OCR libraries are missing ({exc.name}). Run pip install -r requirements.txt", 500) from exc
    try:
        pdf = pdfium.PdfDocument(data)
        pages = []
        for index in range(min(len(pdf), OCR_MAX_PAGES)):
            image = pdf[index].render(scale=OCR_SCALE).to_pil().convert("L")
            pages.append(pytesseract.image_to_string(image, config="--psm 6"))
    except EngineError:
        raise
    except Exception as exc:
        raise EngineError(f"Could not run OCR on this PDF: {exc}", 422) from exc
    text = "\n".join(pages).strip()
    if len(text) < MIN_TEXT_CHARS:
        raise EngineError("OCR could not find readable text in this PDF. Try a clearer scan or paste the text.", 422)
    log.info("OCR read %d characters from %d page(s)", len(text), len(pages))
    return text
