from app.services.job_analyzer import analyze_text, canonical_skill

STRUCTURED = """About us:
We build AI products.

Requirements:
- 3+ years of experience with Python and FastAPI
- Hands-on NLP work
- Experience with MySQL

Nice to have:
- Docker
- Kubernetes

Responsibilities:
- Build APIs with Flask
"""


def test_structured_ad_splits_required_and_preferred():
    result = analyze_text("AI Engineer", STRUCTURED)
    assert {"python", "fastapi", "nlp", "mysql", "flask"} <= set(result.required)
    assert set(result.preferred) == {"docker", "kubernetes"}
    assert result.min_experience_years == 3.0


def test_inline_preferred_cue_only_affects_its_sentence():
    text = "You know Python and SQL. Experience with Docker is a plus. " * 8
    result = analyze_text("Developer", text)
    assert "python" in result.required and "sql" in result.required
    assert result.preferred == ["docker"]


def test_title_skills_count_as_required():
    assert "python" in analyze_text("Python Developer", "Join our team. " * 40).required


def test_warnings_for_short_or_empty_ads():
    result = analyze_text("Chef", "Cook food.")
    assert result.required == [] and len(result.warnings) == 2


def test_stated_experience_wins_over_text():
    assert analyze_text("Dev", "2 years of experience " * 30, 5.0).min_experience_years == 5.0


def test_canonical_skill_aliases():
    assert canonical_skill(" Sklearn ") == "scikit-learn"
    assert canonical_skill("Rust") == "rust"