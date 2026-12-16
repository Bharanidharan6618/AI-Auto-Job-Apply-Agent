"""The scoring formula. Pure functions: no database and no AI model in here,
so every number can be reproduced and tested by hand."""
from dataclasses import dataclass, field

from app.services.job_analyzer import JobAnalysis
from app.services.job_relevance import matching_roles

FORMULA_VERSION = "v1"
WEIGHTS = {"skills": 0.45, "semantic": 0.30, "experience": 0.15, "role": 0.10}
RELATED_CREDIT = 0.5
PREFERRED_SHARE = 0.25  # share of the skills score that comes from preferred skills

# If a job asks for X, these candidate skills count as partial evidence (hand-written)
RELATED = {
    "machine learning": {"scikit-learn", "tensorflow", "pytorch", "keras", "xgboost"},
    "deep learning": {"tensorflow", "pytorch", "keras"},
    "nlp": {"spacy", "nltk", "transformers", "hugging face"},
    "llm": {"langchain", "langgraph", "openai", "gemini", "hugging face", "rag", "prompt engineering"},
    "generative ai": {"llm", "langchain", "openai", "gemini", "prompt engineering"},
    "computer vision": {"opencv"},
    "rest api": {"fastapi", "flask", "django"},
    "sql": {"mysql", "postgresql", "sqlite"},
    "mysql": {"sql", "postgresql"},
    "postgresql": {"sql", "mysql"},
    "ci/cd": {"github actions"},
    "data analysis": {"pandas", "numpy"},
    "vector database": {"faiss"},
}

CAVEAT = (
    "This score estimates how similar your documents are to the job text. "
    "It does not guarantee eligibility or predict a hiring decision."
)


@dataclass
class Candidate:
    skills: set[str]
    experience_years: float | None = None
    preferred_roles: list[str] | None = None


@dataclass
class Component:
    name: str
    score: float | None  # 0..1, or None when it cannot be judged
    weight: float
    note: str


@dataclass
class MatchScore:
    score: float
    label: str
    components: list[Component]
    matched_required: list[str]
    matched_preferred: list[str]
    related: dict[str, list[str]]
    missing_required: list[str]
    missing_preferred: list[str]
    explanation: str
    warnings: list[str] = field(default_factory=list)


def label_for(score: float) -> str:
    if score >= 75:
        return "Strong match"
    if score >= 55:
        return "Good match"
    if score >= 35:
        return "Partial match"
    return "Weak match"


def _coverage(wanted: list[str], have: set[str]):
    exact = [s for s in wanted if s in have]
    related = {s: sorted(RELATED.get(s, set()) & have) for s in wanted if s not in have}
    related = {s: found for s, found in related.items() if found}
    missing = [s for s in wanted if s not in have and s not in related]
    coverage = (len(exact) + RELATED_CREDIT * len(related)) / len(wanted) if wanted else None
    return exact, related, missing, coverage


def _skills_component(job: JobAnalysis, have: set[str]):
    req_exact, req_rel, req_missing, req_cov = _coverage(job.required, have)
    pref_exact, pref_rel, pref_missing, pref_cov = _coverage(job.preferred, have)
    if req_cov is not None and pref_cov is not None:
        score = (1 - PREFERRED_SHARE) * req_cov + PREFERRED_SHARE * pref_cov
    else:
        score = req_cov if req_cov is not None else pref_cov
    return score, (req_exact, req_rel, req_missing), (pref_exact, pref_rel, pref_missing)


def _experience_component(required: float | None, have: float | None):
    if required is None:
        return None, "The ad does not state a minimum experience."
    if required == 0:
        return 1.0, "The ad welcomes freshers (no minimum experience)."
    if have is None:
        return None, f"The ad asks for about {required:g}+ years; your profile has no experience years."
    if have >= required:
        return 1.0, f"The ad asks for about {required:g}+ years; you list {have:g}."
    gap = required - have
    score = max(0.0, 1 - gap / max(required, 2.0))
    return score, f"The ad asks for about {required:g}+ years; you list {have:g} (gap of {gap:g})."


