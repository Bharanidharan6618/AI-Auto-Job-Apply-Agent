"""Reads a job ad and works out required skills, preferred skills and experience."""
import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.models import Job, JobSkill
from app.services import profile_service
from app.services.job_normalizer import extract_min_experience
from app.services.resume_parser import SKILL_VOCAB, extract_skills

SHORT_DESCRIPTION = 400

REQUIRED_HEADINGS = {
    "requirements", "required", "required skills", "qualifications", "must have",
    "must-have", "what you need", "what you'll need", "who you are", "you have",
    "minimum qualifications", "basic qualifications", "key requirements",
    "what we're looking for", "what we are looking for", "skills required",
    "required qualifications", "technical skills", "skills",
}
PREFERRED_HEADINGS = {
    "preferred", "preferred skills", "preferred qualifications", "nice to have",
    "nice-to-have", "good to have", "bonus", "bonus points", "desired", "desirable",
    "plus", "optional",
}
OTHER_HEADINGS = {
    "responsibilities", "key responsibilities", "about us", "about the role",
    "about the company", "benefits", "what we offer", "perks", "who we are",
    "job description", "overview", "role overview", "the role", "duties",
}
PREFERRED_CUE = re.compile(
    r"\b(preferred|nice to have|nice-to-have|good to have|a plus|is a plus|bonus|"
    r"desirable|desired|an advantage|an asset)\b",
    re.IGNORECASE,
)

ALIAS_TO_CANONICAL = {
    alias: canonical
    for canonical, aliases in SKILL_VOCAB.items()
    for alias in [canonical, *aliases]
}


def canonical_skill(name: str) -> str:
    """'Sklearn' -> 'scikit-learn'; unknown skills are just lower-cased."""
    key = " ".join(name.lower().split())
    return ALIAS_TO_CANONICAL.get(key, key)


@dataclass
class JobAnalysis:
    required: list[str]
    preferred: list[str]
    min_experience_years: float | None
    warnings: list[str] = field(default_factory=list)


def _heading_kind(line: str) -> str | None:
    if len(line) > 60:
        return None
    text = re.sub(r"[^a-z'/ -]", "", line.lower()).strip()
    colon = line.rstrip().endswith(":")
    if text in REQUIRED_HEADINGS or (colon and any(text.startswith(h) for h in REQUIRED_HEADINGS)):
        return "required"
    if text in PREFERRED_HEADINGS or (colon and any(text.startswith(h) for h in PREFERRED_HEADINGS)):
        return "preferred"
    if text in OTHER_HEADINGS or colon:
        return "other"
    return None


def _sentences(description: str):
    for raw in description.splitlines():
        line = raw.strip()
        if line:
            yield line, _heading_kind(line)


def analyze_text(title: str, description: str, stated_min_experience: float | None = None) -> JobAnalysis:
    required, preferred = set(extract_skills(title)), set()
    state = "other"
    for line, kind in _sentences(description):
        if kind:
            state = kind
            continue
        for sentence in re.split(r"(?<=[.;!?])\s+", line.lstrip("-•*▪· ")):
            skills = extract_skills(sentence)
            if not skills:
                continue
            is_preferred = state == "preferred" or bool(PREFERRED_CUE.search(sentence))
            (preferred if is_preferred else required).update(skills)
    preferred -= required

    minimum = stated_min_experience
    if minimum is None:
        minimum = extract_min_experience(f"{title}\n{description}")

    warnings = []
    if len(description) < SHORT_DESCRIPTION:
        warnings.append(
            "The job description is short (possibly a snippet), so skills and "
            "experience details may be incomplete."
        )
    if not required and not preferred:
        warnings.append("No known skills were detected in this job text.")
    return JobAnalysis(sorted(required), sorted(preferred), minimum, warnings)


def analyze_job(job: Job) -> JobAnalysis:
    stated = float(job.min_experience_years) if job.min_experience_years is not None else None
    return analyze_text(job.title, job.description, stated)


def sync_job_skills(db: Session, job: Job, analysis: JobAnalysis) -> None:
    """Save the analysis into job_skills (only if it changed)."""
    wanted = {name: True for name in analysis.required}
    wanted.update({name: False for name in analysis.preferred})
    current = {link.skill.name: link.is_required for link in job.skills}
    if wanted == current:
        return
    job.skills.clear()
    db.flush()
    for skill in profile_service._get_or_create_skills(db, sorted(wanted)):
        job.skills.append(JobSkill(skill_id=skill.id, is_required=wanted[skill.name]))