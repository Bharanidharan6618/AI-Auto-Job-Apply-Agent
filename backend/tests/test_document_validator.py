from app.services.document_validator import build_allowed, find_violations

FACTS = ["Built REST APIs with FastAPI and MySQL for 3 internal tools. Improved speed by 30%.",
         "Aspiring AI engineer"]


def allowed(**kwargs):
    base = dict(skills=["python", "pytest"], fact_texts=FACTS, years=2.0,
                extra_texts=["Python Developer", "Acme 360"], ignore_phrases=["Python Developer", "Acme 360"])
    base.update(kwargs)
    return build_allowed(**base)


def test_text_that_only_uses_facts_passes():
    text = "I built REST APIs with FastAPI and MySQL for 3 tools and improved speed by 30%. I know Python and pytest."
    assert find_violations(text, allowed()) == []


def test_unknown_skill_is_flagged():
    problems = find_violations("I have used Kubernetes and Docker in production.", allowed())
    assert any("kubernetes" in p for p in problems) and any("docker" in p for p in problems)


def test_skill_in_verified_experience_text_is_allowed_even_if_not_in_skill_list():
    assert find_violations("I built APIs with FastAPI.", allowed(skills=["python"])) == []


def test_invented_numbers_are_flagged_but_profile_years_are_allowed():
    assert find_violations("I have 5 years of experience.", allowed())
    assert find_violations("I have 2 years of experience.", allowed()) == []
    assert find_violations("This cut costs by 45%.", allowed())


def test_unsupported_credentials_and_leadership_are_flagged():
    problems = find_violations("I led a team and am a certified engineer who won an award.", allowed())
    joined = " ".join(problems)
    assert "'led'" in joined and "'certified'" in joined and "'award'" in joined


def test_job_title_words_do_not_count_as_claimed_skills():
    assert find_violations("I am applying for the Python Developer role at Acme 360.", allowed(skills=["pytest"])) == []


def test_placeholders_links_and_emails_are_flagged():
    text = "Dear [Hiring Manager], see https://x.io or mail me@x.io"
    problems = find_violations(text, allowed())
    assert "contains a placeholder" in problems and "contains a link or email address" in problems


def test_ordinary_words_that_are_also_skills_are_not_flagged():
    assert find_violations("I excel at teamwork and react quickly to feedback.", allowed()) == []