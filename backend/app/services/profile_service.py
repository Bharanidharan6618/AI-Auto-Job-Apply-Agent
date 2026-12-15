from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import CandidateProfile, Skill, User
from app.schemas.profile import ProfileCreate, ProfileUpdate


class ProfileAlreadyExists(Exception):
    pass


class ProfileNotFound(Exception):
    pass


def get_profile(db: Session, user: User) -> CandidateProfile:
    # Always filtered by the logged-in user's id
    profile = db.scalar(
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user.id)
        .options(selectinload(CandidateProfile.skills))
    )
    if profile is None:
        raise ProfileNotFound
    return profile


def _get_or_create_skills(db: Session, names: list[str]) -> list[Skill]:
    if not names:
        return []
    existing = {s.name: s for s in db.scalars(select(Skill).where(Skill.name.in_(names)))}
    for name in names:
        if name not in existing:
            existing[name] = Skill(name=name)
            db.add(existing[name])
    db.flush()
    return [existing[name] for name in names]


def _prepare(values: dict) -> dict:
    if values.get("experience_years") is not None:
        values["experience_years"] = Decimal(str(values["experience_years"]))
    for key in ("education", "experience"):
        if key in values:
            values[key] = [item.model_dump(mode="json") for item in values[key]]
    return values


def create_profile(db: Session, user: User, data: ProfileCreate) -> CandidateProfile:
    values = _prepare({k: getattr(data, k) for k in data.model_fields})
    skill_names = values.pop("skills")
    profile = CandidateProfile(user_id=user.id, **values)
    profile.skills = _get_or_create_skills(db, skill_names)
    db.add(profile)
    try:
        db.commit()
    except IntegrityError:  # user_id is unique: one profile per user
        db.rollback()
        raise ProfileAlreadyExists
    return get_profile(db, user)


def update_profile(db: Session, user: User, data: ProfileUpdate) -> CandidateProfile:
    profile = get_profile(db, user)
    # Only the fields the client sent; null values are ignored
    values = _prepare(data.model_dump(exclude_unset=True, exclude_none=True))
    if "skills" in values:
        profile.skills = _get_or_create_skills(db, values.pop("skills"))
    for key, value in values.items():
        setattr(profile, key, value)
    db.commit()
    return get_profile(db, user)