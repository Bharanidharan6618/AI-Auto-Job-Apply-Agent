"""Shared pieces for all agents: dependencies and the safe node wrapper."""
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models import User
from app.tools.llm_client import LLMClient
from app.workflows.state import RETRYABLE

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class Deps:
    """Everything an agent may use. Tests replace the AI, browser and clock."""

    db: Session
    user: User
    llm: LLMClient | None = None
    driver: object | None = None
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = utcnow

    def stamp(self) -> str:
        return self.now().isoformat(timespec="seconds")


class AgentFailure(AppError):
    """An agent failed but already produced some results worth keeping."""

    def __init__(self, status_code: int, code: str, message: str, updates: dict | None = None):
        super().__init__(status_code, code, message)
        self.updates = updates or {}


def agent_node(name: str, deps: Deps, work: Callable[[Deps, dict], dict | None]):
    """Wraps an agent so it never crashes the graph: success and failure both
    become a `last_result` that the manager can route on."""

    def node(state: dict) -> dict:
        updates: dict = {}
        try:
            updates = dict(work(deps, state) or {})
            detail = updates.pop("_detail", "")
            result, ok = {"agent": name, "ok": True}, True
        except AppError as exc:
            deps.db.rollback()
            updates = dict(getattr(exc, "updates", {}))
            detail, ok = exc.message, False
            result = {
                "agent": name, "ok": False, "code": exc.code, "message": exc.message,
                # a submission is never repeated automatically (it could apply twice)
                "retryable": exc.code in RETRYABLE and name != "browser_submit",
            }
        except Exception as exc:  # a bug: record it safely, never leak details
            deps.db.rollback()
            logger.error("Agent %s crashed (%s)", name, type(exc).__name__)
            detail, ok = "Unexpected error in this step.", False
            result = {"agent": name, "ok": False, "code": "internal_error",
                      "message": detail, "retryable": False}
        out = {**updates, "last_result": result,
               "steps": [{"agent": name, "ok": ok, "at": deps.stamp(), "detail": detail[:300]}]}
        if ok:
            out["completed"] = [name]
        return out

    return node