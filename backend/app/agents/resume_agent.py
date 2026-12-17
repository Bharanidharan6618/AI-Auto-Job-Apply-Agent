"""Resume Agent: checks that the candidate's resume and verified profile are usable.
Deterministic: no AI is needed to read data we already parsed."""
from sqlalchemy import select

from app.core.exceptions import AppError
from app.models import Resume
from app.services import profile_service, resume_service


def resume_agent(deps, state):
    wanted = state.get("resume_id")
    if wanted is not None:
        resume = resume_service.get_resume(deps.db, deps.user, wanted)
    else:
        resume = deps.db.scalar(
            select(Resume).where(Resume.user_id == deps.user.id)
            .order_by(Resume.is_primary.desc(), Resume.created_at.desc()).limit(1)
        )
        if resume is None:
            raise AppError(409, "resume_required", "Upload a resume first (POST /resumes).")
    if not resume.extracted_text:
        raise AppError(422, "resume_has_no_text", "This resume has no extracted text.")
    try:
        profile = profile_service.get_profile(deps.db, deps.user)
    except profile_service.ProfileNotFound:
        raise AppError(409, "profile_required", "Create your profile first (POST /profile).")
    if not profile.skills:
        raise AppError(422, "missing_candidate_information",
                       "Your profile is missing skills (add them with PATCH /profile).")
    summary = {
        "resume_id": resume.id,
        "profile_skills": len(profile.skills),
        "resume_skills": len((resume.parsed_data or {}).get("skills", [])),
        "experience_years": float(profile.experience_years) if profile.experience_years is not None else None,
        "preferred_roles": list(profile.preferred_roles or []),
    }
    return {"resume_id": resume.id, "resume_summary": summary,
            "_detail": f"resume {resume.id}, {summary['profile_skills']} verified skills"}