from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, StringConstraints
from typing import Annotated

from app.core.constants import TARGET_ROLES

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class StartRequest(BaseModel):
    resume_id: int | None = Field(default=None, description="Defaults to your primary resume")
    job_id: int | None = Field(default=None, description="Apply to this job instead of searching")
    discover: bool = Field(default=True, description="Fetch new jobs first")
    sources: list[str] | None = Field(default=None, max_length=10)
    roles: list[str] | None = Field(default=None, max_length=10)
    location: str | None = Field(default=None, max_length=100)
    limit: int = Field(default=10, ge=1, le=50, description="How many top matches to score and keep")
    min_score: float = Field(default=50, ge=0, le=100, description="Lowest match score worth applying to")
    documents: list[Literal["resume", "cover_letter"]] = Field(default=["resume", "cover_letter"], max_length=2)
    questions: list[Question] = Field(default=[], max_length=10)
    acknowledge_data_use: bool = False


class ApproveRequest(BaseModel):
    decision: Literal["approve", "decline"]
    plan_hash: str = Field(min_length=64, max_length=64, description="Copy it from the preview")


class StepOut(BaseModel):
    agent: str
    ok: bool
    at: str
    detail: str = ""


class RunSummary(BaseModel):
    id: str
    status: str
    outcome: str | None
    current_step: str | None
    resume_id: int | None
    job_id: int | None
    created_at: datetime
    updated_at: datetime


class RunDetail(RunSummary):
    steps: list[StepOut]
    matches: list[dict]
    selection: dict | None
    documents: dict[str, int]
    application_id: int | None
    plan_hash: str | None
    submission: dict | None
    error: dict | None
    manual_apply: dict | None = None


class RunList(BaseModel):
    total: int
    items: list[RunSummary]


class PreviewResponse(BaseModel):
    run_id: str
    status: str
    plan_hash: str
    expires_at: str
    job: dict
    apply_url: str
    automation: dict
    fields: list[dict]
    documents: dict[str, dict]
    notes: list[str]
    mode: str
    fill_plan: list[dict] | None = None
    has_screenshot: bool = False