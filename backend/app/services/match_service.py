import hashlib
import logging
from dataclasses import asdict
from decimal import Decimal

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.exceptions import AppError
from app.models import CandidateProfile, Job, JobEmbedding, JobMatch, JobSkill, User
from app.schemas.job import JobSummary
from app.schemas.match import (
    ComponentOut, MatchListResponse, MatchResult, MatchRunResponse,
)
from app.services import resume_service
from app.services.job_analyzer import analyze_job, canonical_skill, sync_job_skills
from app.services.match_scoring import FORMULA_VERSION, Candidate, MatchScore, score_match
from app.tools.embeddings import Embedder, bytes_to_vector, get_embedder, vector_to_bytes
from app.tools.vector_index import build_index

logger = logging.getLogger(__name__)

MAX_NEW_EMBEDDINGS = 100  # per run, so one request cannot run for minutes
SHORTLIST_FACTOR = 3      # score this many times `limit` jobs after retrieval


def _job_text(job: Job) -> str:
    return f"{job.title}\n{job.description}"


def _load_candidate(db: Session, user: User, resume) -> Candidate:
    parsed = resume.parsed_data or {}
    skills = {canonical_skill(s) for s in parsed.get("skills", [])}
    experience, roles = None, None
    profile = db.scalar(
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user.id)
        .options(selectinload(CandidateProfile.skills))
    )
    if profile:
        skills |= {canonical_skill(s.name) for s in profile.skills}
        if profile.experience_years is not None:
            experience = float(profile.experience_years)
        roles = list(profile.preferred_roles or []) or None
    return Candidate(skills=skills, experience_years=experience, preferred_roles=roles)


def _ensure_job_embeddings(db: Session, embedder: Embedder, jobs: list[Job]):
    """Embed jobs once and save the vectors in MySQL. Returns (vectors, skipped)."""
    texts = {j.id: _job_text(j) for j in jobs}
    hashes = {i: hashlib.sha256(t.encode()).hexdigest() for i, t in texts.items()}
    rows = {
        r.job_id: r
        for r in db.scalars(
            select(JobEmbedding).where(
                JobEmbedding.job_id.in_(list(texts)), JobEmbedding.model_name == embedder.name
            )
        )
    }
    stale = [i for i in texts if i not in rows or rows[i].text_hash != hashes[i]]
    todo, skipped = stale[:MAX_NEW_EMBEDDINGS], max(0, len(stale) - MAX_NEW_EMBEDDINGS)
    if todo:
        matrix = embedder.embed_documents([texts[i] for i in todo])
        for job_id, vector in zip(todo, matrix):
            row = rows.get(job_id)
            if row is None:
                row = JobEmbedding(job_id=job_id, model_name=embedder.name)
                db.add(row)
                rows[job_id] = row
            row.text_hash, row.vector = hashes[job_id], vector_to_bytes(vector)
        db.flush()

    vectors = {
        i: bytes_to_vector(rows[i].vector)
        for i in texts
        if i in rows and rows[i].text_hash == hashes[i]
    }
    return vectors, skipped


def _to_result(match: JobMatch) -> MatchResult:
    d = match.details or {}
    return MatchResult(
        job=JobSummary.model_validate(match.job),
        score=float(match.score),
        label=d.get("label", ""),
        matched_skills=match.matched_skills or [],
        missing_skills=match.missing_skills or [],
        missing_preferred_skills=d.get("missing_preferred", []),
        related_skills=d.get("related", {}),
        breakdown=[ComponentOut(**c) for c in d.get("breakdown", [])],
        explanation=match.explanation or "",
        warnings=d.get("warnings", []),
        embedding_model=d.get("embedding_model"),
        formula_version=d.get("formula_version"),
    )


def _save_match(db, existing: dict, resume_id: int, job: Job, m: MatchScore, cosine, embedder):
    match = existing.get(job.id)
    if match is None:
        match = JobMatch(resume_id=resume_id, job_id=job.id)
        db.add(match)
    match.score = Decimal(str(m.score))
    match.matched_skills = m.matched_required + m.matched_preferred
    match.missing_skills = m.missing_required
    match.explanation = m.explanation
    match.details = {
        "label": m.label,
        "breakdown": [asdict(c) for c in m.components],
        "missing_preferred": m.missing_preferred,
        "related": m.related,
        "warnings": m.warnings,
        "cosine": cosine,
        "embedding_model": embedder.name,
        "embedding_backend": embedder.backend,
        "formula_version": FORMULA_VERSION,
    }
    match.job = job
    return match


def run_matching(db: Session, user: User, resume_id: int, limit: int,
                 max_candidates: int, job_ids: list[int] | None) -> MatchRunResponse:
    resume = resume_service.get_resume(db, user, resume_id)
    if not resume.extracted_text:
        raise AppError(422, "resume_has_no_text", "This resume has no extracted text.")
    candidate = _load_candidate(db, user, resume)

    stmt = select(Job).options(selectinload(Job.skills).selectinload(JobSkill.skill))
    if job_ids:
        stmt = stmt.where(Job.id.in_(job_ids))
    else:
        stmt = stmt.order_by(Job.posted_at.desc(), Job.id.desc()).limit(max_candidates)
    jobs = list(db.scalars(stmt))
    if not jobs:
        raise AppError(409, "no_jobs", "No jobs found. Run POST /jobs/discover first.")
    by_id = {j.id: j for j in jobs}

    embedder = get_embedder()
    vectors, skipped = _ensure_job_embeddings(db, embedder, jobs)
    if not vectors:
        raise AppError(409, "no_embeddings", "No job could be embedded.")

    # Stage 1: retrieval - find the jobs closest in meaning to the resume
    ids = list(vectors)
    index = build_index(ids, np.vstack([vectors[i] for i in ids]))
    resume_vector = embedder.embed_document(resume.extracted_text)
    shortlist = index.search(resume_vector, min(len(ids), limit * SHORTLIST_FACTOR))

    # Stage 2: re-rank the shortlist with the full, explainable formula
    scored = []
    for job_id, cosine in shortlist:
        job = by_id[job_id]
        analysis = analyze_job(job)
        sync_job_skills(db, job, analysis)
        scored.append((score_match(candidate, job.title, analysis, cosine,
                                   embedder.score_range, embedder.backend), job, cosine))
    scored.sort(key=lambda item: item[0].score, reverse=True)
    top = scored[:limit]

    existing = {
        m.job_id: m
        for m in db.scalars(
            select(JobMatch).where(
                JobMatch.resume_id == resume.id, JobMatch.job_id.in_([j.id for _, j, _ in top])
            )
        )
    }
    saved = [_save_match(db, existing, resume.id, job, m, cosine, embedder) for m, job, cosine in top]
    db.commit()
    return MatchRunResponse(
        resume_id=resume.id, considered=len(vectors), skipped_without_embedding=skipped,
        embedding_backend=embedder.backend, results=[_to_result(m) for m in saved],
    )


def list_matches(db: Session, user: User, resume_id: int, min_score: float | None,
                 page: int, page_size: int) -> MatchListResponse:
    resume = resume_service.get_resume(db, user, resume_id)  # ownership check
    stmt = select(JobMatch).where(JobMatch.resume_id == resume.id)
    if min_score is not None:
        stmt = stmt.where(JobMatch.score >= min_score)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.options(selectinload(JobMatch.job))
        .order_by(JobMatch.score.desc(), JobMatch.id)
        .offset((page - 1) * page_size).limit(page_size)
    )
    return MatchListResponse(
        total=total, page=page, page_size=page_size, items=[_to_result(m) for m in rows]
    )