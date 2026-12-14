import logging

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


def check_database(db: Session) -> bool:
    try:
        db.execute(text("SELECT 1"))
        return True
    except SQLAlchemyError as exc:
        original = getattr(exc, "orig", None)
        code = original.args[0] if original and original.args else "unknown"
        logger.error("Database check failed (code %s)", code)
        return False