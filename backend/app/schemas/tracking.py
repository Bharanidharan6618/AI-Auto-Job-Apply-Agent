from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.job import JobSummary

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class SavedJobIn(BaseModel):
    note: str | None = Field(default=None, max_length=500)


class SavedJobOut(BaseModel):
    job: JobSummary
    note: str | None
    saved_at: datetime
    application_id: int | None = None
    application_status: str | None = None


class SavedJobList(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[SavedJobOut]


class ApplicationCreate(BaseModel):
    job_id: int
    status: Literal["draft", "submitted"] = "draft"
    applied_at: datetime | None = Field(default=None, description="When you applied (only for submitted)")
    note: str | None = Field(default=None, max_length=1000)


class MarkSubmitted(BaseModel):
    applied_at: datetime | None = Field(default=None, description="When you applied; defaults to now")
    note: str | None = Field(default=None, max_length=1000)


class StatusChange(BaseModel):
    status: Literal["interview", "offer", "rejected", "withdrawn"]
    occurred_at: datetime | None = Field(default=None, description="When it happened; defaults to now")
    note: str | None = Field(default=None, max_length=1000)


class NoteIn(BaseModel):
    note: Note


class LogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event: str
    message: str | None
    actor: str
    created_at: datetime


class DocumentRef(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    doc_type: str
    version: int
    model_name: str | None
    created_at: datetime


class AnswerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    position: int
    question: str
    answer: str | None


class WorkflowInfo(BaseModel):
    run_id: str
    status: str
    outcome: str | None
    current_step: str | None
    updated_at: datetime


class ApplicationSummary(BaseModel):
    id: int
    status: str
    job: JobSummary
    created_at: datetime
    updated_at: datetime
    approved_at: datetime | None
    submitted_at: datetime | None
    responded_at: datetime | None
    has_tailored_resume: bool
    has_cover_letter: bool


class ApplicationDetail(ApplicationSummary):
    allowed_next_statuses: list[str]
    documents: list[DocumentRef]
    answers: list[AnswerOut]
    logs: list[LogOut]
    workflow: WorkflowInfo | None = None


class ApplicationList(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[ApplicationSummary]


class PendingApproval(BaseModel):
    application_id: int
    workflow_run_id: str
    job: JobSummary
    prepared_at: datetime
    expires_at: datetime
    expired: bool
    mode: str