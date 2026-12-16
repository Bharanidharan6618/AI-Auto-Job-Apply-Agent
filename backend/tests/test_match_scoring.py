from app.services.job_analyzer import JobAnalysis
from app.services.match_scoring import CAVEAT, Candidate, score_match

RANGE = (0.15, 0.65)


def job(required=(), preferred=(), years=None, warnings=()):
    return JobAnalysis(list(required), list(preferred), years, list(warnings))


def run(candidate, analysis, cosine=0.5, title="AI Engineer"):
    return score_match(candidate, title, analysis, cosine, RANGE, "sentence-transformers")


def part(result, name):
    return next(c for c in result.components if c.name == name)


def test_strong_candidate_scores_high():
    candidate = Candidate({"python", "nlp", "fastapi", "docker"}, 3.0, ["AI Engineer"])
    result = run(candidate, job(["python", "nlp", "fastapi"], ["docker"], 2.0), cosine=0.6)
    assert result.score >= 75 and result.label == "Strong match"
    assert result.missing_required == []


def test_missing_skills_lower_score_and_are_named():
    candidate = Candidate({"python"}, 3.0, ["AI Engineer"])
    result = run(candidate, job(["python", "pytorch", "nlp", "docker"]), cosine=0.3)
    assert set(result.missing_required) == {"pytorch", "nlp", "docker"}
    assert result.score < 55
    assert "Missing: pytorch, nlp, docker" in result.explanation


def test_related_skill_gets_half_credit_and_is_explained():
    candidate = Candidate({"scikit-learn"}, None, None)
    result = run(candidate, job(["machine learning"]))
    assert part(result, "skills").score == 0.5
    assert result.related == {"machine learning": ["scikit-learn"]}
    assert "Partly covered" in result.explanation


def test_experience_gap_reduces_experience_component():
    candidate = Candidate({"python"}, 1.0, None)
    result = run(candidate, job(["python"], years=4.0))
    assert part(result, "experience").score == 0.25
    assert "gap of 3" in part(result, "experience").note


def test_unknown_components_are_excluded_and_weights_renormalised():
    result = run(Candidate({"python"}), job(["python"]), cosine=0.65)
    assert part(result, "experience").score is None and part(result, "role").score is None
    assert result.score == 100.0  # skills and semantic are both perfect


def test_role_component():
    yes = run(Candidate({"python"}, 2.0, ["AI Engineer"]), job(["python"]), title="AI Engineer")
    no = run(Candidate({"python"}, 2.0, ["Python Developer"]), job(["python"]), title="AI Engineer")
    assert part(yes, "role").score == 1.0 and part(no, "role").score == 0.0


def test_semantic_scaling_is_clamped():
    low = run(Candidate({"python"}), job(["python"]), cosine=0.0)
    high = run(Candidate({"python"}), job(["python"]), cosine=0.99)
    assert part(low, "semantic").score == 0.0 and part(high, "semantic").score == 1.0


def test_no_information_gives_zero_not_a_crash():
    result = score_match(Candidate(set()), "x", job(), None, RANGE, "lexical")
    assert result.score == 0.0 and any("Not enough" in w for w in result.warnings)


def test_explanation_always_has_caveat_and_warnings():
    result = run(Candidate({"python"}), job(["python"], warnings=["Short ad."]))
    assert result.explanation.endswith(CAVEAT) and "Note: Short ad." in result.explanation


def test_lexical_backend_is_labelled_as_not_semantic():
    result = score_match(Candidate({"python"}), "x", job(["python"]), 0.2, (0.02, 0.35), "lexical")
    assert "not semantic" in part(result, "semantic").note