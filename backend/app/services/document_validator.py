"""Checks AI-written text against the candidate's verified facts.

This cannot prove a text is true, but it catches the most common inventions:
unknown skills, new numbers, new credentials, placeholders and links."""
import re
from dataclasses import dataclass, field

from app.services.job_analyzer import canonical_skill
from app.services.resume_parser import EMAIL_RE, extract_skills

NUMBER_RE = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?%?")
CLAIM_WORDS = {
    "certified", "certification", "certificate", "award", "awarded", "patent",
    "patented", "published", "publication", "publications", "phd", "doctorate",
    "mba", "scholarship", "promoted", "founded", "led", "managed",
}
# Common English words that are also in the skill list: too ambiguous to police
AMBIGUOUS_SKILLS = {"excel", "spark", "react", "rag"}
PLACEHOLDER_RE = re.compile(r"\[[^\]]{1,60}\]|\{\{|\}\}|lorem ipsum|<[a-z/][^>]*>", re.I)
URL_RE = re.compile(r"https?://|www\.", re.I)
GREETING_RE = re.compile(r"^\s*(dear\b|to whom)", re.I)
SIGNOFF_RE = re.compile(r"\b(sincerely|best regards|kind regards|yours faithfully)\b", re.I)


def _norm_number(token: str) -> str:
    percent = token.endswith("%")
    value = token.replace(",", "").rstrip("%")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return value + ("%" if percent else "")


@dataclass
class Allowed:
    skills: set[str]
    text: str
    numbers: set[str]
    years: float | None
    ignore_phrases: list[str] = field(default_factory=list)


def build_allowed(skills, fact_texts, years, extra_texts=(), ignore_phrases=()) -> Allowed:
    """fact_texts: verified profile text. extra_texts: public job text (allowed words
    and numbers, but they never make a skill 'verified')."""
    facts = "\n".join(t for t in fact_texts if t).lower()
    everything = (facts + "\n" + "\n".join(t for t in extra_texts if t).lower())
    numbers = {_norm_number(n) for n in NUMBER_RE.findall(everything)}
    if years is not None:
        numbers.add(_norm_number(f"{years:g}"))
    known = {canonical_skill(s) for s in skills} | set(extract_skills(facts))
    return Allowed(known, everything, numbers, years, list(ignore_phrases))


def find_violations(text: str, allowed: Allowed) -> list[str]:
    found: list[str] = []
    scrubbed = text
    for phrase in allowed.ignore_phrases:  # the job title may contain skill words
        if phrase:
            scrubbed = re.sub(re.escape(phrase), " ", scrubbed, flags=re.I)

    for skill in extract_skills(scrubbed):
        if skill not in allowed.skills and skill not in AMBIGUOUS_SKILLS:
            found.append(f"mentions '{skill}', which is not in your verified profile")
    for token in NUMBER_RE.findall(scrubbed):
        norm = _norm_number(token)
        if norm not in allowed.numbers and norm.rstrip("%") not in allowed.numbers:
            found.append(f"contains the number '{token}', which is not in your profile")

    words = set(re.findall(r"[a-z']+", text.lower()))
    allowed_words = set(re.findall(r"[a-z']+", allowed.text))
    for word in sorted(CLAIM_WORDS & words - allowed_words):
        found.append(f"makes a claim ('{word}') that is not in your profile")
    if PLACEHOLDER_RE.search(text):
        found.append("contains a placeholder")
    if URL_RE.search(text) or EMAIL_RE.search(text):
        found.append("contains a link or email address")
    return list(dict.fromkeys(found))