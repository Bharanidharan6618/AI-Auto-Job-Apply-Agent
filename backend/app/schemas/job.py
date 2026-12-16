from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator

from app.core.constants import SOURCE_ATTRIBUTION, TARGET_ROLES


class JobPosting(BaseModel):
    """A job in our common format, whatever source it came from."""

    source: str
    external_id: str
    title: str
    company: str
    location: str | None = None
    description: str
    url: str
    posted_at: datetime | None = None
    min_experience_years: float | None = None


class JobSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    title: str
    company: str
    location: str | None
    url: str
    min_experience_years: float | None
    posted_at: datetime | None

    @computed_field
    @property
    def attribution(self) -> str | None:
        return SOURCE_ATTRIBUTION.get(self.source)


class JobDetail(JobSummary):
    description: str


class JobListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[JobSummary]


class DiscoverRequest(BaseModel):
    roles: list[str] | None = Field(default=None, max_length=10)
    location: str | None = Field(default=None, max_length=100)
    sources: list[str] | None = Field(default=None, max_length=10)
    limit_per_source: int = Field(default=20, ge=1, le=50)

    @field_validator("roles")
    @classmethod
    def check_roles(cls, roles):
        if roles is None:
            return roles
        allowed = {r.lower(): r for r in TARGET_ROLES}
        unknown = [r for r in roles if r.strip().lower() not in allowed]
        if unknown:
            raise ValueError(f"unsupported roles; choose from {list(TARGET_ROLES)}")
        return list(dict.fromkeys(allowed[r.strip().lower()] for r in roles))


class SourceReport(BaseModel):
    source: str
    status: Literal["ok", "skipped_recent", "not_configured", "rate_limited", "timeout", "failed"]
    fetched: int = 0
    message: str | None = None


class DiscoveryResponse(BaseModel):
    sources: list[SourceReport]
    new: int
    updated: int
    duplicates: int
    irrelevant: int


class SourceInfo(BaseModel):
    name: str
    configured: bool
    requires_key: bool
    attribution: str | None