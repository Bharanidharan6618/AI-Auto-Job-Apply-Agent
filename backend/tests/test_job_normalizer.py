from app.services.job_normalizer import (
    clean_text, extract_min_experience, make_dedup_hash, normalize_posting, parse_datetime,
)
from app.services.job_relevance import matching_roles


def test_clean_text_removes_html_and_scripts():
    text = clean_text("<p>Hello&nbsp;<b>World</b></p><script>alert(1)</script><ul><li>One</li></ul>")
    assert "alert" not in text and "<" not in text
    assert "Hello World" in text and "- One" in text


def test_experience_extraction():
    assert extract_min_experience("Requires 2-4 years of experience") == 2.0
    assert extract_min_experience("3+ years experience in Python") == 3.0
    assert extract_min_experience("Minimum 5 years") == 5.0
    assert extract_min_experience("Freshers welcome") == 0.0
    assert extract_min_experience("We offer 25 days of leave") is None


def test_dedup_hash_ignores_noise():
    a = make_dedup_hash("AI Engineer (m/f/d)", "Acme Technologies Pvt Ltd", "Chennai, India")
    b = make_dedup_hash("ai engineer", "ACME Technologies Private Limited", "Chennai")
    c = make_dedup_hash("AI Engineer", "Other Co", "Chennai")
    assert a == b and a != c


def test_normalize_rejects_bad_data():
    base = dict(source="x", external_id="1", title="Dev", company="Co", location=None,
                description="d", posted_at=None)
    assert normalize_posting(url="https://ok.example/1", **base) is not None
    assert normalize_posting(url="javascript:alert(1)", **base) is None
    assert normalize_posting(url="", **base) is None


def test_parse_datetime():
    assert parse_datetime("2026-12-01T10:00:00Z").year == 2026
    assert parse_datetime(1764583200).year == 2025
    assert parse_datetime("garbage") is None


def test_role_matching():
    assert "AI Engineer" in matching_roles("Senior AI Engineer")
    assert "Junior AI Engineer" in matching_roles("Junior Machine Learning Engineer")
    assert "Python Developer" in matching_roles("Python Backend Developer")
    assert matching_roles("Head Chef") == []
    assert matching_roles("Mail Clerk") == []  # "ai" inside a word must not match