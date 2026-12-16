import json
import logging
import re
import threading
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.exceptions import AppError
from app.models import GeneratedDocument, Job, Resume, User
from app.models.application import DocumentType
from app.services import document_prompts as prompts
from app.services import document_renderer as renderer
from app.services import profile_service
from app.services.document_validator import Allowed, build_allowed, find_violations
from app.services.job_analyzer import analyze_job, canonical_skill
from app.services.resume_parser import EMAIL_RE, PHONE_RE
from app.tools.llm_client import LLMClient, get_llm_client

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 2  # one try plus one corrected retry
JOB_TEXT_LIMIT = 6000
_LLM_LOCK = threading.Lock()  # one AI call at a time protects the free-tier limits

# Personal, legal or eligibility questions are never sent to the AI
SENSITIVE_RE = re.compile(
    r"salary|\bctc\b|compensation|pay expectation|expected pay|notice period|\bvisa\b|"
    r"work authori[sz]ation|authori[sz]ed to work|sponsorship|citizen|nationality|"
    r"disabilit|gender|\brace\b|ethnic|veteran|criminal|convicted|date of birth|"
    r"birth ?date|\bage\b|religio|marital|relocat|start date|available to start|"
    r"how soon can you|references|social security|passport|aadhaar",
    re.I,
)


# ---------- strict models for what the AI must return ----------
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ResumeExperience(_Strict):
    index: int
    bullets: list[str] = Field(max_length=4)


class _ResumeOut(_Strict):
    summary: str = Field(min_length=10, max_length=600)
    skills: list[str] = Field(min_length=1, max_length=40)
    experience: list[_ResumeExperience] = []


class _CoverOut(_Strict):
    paragraphs: list[str] = Field(min_length=3, max_length=4)


class _AnswerOut(_Strict):
    index: int
    answer: str = Field(max_length=1500)
    needs_user_input: bool


class _AnswersOut(_Strict):
    answers: list[_AnswerOut]


# ---------- gathering the verified facts ----------
@dataclass
class Context:
    user: User
    resume: Resume
    job: Job
    profile: object
    facts: dict
    job_data: dict
    guidance: dict
    allowed: Allowed
    skills: list[str]


def redact(text: str, name: str) -> str:
    """Remove contact details and the candidate's name before text leaves the server."""
    text = EMAIL_RE.sub("", text or "")
    text = PHONE_RE.sub(
        lambda m: "" if 10 <= sum(c.isdigit() for c in m.group(0)) <= 13 else m.group(0), text
    )
    for token in {t for t in re.split(r"\s+", name) if len(t) > 2}:
        text = re.sub(rf"\b{re.escape(token)}\b", "the candidate", text, flags=re.I)
    return " ".join(text.split())


def llm_status() -> dict:
    gemini = settings.gemini_backend == "gemini"
    key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else ""
    configured = (not gemini) or (bool(key) and key != "replace-later")
    return {
        "backend": settings.gemini_backend,
        "model": settings.gemini_model if gemini else "mock",
        "tier": settings.gemini_tier,
        "configured": configured,
        "requires_data_use_acknowledgement": gemini and settings.gemini_tier == "free",
        "structured_output": settings.gemini_structured_output,
    }


def _pick_resume(db: Session, user: User, resume_id: int | None) -> Resume:
    if resume_id is not None:
        from app.services import resume_service
        return resume_service.get_resume(db, user, resume_id)
    stmt = (
        select(Resume).where(Resume.user_id == user.id)
        .order_by(Resume.is_primary.desc(), Resume.created_at.desc()).limit(1)
    )
    resume = db.scalar(stmt)
    if resume is None:
        raise AppError(409, "resume_required", "Upload a resume first (POST /resumes).")
    return resume


def _missing(profile, kind: str) -> list[str]:
    missing = []
    if not profile.skills:
        missing.append("skills (add them with PATCH /profile)")
    if kind == "resume" and not (profile.experience or profile.education):
        missing.append("at least one experience or education entry")
    return missing


