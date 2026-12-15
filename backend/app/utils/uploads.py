import re
from pathlib import Path

from fastapi import UploadFile

from app.core.config import settings
from app.core.exceptions import AppError

CHUNK = 64 * 1024


def _safe_filename(name: str | None) -> str:
    name = Path((name or "resume.pdf").replace("\\", "/")).name
    name = re.sub(r"[^\w.\- ]", "_", name).strip(" .")
    return (name or "resume.pdf")[:255]


def read_pdf_upload(file: UploadFile) -> tuple[bytes, str]:
    """Validate an uploaded file and return (bytes, safe_filename)."""
    filename = _safe_filename(file.filename)
    if not filename.lower().endswith(".pdf"):
        raise AppError(415, "invalid_extension", "Only .pdf files are accepted.")
    if file.content_type != "application/pdf":
        raise AppError(415, "invalid_mime_type", "The file must be sent as application/pdf.")

    max_bytes = settings.max_resume_size_mb * 1024 * 1024
    chunks, total = [], 0
    while chunk := file.file.read(CHUNK):
        total += len(chunk)
        if total > max_bytes:  # stop reading as soon as the limit is passed
            raise AppError(
                413, "file_too_large",
                f"The file is larger than {settings.max_resume_size_mb} MB.",
            )
        chunks.append(chunk)

    data = b"".join(chunks)
    if not data:
        raise AppError(422, "empty_file", "The uploaded file is empty.")
    if not data.startswith(b"%PDF-"):  # check the real content, not just the name
        raise AppError(415, "not_a_pdf", "The file content is not a PDF.")
    return data, filename