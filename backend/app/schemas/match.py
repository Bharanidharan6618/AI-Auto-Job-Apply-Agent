from pydantic import BaseModel, Field

from app.schemas.job import JobSummary


class MatchRequest(BaseModel):
    resume_id: int
    limit: int = Field(default=20, ge=1, le=50, description="How many top matches to return and save")
    max_candidates: int = Field(default=100, ge=1, le=200, description="How many recent jobs to consider")
    job_ids: list[int] | None = Field(default=None, max_length=100, description="Score only these jobs")


class ComponentOut(BaseModel):
    name: str
    score: float | None
    weight: float
    note: str


class MatchResult(BaseModel):
    job: JobSummary
    score: float
    label: str
    matched_skills: list[str]
    missing_skills: list[str]
    missing_preferred_skills: list[str]
    related_skills: dict[str, list[str]]
    breakdown: list[ComponentOut]
    explanation: str
    warnings: list[str]
    embedding_model: str | None = None
    formula_version: str | None = None


class MatchRunResponse(BaseModel):
    resume_id: int
    considered: int
    skipped_without_embedding: int
    embedding_backend: str
    results: list[MatchResult]


class MatchListResponse(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[MatchResult]


class JobAnalysisResponse(BaseModel):
    job_id: int
    required_skills: list[str]
    preferred_skills: list[str]
    min_experience_years: float | None
    warnings: list[str]