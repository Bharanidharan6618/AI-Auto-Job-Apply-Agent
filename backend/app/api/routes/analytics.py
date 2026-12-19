from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.schemas.analytics import AnalyticsSummary, Breakdown, Timeline
from app.services import analytics_service as service

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/summary", response_model=AnalyticsSummary)
def summary(days: int | None = Query(None, ge=1, le=3650, description="Only applications created in the last N days"),
            user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.summary(db, user, days)


@router.get("/timeline", response_model=Timeline)
def timeline(weeks: int = Query(12, ge=1, le=52), user: User = Depends(get_current_user),
             db: Session = Depends(get_db)):
    return service.timeline(db, user, weeks)


@router.get("/breakdown", response_model=Breakdown)
def breakdown(dimension: Literal["status", "source", "company", "month"] = "status",
              user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return service.breakdown(db, user, dimension)