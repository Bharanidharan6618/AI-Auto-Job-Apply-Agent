from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database.health import check_database
from app.database.session import get_db

router = APIRouter(tags=["Health"])


@router.get("/health")
async def health_check() -> dict[str, str]:
    return {"status": "healthy"}


# Plain "def": FastAPI runs blocking database calls in a thread
@router.get("/health/db")
def database_health(db: Session = Depends(get_db)) -> dict[str, str]:
    if not check_database(db):
        raise HTTPException(status_code=503, detail="Database unavailable")
    return {"database": "connected"}