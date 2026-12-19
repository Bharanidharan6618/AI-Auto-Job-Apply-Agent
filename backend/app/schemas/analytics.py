from datetime import date

from pydantic import BaseModel


class Funnel(BaseModel):
    saved_jobs: int
    total_applications: int
    pending_approval: int
    applied: int
    responded: int
    interviews: int
    offers: int
    rejections: int
    withdrawn: int


class Rates(BaseModel):
    """Shares of applied applications. None when nothing has been applied yet."""

    response_rate: float | None
    interview_rate: float | None
    offer_rate: float | None
    rejection_rate: float | None


class ResponseTime(BaseModel):
    responses_measured: int
    average_days: float | None
    median_days: float | None


class MatchScores(BaseModel):
    scored_applications: int
    average: float | None
    by_outcome: dict[str, float]


class AnalyticsSummary(BaseModel):
    period_days: int | None
    by_status: dict[str, int]
    funnel: Funnel
    rates: Rates
    response_time: ResponseTime
    match_scores: MatchScores
    workflows: dict[str, int]
    documents_generated: dict[str, int]


class TimelinePoint(BaseModel):
    week_start: date
    applied: int
    responses: int


class Timeline(BaseModel):
    weeks: int
    points: list[TimelinePoint]


class BreakdownRow(BaseModel):
    label: str
    applications: int
    applied: int
    responded: int


class Breakdown(BaseModel):
    dimension: str
    rows: list[BreakdownRow]