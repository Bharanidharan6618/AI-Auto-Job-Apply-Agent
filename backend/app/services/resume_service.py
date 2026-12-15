import hashlib
import logging

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models import JobMatch, Resume, User
from app.services import profile_service
from app.services.resume_parser import parse_resume
from app.tools.pdf_extractor import extract_pdf_text
from app.utils import file_storage

logger = logging.getLogger(__name__)

MAX_RESUMES_PER_USER = 5


def _duplicate() -> AppError:
    return AppError(409, "duplicate_resume", "You have already uploaded this exact file.")


def get_resume(db: Session, user: User, resume_id: int) -> Resume:
    # Always filtered by user_id: other users' resumes look like "not found"
    resume = db.scalar(
        select(Resume).where(Resume.id == resume_id, Resume.user_id == user.id)
    )
    if resume is None:
        raise AppError(404, "resume_not_found", "Resume not found.")
    return resume


def list_resumes(db: Session, user: User) -> list[Resume]:
    stmt = select(Resume).where(Resume.user_id == user.id).order_by(Resume.created_at.desc())
    return list(db.scalars(stmt))


def _analyse(data: bytes):
    extraction = extract_pdf_text(data)  # raises AppError for bad PDFs
    parsed = parse_resume(extraction.text)
    return extraction.text, parsed.model_dump(mode="json")


def _sha_exists(db: Session, user: User, digest: str, exclude_id: int | None = None) -> bool:
    stmt = select(Resume.id).where(Resume.user_id == user.id, Resume.sha256 == digest)
    if exclude_id is not None:
        stmt = stmt.where(Resume.id != exclude_id)
    return db.scalar(stmt) is not None


def create_resume(db: Session, user: User, data: bytes, filename: str) -> Resume:
    count = db.scalar(select(func.count()).select_from(Resume).where(Resume.user_id == user.id))
    if count >= MAX_RESUMES_PER_USER:
        raise AppError(409, "resume_limit", f"You can store at most {MAX_RESUMES_PER_USER} resumes.")
    digest = hashlib.sha256(data).hexdigest()
    if _sha_exists(db, user, digest):
        raise _duplicate()

    text, parsed = _analyse(data)
    relative = file_storage.save_pdf(user.id, data)
    try:
        resume = Resume(
            user_id=user.id, original_filename=filename, storage_path=relative,
            mime_type="application/pdf", size_bytes=len(data), sha256=digest,
            extracted_text=text, parsed_data=parsed, is_primary=(count == 0),
        )
        db.add(resume)
        db.commit()
    except IntegrityError:
        db.rollback()
        file_storage.delete_file(relative)
        raise _duplicate()
    except Exception:
        db.rollback()
        file_storage.delete_file(relative)
        raise
    return resume


def replace_resume(db: Session, user: User, resume_id: int, data: bytes, filename: str) -> Resume:
    resume = get_resume(db, user, resume_id)
    digest = hashlib.sha256(data).hexdigest()
    if _sha_exists(db, user, digest, exclude_id=resume.id):
        raise _duplicate()

    text, parsed = _analyse(data)
    old_path = resume.storage_path
    new_path = file_storage.save_pdf(user.id, data)
    try:
        resume.original_filename = filename
        resume.storage_path = new_path
        resume.size_bytes = len(data)
        resume.sha256 = digest
        resume.extracted_text = text
        resume.parsed_data = parsed
        # Old match scores belong to the old content, so they are removed
        db.execute(delete(JobMatch).where(JobMatch.resume_id == resume.id))
        db.commit()
    except Exception:
        db.rollback()
        file_storage.delete_file(new_path)
        raise
    file_storage.delete_file(old_path)
    return resume


def delete_resume(db: Session, user: User, resume_id: int) -> None:
    resume = get_resume(db, user, resume_id)
    path, was_primary = resume.storage_path, resume.is_primary
    db.delete(resume)
    db.commit()
    file_storage.delete_file(path)
    if was_primary:  # promote the newest remaining resume
        remaining = list_resumes(db, user)
        if remaining:
            remaining[0].is_primary = True
            db.commit()


def resume_file_path(db: Session, user: User, resume_id: int):
    resume = get_resume(db, user, resume_id)
    path = file_storage.resolve_path(resume.storage_path)
    if not path.is_file():
        raise AppError(404, "file_missing", "The stored file could not be found.")
    return resume, path


def apply_to_profile(db: Session, user: User, resume_id: int):
    """Copy only skills and phone into an existing profile. Nothing is overwritten."""
    resume = get_resume(db, user, resume_id)
    try:
        profile = profile_service.get_profile(db, user)
    except profile_service.ProfileNotFound:
        raise AppError(409, "profile_required", "Create your profile first (POST /profile).")

    parsed = resume.parsed_data or {}
    names = sorted({s.name for s in profile.skills} | set(parsed.get("skills", [])))
    profile.skills = profile_service._get_or_create_skills(db, names)
    if not profile.phone and parsed.get("phone"):
        profile.phone = parsed["phone"][:30]
    db.commit()
    return profile_service.get_profile(db, user)