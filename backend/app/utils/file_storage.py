import logging
import uuid
from pathlib import Path

from app.core.config import settings

logger = logging.getLogger(__name__)


def _root() -> Path:
    return settings.upload_dir.resolve()


def save_pdf(user_id: int, data: bytes) -> str:
    """Save under a random name and return the path relative to the storage root."""
    relative = f"{user_id}/{uuid.uuid4().hex}.pdf"
    path = _root() / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "xb") as handle:  # "x": never overwrite an existing file
        handle.write(data)
    return relative


def resolve_path(relative: str) -> Path:
    path = (_root() / relative).resolve()
    if not path.is_relative_to(_root()):  # defence against path tricks
        raise ValueError("Path outside storage")
    return path


def delete_file(relative: str) -> None:
    try:
        resolve_path(relative).unlink(missing_ok=True)
    except (OSError, ValueError):
        logger.error("Could not delete a stored resume file")