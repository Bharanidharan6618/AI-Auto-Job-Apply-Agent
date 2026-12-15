import logging
from dataclasses import dataclass

import pymupdf

from app.core.exceptions import AppError

logger = logging.getLogger(__name__)

MAX_PAGES = 10
MAX_TEXT_CHARS = 100_000
MIN_TEXT_CHARS = 50  # below this we treat the PDF as having no usable text


@dataclass
class ExtractionResult:
    text: str
    page_count: int


def _error(code: str, message: str) -> AppError:
    return AppError(422, code, message)


def extract_pdf_text(data: bytes) -> ExtractionResult:
    """Extract the text layer of a PDF. No OCR and no AI is used here."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        logger.warning("PDF could not be opened (%s)", type(exc).__name__)
        raise _error("malformed_pdf", "The file is not a readable PDF.")

    try:
        if doc.needs_pass:
            raise _error("encrypted_pdf", "Password-protected PDFs are not supported.")
        if doc.page_count == 0:
            raise _error("empty_pdf", "The PDF has no pages.")
        if doc.page_count > MAX_PAGES:
            raise _error("too_many_pages", f"A resume can have at most {MAX_PAGES} pages.")

        parts, has_images = [], False
        for page in doc:
            parts.append(page.get_text("text", sort=True))
            has_images = has_images or bool(page.get_images())
        text = "\n".join(parts).strip()[:MAX_TEXT_CHARS]
        page_count = doc.page_count
    except AppError:
        raise
    except Exception as exc:
        logger.warning("PDF extraction failed (%s)", type(exc).__name__)
        raise _error("malformed_pdf", "The PDF could not be read; it may be damaged.")
    finally:
        doc.close()

    if len(text) < MIN_TEXT_CHARS:
        if has_images:
            raise _error(
                "scanned_pdf",
                "This looks like a scanned (image-only) PDF. Please upload a "
                "PDF exported from Word or Google Docs, which contains real text.",
            )
        raise _error("empty_pdf", "No readable text was found in this PDF.")
    return ExtractionResult(text=text, page_count=page_count)