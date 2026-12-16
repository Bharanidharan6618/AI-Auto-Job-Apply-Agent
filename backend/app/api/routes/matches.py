from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.exceptions import AppError
from app.database.session import get_db
from app.models import User
from app.schemas.match import (
    JobAnalysisResponse, MatchListResponse, MatchRequest, MatchRunResponse,
)
from app.services import job_service, match_service
from app.services.job_analyzer import analyze_job

router = APIRouter(prefix="/matches", tags=["Job Matching"])


@router.post("/run", response_model=MatchRunResponse)
def run_matching(
    data: MatchRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    # A plain "def": FastAPI runs the heavy model work in a worker thread
    return match_service.run_matching(
        db, user, data.resume_id, data.limit, data.max_candidates, data.job_ids
    )


@router.get("", response_model=MatchListResponse)
def list_matches(
    resume_id: int,
    min_score: float | None = Query(None, ge=0, le=100),
    page: int = Query(1, ge=1, le=1000),
    page_size: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return match_service.list_matches(db, user, resume_id, min_score, page, page_size)


@router.get("/jobs/{job_id}/analysis", response_model=JobAnalysisResponse)
def job_analysis(
    job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    job = job_service.get_job(db, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "Job not found.")
    analysis = analyze_job(job)
    return JobAnalysisResponse(
        job_id=job.id, required_skills=analysis.required, preferred_skills=analysis.preferred,
        min_experience_years=analysis.min_experience_years, warnings=analysis.warnings,
    )