def _prepare(db: Session, user: User, data, kind: str) -> Context:
    resume = _pick_resume(db, user, data.resume_id)
    job = db.get(Job, data.job_id)
    if job is None:
        raise AppError(404, "job_not_found", "Job not found.")
    try:
        profile = profile_service.get_profile(db, user)
    except profile_service.ProfileNotFound:
        raise AppError(409, "profile_required", "Create your profile first (POST /profile).")
    missing = _missing(profile, kind)
    if missing:
        raise AppError(422, "missing_candidate_information",
                       "Your profile is missing: " + "; ".join(missing) + ".")
    status = llm_status()
    if status["requires_data_use_acknowledgement"] and not data.acknowledge_data_use:
        raise AppError(
            422, "data_use_ack_required",
            "On the Gemini free tier, Google may use submitted content to improve its products and "
            "human reviewers may read it. Your name and contact details are never sent, but your "
            "skills and experience text are. Set acknowledge_data_use=true to continue, use a "
            "paid-tier key (GEMINI_TIER=paid), or use GEMINI_BACKEND=mock.",
        )

    skills = sorted(s.name for s in profile.skills)
    experience = list(profile.experience or [])
    education = list(profile.education or [])
    clean = lambda t: redact(t or "", user.full_name)  # noqa: E731
    facts = {
        "headline": clean(profile.headline),
        "summary": clean(profile.summary),
        "years_of_experience": float(profile.experience_years) if profile.experience_years is not None else None,
        "experience_level": profile.experience_level,
        "skills": skills,
        "experience": [
            {"index": i, "title": clean(e.get("title")), "description": clean(e.get("description"))}
            for i, e in enumerate(experience)
        ],
        "education": [
            {"degree": clean(e.get("degree")), "field_of_study": clean(e.get("field_of_study"))}
            for e in education
        ],
    }
    fact_texts = [profile.headline, profile.summary, " ".join(skills)]
    fact_texts += [f"{e.get('title', '')} {e.get('description') or ''}" for e in experience]
    fact_texts += [f"{e.get('degree', '')} {e.get('field_of_study') or ''} {e.get('institution', '')}" for e in education]

    analysis = analyze_job(job)
    have = {canonical_skill(s) for s in skills}
    wanted = set(analysis.required) | set(analysis.preferred)
    guidance = {
        "emphasize": sorted(wanted & have),
        "never_claim": sorted(set(analysis.required) - have),
    }
    job_data = {
        "title": job.title, "company": job.company, "location": job.location,
        "required_skills": analysis.required, "preferred_skills": analysis.preferred,
        "min_experience_years": analysis.min_experience_years,
        "description": job.description[:JOB_TEXT_LIMIT].replace("<", " ").replace(">", " "),
    }
    allowed = build_allowed(
        skills, fact_texts,
        float(profile.experience_years) if profile.experience_years is not None else None,
        extra_texts=[job.title, job.company, job.location or ""],
        ignore_phrases=[job.title, job.company],
    )
    return Context(user, resume, job, profile, facts, job_data, guidance, allowed, skills)


# ---------- calling the AI, validating, retrying once ----------
def _generate(client: LLMClient, prompt: str, schema: dict, model_cls, check):
    """check(parsed) returns a list of problems. Retries once with feedback."""
    feedback, last_problem = "", None
    for _ in range(MAX_ATTEMPTS):
        with _LLM_LOCK:
            raw = client.generate_json(prompts.SYSTEM_PROMPT, prompt + feedback, schema)
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
        try:
            parsed = model_cls.model_validate(json.loads(cleaned))
        except (ValueError, ValidationError):
            last_problem = ("format", ["the reply was not valid JSON for the requested schema"])
            feedback = "\n\nYour previous reply was not valid JSON for the schema. Reply with valid JSON only."
            continue
        problems = check(parsed)
        if not problems:
            return parsed
        last_problem = ("content", problems)
        feedback = ("\n\nYour previous reply was rejected because it " + "; it ".join(problems[:5])
                    + ". Remove those problems. Use only the verified facts. Reply with JSON only.")
    kind, problems = last_problem
    if kind == "format":
        raise AppError(502, "llm_invalid_response",
                       "The AI returned an invalid response twice. Please try again.")
    raise AppError(422, "unsupported_claims",
                   "The AI wrote content that is not supported by your profile, so it was discarded: "
                   + "; ".join(problems[:5]) + ".")


