from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.database.session import get_db
from app.models import User
from app.schemas.profile import ProfileCreate, ProfileResponse, ProfileUpdate
from app.services import profile_service

router = APIRouter(prefix="/profile", tags=["Candidate Profile"])

NOT_FOUND = HTTPException(status_code=404, detail="Profile not found")


@router.post("", response_model=ProfileResponse, status_code=201)
def create_profile(
    data: ProfileCreate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return profile_service.create_profile(db, user, data)
    except profile_service.ProfileAlreadyExists:
        raise HTTPException(status_code=409, detail="Profile already exists")


@router.get("", response_model=ProfileResponse)
def read_profile(
    user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    try:
        return profile_service.get_profile(db, user)
    except profile_service.ProfileNotFound:
        raise NOT_FOUND


@router.patch("", response_model=ProfileResponse)
def update_profile(
    data: ProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return profile_service.update_profile(db, user, data)
    except profile_service.ProfileNotFound:
        raise NOT_FOUND