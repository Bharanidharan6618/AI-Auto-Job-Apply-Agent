"""Decides which of our target roles a job title matches."""
import re

AI_PHRASES = (
    "artificial intelligence", "machine learning", "deep learning",
    "generative ai", "computer vision",
)
AI_TOKENS = {"ai", "ml", "nlp", "llm", "genai"}
BUILDER_TOKENS = {"engineer", "developer"}
JUNIOR_TOKENS = {
    "junior", "jr", "associate", "graduate", "entry", "trainee", "fresher",
    "intern", "internship",
}
PYTHON_ROLE_TOKENS = {
    "developer", "engineer", "programmer", "backend", "software", "fullstack", "stack",
}


def _tokens(title: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#]+", title.lower()))


def matching_roles(title: str, min_experience_years: float | None = None) -> list[str]:
    tokens, lowered = _tokens(title), title.lower()
    roles = []

    is_ai = bool(tokens & AI_TOKENS) or any(p in lowered for p in AI_PHRASES)
    if is_ai and tokens & BUILDER_TOKENS:
        roles.append("AI Engineer")
        junior_title = bool(tokens & JUNIOR_TOKENS)
        junior_exp = min_experience_years is not None and min_experience_years <= 2
        if junior_title or junior_exp:
            roles.append("Junior AI Engineer")

    if "python" in tokens and tokens & PYTHON_ROLE_TOKENS:
        roles.append("Python Developer")
    return roles


def is_relevant(title: str, min_experience_years: float | None, wanted: list[str]) -> bool:
    return bool(set(matching_roles(title, min_experience_years)) & set(wanted))