def _store(db: Session, ctx: Context, doc_type: str, content: str, data: dict, model_name: str):
    for _ in range(2):
        latest = db.scalar(
            select(func.max(GeneratedDocument.version)).where(
                GeneratedDocument.resume_id == ctx.resume.id,
                GeneratedDocument.job_id == ctx.job.id,
                GeneratedDocument.doc_type == doc_type,
            )
        )
        doc = GeneratedDocument(
            resume_id=ctx.resume.id, job_id=ctx.job.id, doc_type=doc_type,
            version=(latest or 0) + 1, content=content, data=data, model_name=model_name,
        )
        db.add(doc)
        try:
            db.commit()
            return doc
        except IntegrityError:
            db.rollback()
    raise AppError(409, "version_conflict", "Please try again.")


# ---------- the three document types ----------
def generate_resume(db: Session, user: User, data, client: LLMClient | None = None):
    ctx = _prepare(db, user, data, "resume")
    client = client or get_llm_client()
    have = {canonical_skill(s) for s in ctx.skills}
    experience = list(ctx.profile.experience or [])
    with_description = {i for i, e in enumerate(experience) if (e.get("description") or "").strip()}

    def check(out: _ResumeOut) -> list[str]:
        problems = list(find_violations(out.summary, ctx.allowed))
        extra = [s for s in out.skills if canonical_skill(s) not in have]
        if extra:
            problems.append("lists skills that are not in your profile: " + ", ".join(extra))
        for item in out.experience:
            if item.index not in range(len(experience)):
                problems.append(f"refers to experience entry {item.index}, which does not exist")
                continue
            for bullet in item.bullets:
                problems += find_violations(bullet, ctx.allowed)
        return list(dict.fromkeys(problems))

    prompt = prompts.build_prompt("resume", ctx.facts, ctx.job_data, ctx.guidance)
    out = _generate(client, prompt, prompts.RESUME_SCHEMA, _ResumeOut, check)

    warnings, bullets = [], {}
    for item in out.experience:
        if item.index in with_description:
            bullets[item.index] = item.bullets
        elif item.bullets:
            warnings.append(f"Ignored bullets for experience entry {item.index} (it has no description).")
    skill_names = {canonical_skill(s): s for s in ctx.skills}
    chosen = list(dict.fromkeys(skill_names[canonical_skill(s)] for s in out.skills))
    document = {
        "name": user.full_name, "email": user.email, "phone": ctx.profile.phone,
        "location": ctx.profile.location, "headline": ctx.profile.headline,
        "summary": out.summary, "skills": chosen,
        "experience": [
            {"title": e.get("title"), "company": e.get("company"), "start_date": e.get("start_date"),
             "end_date": e.get("end_date"), "bullets": bullets.get(i, [])}
            for i, e in enumerate(experience)
        ],
        "education": list(ctx.profile.education or []),
        "warnings": warnings,
    }
    return _store(db, ctx, DocumentType.resume.value, renderer.render_resume(document), document, client.name)


