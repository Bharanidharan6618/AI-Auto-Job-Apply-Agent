from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.exceptions import AppError
from app.database.session import get_db
from app.models import User
from app.schemas.job import (
    DiscoveryResponse, DiscoverRequest, JobDetail, JobListResponse, SourceInfo,
)
from app.services import job_discovery, job_service
from app.tools.job_sources.registry import describe_sources

router = APIRouter(prefix="/jobs", tags=["Jobs"])


@router.get("/sources", response_model=list[SourceInfo])
def list_sources(user: User = Depends(get_current_user)):
    return describe_sources()


@router.post("/discover", response_model=DiscoveryResponse)
async def discover(
    data: DiscoverRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return await job_discovery.discover_jobs(
        db,
        source_names=data.sources,
        roles=data.roles,
        location=data.location,
        limit=data.limit_per_source,
    )


@router.get("", response_model=JobListResponse)
def search_jobs(
    q: str | None = Query(None, max_length=100, description="Matches title or company"),
    location: str | None = Query(None, max_length=100),
    source: str | None = Query(None, max_length=50),
    company: str | None = Query(None, max_length=100),
    remote: bool | None = None,
    max_experience_years: float | None = Query(None, ge=0, le=40),
    posted_within_days: int | None = Query(None, ge=1, le=365),
    page: int = Query(1, ge=1, le=1000),
    page_size: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    filters = job_service.JobFilters(
        q=q, location=location, source=source, company=company, remote=remote,
        max_experience_years=max_experience_years, posted_within_days=posted_within_days,
    )
    total, items = job_service.search_jobs(db, filters, page, page_size)
    return JobListResponse(total=total, page=page, page_size=page_size, items=items)


@router.get("/{job_id}", response_model=JobDetail)
def read_job(
    job_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    job = job_service.get_job(db, job_id)
    if job is None:
        raise AppError(404, "job_not_found", "Job not found.")
    return job