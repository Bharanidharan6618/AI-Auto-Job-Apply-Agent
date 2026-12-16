from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Literal

import httpx

from app.schemas.job import JobPosting

Status = Literal["rate_limited", "timeout", "failed", "not_configured"]


class SourceError(Exception):
    """A job source could not be used. The message is safe to show to users."""

    def __init__(self, source: str, message: str, status: Status = "failed"):
        super().__init__(message)
        self.source = source
        self.message = message
        self.status: Status = status


@dataclass
class FetchResult:
    postings: list[JobPosting] = field(default_factory=list)
    error: SourceError | None = None  # set when the source stopped early


class JobSource(ABC):
    """Every job source (connector) implements this one interface."""

    name: str
    requires_key: bool = False

    @property
    def configured(self) -> bool:
        return True

    @abstractmethod
    async def fetch(
        self, client: httpx.AsyncClient, roles: list[str], location: str | None, limit: int
    ) -> FetchResult:
        """Return normalized postings. Must never raise for expected failures."""