def generate_cover_letter(db: Session, user: User, data, client: LLMClient | None = None):
    ctx = _prepare(db, user, data, "cover_letter")
    client = client or get_llm_client()

    def check(out: _CoverOut) -> list[str]:
        problems = []
        if sum(len(p.split()) for p in out.paragraphs) > 400:
            problems.append("is longer than 400 words")
        for paragraph in out.paragraphs:
            problems += find_violations(paragraph, ctx.allowed)
            if re.match(r"^\s*(dear\b|to whom)", paragraph, re.I):
                problems.append("contains a greeting (the greeting is added automatically)")
            if re.search(r"\b(sincerely|best regards|kind regards)\b", paragraph, re.I):
                problems.append("contains a sign-off (the sign-off is added automatically)")
        return list(dict.fromkeys(problems))

    prompt = prompts.build_prompt("cover_letter", ctx.facts, ctx.job_data, ctx.guidance)
    out = _generate(client, prompt, prompts.COVER_LETTER_SCHEMA, _CoverOut, check)
    document = {
        "name": user.full_name, "email": user.email, "phone": ctx.profile.phone,
        "company": ctx.job.company, "job_title": ctx.job.title,
        "salutation": "Dear Hiring Manager,", "paragraphs": out.paragraphs, "closing": "Sincerely,",
    }
    return _store(db, ctx, DocumentType.cover_letter.value,
                  renderer.render_cover_letter(document), document, client.name)


def generate_answers(db: Session, user: User, data, client: LLMClient | None = None):
    ctx = _prepare(db, user, data, "answers")
    questions = [redact(q, user.full_name) for q in data.questions]
    items: dict[int, dict] = {}
    to_ask = []
    for i, question in enumerate(data.questions):
        if SENSITIVE_RE.search(question):
            items[i] = {"index": i, "question": question, "answer": "", "needs_user_input": True,
                        "reason": "personal, legal or eligibility question: please answer it yourself"}
        else:
            to_ask.append({"index": i, "text": questions[i]})

    used_model = "none"
    if to_ask:
        client = client or get_llm_client()
        used_model = client.name
        wanted = {q["index"] for q in to_ask}

        def check(out: _AnswersOut) -> list[str]:
            problems = []
            seen = {a.index for a in out.answers}
            if seen != wanted:
                problems.append("did not answer exactly the questions that were asked")
            for a in out.answers:
                if a.index in wanted and a.answer:
                    problems += find_violations(a.answer, ctx.allowed)
            return list(dict.fromkeys(problems))

        prompt = prompts.build_prompt("answers", ctx.facts, ctx.job_data, ctx.guidance, to_ask)
        out = _generate(client, prompt, prompts.ANSWERS_SCHEMA, _AnswersOut, check)
        for a in out.answers:
            empty = a.needs_user_input or not a.answer.strip()
            items[a.index] = {
                "index": a.index, "question": data.questions[a.index],
                "answer": "" if empty else a.answer.strip(), "needs_user_input": empty,
                "reason": "the verified facts are not enough to answer" if empty else None,
            }
    ordered = [items[i] for i in sorted(items)]
    document = {"answers": ordered}
    return _store(db, ctx, DocumentType.application_answers.value,
                  renderer.render_answers(ordered), document, used_model)


# ---------- reading and deleting stored documents ----------
def _owned(user: User):
    return (select(GeneratedDocument)
            .join(Resume, Resume.id == GeneratedDocument.resume_id)
            .where(Resume.user_id == user.id))


def list_documents(db: Session, user: User, job_id, resume_id, doc_type, page: int, page_size: int):
    stmt = _owned(user)
    if job_id is not None:
        stmt = stmt.where(GeneratedDocument.job_id == job_id)
    if resume_id is not None:
        stmt = stmt.where(GeneratedDocument.resume_id == resume_id)
    if doc_type:
        stmt = stmt.where(GeneratedDocument.doc_type == doc_type)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(GeneratedDocument.created_at.desc(), GeneratedDocument.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    )
    return total, list(rows)


def get_document(db: Session, user: User, doc_id: int) -> GeneratedDocument:
    doc = db.scalar(_owned(user).where(GeneratedDocument.id == doc_id))
    if doc is None:
        raise AppError(404, "document_not_found", "Document not found.")
    return doc


def delete_document(db: Session, user: User, doc_id: int) -> None:
    db.delete(get_document(db, user, doc_id))
    db.commit()