def score_match(
    candidate: Candidate,
    job_title: str,
    job: JobAnalysis,
    cosine: float | None,
    score_range: tuple[float, float],
    embedding_backend: str,
) -> MatchScore:
    # 1. Skills
    skills_score, req, pref = _skills_component(job, candidate.skills)
    (req_exact, req_rel, req_missing), (pref_exact, pref_rel, pref_missing) = req, pref
    if skills_score is None:
        skills_note = "No known skills were detected in the job text."
    else:
        skills_note = (
            f"{len(req_exact)} of {len(job.required)} required skills found"
            + (f", {len(req_rel)} partly covered" if req_rel else "")
            + (f"; {len(pref_exact)} of {len(job.preferred)} preferred" if job.preferred else "")
            + "."
        )

    # 2. Semantic (wording) similarity, scaled onto 0..1
    low, high = score_range
    semantic = None if cosine is None else min(1.0, max(0.0, (cosine - low) / (high - low)))
    kind = "meaning" if embedding_backend != "lexical" else "shared keywords (fallback, not semantic)"
    semantic_note = (
        "Not computed." if cosine is None
        else f"Text similarity by {kind}: cosine {cosine:.2f}, scaled to {semantic:.2f}."
    )

    # 3. Experience
    experience, experience_note = _experience_component(
        job.min_experience_years, candidate.experience_years
    )

    # 4. Preferred role
    job_roles = matching_roles(job_title, job.min_experience_years)
    if not candidate.preferred_roles:
        role, role_note = None, "Your profile has no preferred roles."
    else:
        shared = [r for r in job_roles if r in candidate.preferred_roles]
        role = 1.0 if shared else 0.0
        role_note = (
            f"Matches your preferred role: {', '.join(shared)}." if shared
            else "Does not match your preferred roles."
        )

    components = [
        Component("skills", skills_score, WEIGHTS["skills"], skills_note),
        Component("semantic", semantic, WEIGHTS["semantic"], semantic_note),
        Component("experience", experience, WEIGHTS["experience"], experience_note),
        Component("role", role, WEIGHTS["role"], role_note),
    ]
    known = [c for c in components if c.score is not None]
    warnings = list(job.warnings)
    if known:
        total_weight = sum(c.weight for c in known)
        score = round(100 * sum(c.weight * c.score for c in known) / total_weight, 2)
    else:
        score = 0.0
        warnings.append("Not enough information to score this job.")

    result = MatchScore(
        score=score, label=label_for(score), components=components,
        matched_required=req_exact, matched_preferred=pref_exact,
        related={**req_rel, **pref_rel}, missing_required=req_missing,
        missing_preferred=pref_missing, explanation="", warnings=warnings,
    )
    result.explanation = build_explanation(result, job)
    return result


def build_explanation(m: MatchScore, job: JobAnalysis) -> str:
    lines = [f"{m.label} ({m.score:.0f}/100) based on skills, wording similarity, experience and role."]
    if job.required:
        text = f"Required skills you have: {', '.join(m.matched_required) or 'none found'}."
        if m.related:
            partial = "; ".join(f"{need} (related: {', '.join(have)})" for need, have in m.related.items())
            text += f" Partly covered: {partial}."
        if m.missing_required:
            text += f" Missing: {', '.join(m.missing_required)}."
        lines.append(text)
    if job.preferred:
        text = f"Preferred skills you have: {', '.join(m.matched_preferred) or 'none found'}."
        if m.missing_preferred:
            text += f" Not found: {', '.join(m.missing_preferred)}."
        lines.append(text)
    for component in m.components:
        if component.name in ("experience", "role", "semantic"):
            lines.append(component.note)
    lines.extend(f"Note: {w}" for w in m.warnings)
    lines.append(CAVEAT)
    return "\n".join(lines)