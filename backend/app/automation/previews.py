"""Where preview screenshots are kept. They show the user's personal details,
so they are private files, served only through a login-protected endpoint,
and deleted when the workflow ends."""
import re
from pathlib import Path

from app.core.config import settings

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def preview_path(run_id: str) -> Path:
    if not UUID_RE.match(run_id):
        raise ValueError("Invalid run id")
    return Path(settings.previews_dir) / f"{run_id}.png"


def delete_preview(run_id: str) -> None:
    try:
        preview_path(run_id).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass