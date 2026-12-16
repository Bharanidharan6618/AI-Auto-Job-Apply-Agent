from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Job
from app.schemas.job import JobPosting
from app.services.job_normalizer import make_dedup_hash


@dataclass
class SaveResult:
    new: int = 0
    updated: int = 0
    duplicates: int = 0


def save_postings(db: Session, postings: list[JobPosting]) -> SaveResult:
    """Store jobs, skipping duplicates. A duplicate is the same (source, id),
    or the same title + company + city seen again from anywhere."""
    result = SaveResult()
    if not postings:
        return result

    # 1. Remove duplicates inside this batch
    unique, seen_keys, seen_hashes = [], set(), set()
    for p in postings:
        key, digest = (p.source, p.external_id), make_dedup_hash(p.title, p.company, p.location)
        if key in seen_keys or digest in seen_hashes:
            result.duplicates += 1
            continue
        seen_keys.add(key)
        seen_hashes.add(digest)
        unique.append((p, digest))

    # 2. Look up what is already stored
    existing: dict[tuple[str, str], Job] = {}
    for source in {p.source for p, _ in unique}:
        ids = [p.external_id for p, _ in unique if p.source == source]
        for job in db.scalars(select(Job).where(Job.source == source, Job.external_id.in_(ids))):
            existing[(job.source, job.external_id)] = job
    stored_hashes = set(
        db.scalars(select(Job.dedup_hash).where(Job.dedup_hash.in_([d for _, d in unique])))
    )

    # 3. Update, skip or insert
    for p, digest in unique:
        job = existing.get((p.source, p.external_id))
        if job is not None:
            new_values = {
                "title": p.title, "company": p.company, "location": p.location,
                "description": p.description, "url": p.url, "posted_at": p.posted_at,
                "min_experience_years": p.min_experience_years, "dedup_hash": digest,
            }
            changed = False
            for name, value in new_values.items():
                current = getattr(job, name)
                if name == "min_experience_years" and current is not None:
                    current = float(current)
                if current != value:
                    setattr(job, name, value)
                    changed = True
            result.updated += changed
        elif digest in stored_hashes:
            result.duplicates += 1
        else:
            try:
                with db.begin_nested():  # a failed insert only undoes this one job
                    values = p.model_dump()
                    if values["min_experience_years"] is not None:
                        values["min_experience_years"] = Decimal(str(values["min_experience_years"]))
                    db.add(Job(dedup_hash=digest, **values))
                result.new += 1
            except IntegrityError:
                result.duplicates += 1
    db.commit()
    return result


@dataclass
class JobFilters:
    q: str | None = None
    location: str | None = None
    source: str | None = None
    company: str | None = None
    remote: bool | None = None
    max_experience_years: float | None = None
    posted_within_days: int | None = None


def search_jobs(db: Session, f: JobFilters, page: int, page_size: int):
    stmt = select(Job)
    if f.q:
        stmt = stmt.where(
            or_(Job.title.icontains(f.q, autoescape=True), Job.company.icontains(f.q, autoescape=True))
        )
    if f.location:
        stmt = stmt.where(Job.location.icontains(f.location, autoescape=True))
    if f.company:
        stmt = stmt.where(Job.company.icontains(f.company, autoescape=True))
    if f.source:
        stmt = stmt.where(Job.source == f.source)
    if f.remote:
        stmt = stmt.where(Job.location.icontains("remote"))
    if f.max_experience_years is not None:  # unknown experience is kept
        stmt = stmt.where(
            or_(Job.min_experience_years.is_(None), Job.min_experience_years <= f.max_experience_years)
        )
    if f.posted_within_days is not None:
        stmt = stmt.where(Job.posted_at >= datetime.utcnow() - timedelta(days=f.posted_within_days))

    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(
        stmt.order_by(Job.posted_at.desc(), Job.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return total, list(items)


def get_job(db: Session, job_id: int) -> Job | None:
    return db.get(Job, job_id)