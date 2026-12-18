import pymupdf
import pytest

from app.automation import forms, mock_site, safety
from app.automation.documents import text_to_pdf
from app.automation.policy import AutomationPolicy

CANDIDATE = {"full_name": "Asha Raman", "email": "asha@example.com", "phone": "+91 98765 43210", "location": "Chennai"}
DOCS = {"resume": "resume text", "cover_letter": "cover letter text"}
ANSWERS = [{"question": "Why do you want to work here?", "answer": "Because I like building APIs."}]


def plan_for(html, candidate=CANDIDATE, docs=DOCS, answers=ANSWERS):
    analysis = forms.analyse_html(html)
    assert analysis["supported"], analysis
    return analysis, *forms.build_fill_plan(analysis["fields"], candidate, docs, answers)


# ---------- which sites may be automated ----------
def test_policy_allows_only_listed_https_hosts_and_optional_local():
    policy = AutomationPolicy(["jobs.example.org"], allow_local=False)
    assert policy.check("https://jobs.example.org/apply/1").supported
    for url, word in [("http://jobs.example.org/apply", "https"), ("https://other.com/apply", "approved"),
                      ("http://127.0.0.1:8000/apply", "Local"), ("ftp://jobs.example.org/x", "http"),
                      ("https://user:pw@jobs.example.org/x", "credentials"), ("not a url", "http")]:
        decision = policy.check(url)
        assert not decision.supported and word.lower() in decision.reason.lower(), url
    assert AutomationPolicy([], allow_local=True).check("http://127.0.0.1:8765/apply").supported
    assert not AutomationPolicy([], allow_local=True).check("https://example.com/").supported


# ---------- finding and filling the form ----------
def test_standard_form_is_understood_and_hidden_honeypot_is_ignored():
    analysis, entries, problems = plan_for(mock_site.form_page())
    kinds = {e["kind"]: e for e in entries}
    assert problems == [] and analysis["submit"]["text"] == "Submit application"
    assert kinds["full_name"]["value"] == "Asha Raman" and kinds["email"]["value"] == "asha@example.com"
    assert kinds["resume_file"]["action"] == "upload" and kinds["cover_letter_text"]["doc"] == "cover_letter"
    assert kinds["question"]["value"].startswith("Because")
    assert "web_link" not in kinds  # the hidden 'website' field is never touched
    assert all(e["selector"] for e in entries)


def test_labels_can_wrap_fields_or_come_from_aria_and_placeholder():
    html = """<form><label>Full name <input name="n"></label>
      <input name="e" type="email" aria-label="Work email">
      <input name="p" placeholder="Mobile phone"><textarea name="q">x</textarea>
      <button type="submit">Apply</button></form>"""
    analysis = forms.analyse_html(html)
    kinds = {f["name"]: f["kind"] for f in analysis["fields"]}
    assert kinds == {"n": "full_name", "e": "email", "p": "phone", "q": "question"}


def test_name_is_split_for_first_and_last_name_fields():
    html = ('<form><input name="first_name"><input name="last_name">'
            '<input name="email" type="email"><button>Apply</button></form>')
    _, entries, _ = plan_for(html)
    values = {e["kind"]: e["value"] for e in entries}
    assert values["first_name"] == "Asha" and values["last_name"] == "Raman"


def test_required_fields_we_cannot_fill_stop_automation_with_a_reason():
    _, entries, problems = plan_for(mock_site.form_page("extra"))
    assert any("authorised to work" in p and "not answered automatically" in p for p in problems)
    select = next(e for e in entries if e["kind"] == "select")
    assert select["status"] == "missing" and select["action"] == "none"

    _, _, problems = plan_for(mock_site.form_page(), candidate={**CANDIDATE, "email": None})
    assert any("no verified value" in p for p in problems)
    _, _, problems = plan_for(mock_site.form_page(), answers=[])
    assert any("no prepared answer" in p for p in problems)
    _, _, problems = plan_for(mock_site.form_page(), answers=[{"question": "Why do you want to work here?", "answer": None}])
    assert any("needs your own answer" in p for p in problems)
    _, _, problems = plan_for(mock_site.form_page(), docs={})
    assert any("no approved resume" in p for p in problems)


def test_optional_unknown_fields_are_skipped_not_guessed():
    html = ('<form><input name="email" type="email" required><input name="linkedin" placeholder="LinkedIn URL">'
            '<select name="src"><option>Google</option></select><input type="checkbox" name="news">'
            '<input name="phone" type="tel"><button>Send</button></form>')
    _, entries, problems = plan_for(html, candidate={**CANDIDATE, "phone": None})
    by_kind = {e["kind"]: e for e in entries}
    assert problems == []
    for kind in ("web_link", "select", "choice", "phone"):
        assert by_kind[kind]["status"] == "skipped"


def test_forms_that_are_not_supported_are_reported():
    assert forms.analyse_html("<p>No form here</p>")["code"] == "form_not_found"
    assert forms.analyse_html(mock_site.form_page("multistep"))["code"] == "unsupported_form"
    newsletter = ('<form action="/subscribe"><input name="email" type="email"><button>Subscribe</button></form>'
                  + mock_site.form_page().split("<body>")[1].split("</body>")[0])
    chosen = forms.analyse_html(newsletter)
    assert chosen["supported"] and any(f["kind"] == "resume_file" for f in chosen["fields"])  # picks the real form


def test_question_matching_is_fuzzy_but_not_careless():
    answers = [{"question": "Why do you want to work at our company?", "answer": "A"},
               {"question": "Describe a project you are proud of.", "answer": "B"}]
    assert forms.match_question("Why do you want to work here?", answers)["answer"] == "A"
    assert forms.match_question("Tell us about a project you're proud of", answers)["answer"] == "B"
    assert forms.match_question("What is your favourite colour?", answers) is None


def test_signature_changes_when_the_form_changes():
    _, first, _ = plan_for(mock_site.form_page())
    _, same, _ = plan_for(mock_site.form_page())
    analysis = forms.analyse_html(mock_site.form_page("v2"))
    other, _ = forms.build_fill_plan(analysis["fields"], CANDIDATE, DOCS, ANSWERS)
    assert forms.plan_signature(first) == forms.plan_signature(same) != forms.plan_signature(other)


# ---------- protections we never work around ----------
@pytest.mark.parametrize("variant,code", [("captcha", "captcha_detected"), ("login", "login_required")])
def test_captcha_and_login_pages_are_refused(variant, code):
    assert safety.blocked_reason(mock_site.form_page(variant))[0] == code


def test_anti_bot_interstitials_are_refused():
    page = "<h1>Just a moment...</h1><p>Checking your browser before accessing</p>"
    assert safety.blocked_reason(page)[0] == "anti_bot_challenge"
    assert safety.blocked_reason(mock_site.form_page()) is None


def test_submission_results_are_judged_carefully():
    ok = safety.judge_submission("http://x/apply", "http://x/apply", "Thank you for applying!", [], False)
    assert ok["success"] and ok["verified"]
    redirect = safety.judge_submission("http://x/apply", "http://x/thank-you", "", [], False)
    assert redirect["verified"]
    rejected = safety.judge_submission("http://x/apply", "http://x/apply", "Apply", ["Email is required."], True)
    assert not rejected["success"] and rejected["code"] == "validation_error" and "Email is required" in rejected["message"]
    unclear = safety.judge_submission("http://x/apply", "http://x/apply", "OK", [], False)
    assert unclear["success"] and not unclear["verified"] and unclear["code"] == "submit_unverified"


# ---------- the attached file ----------
def test_text_becomes_a_real_pdf_with_the_same_text():
    pdf = text_to_pdf("Asha Raman\nSUMMARY\nBuilt REST APIs.")
    assert pdf.startswith(b"%PDF")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        text = doc[0].get_text()
    assert "Asha Raman" in text and "Built REST APIs." in text


def test_long_text_uses_several_pages_and_odd_characters_do_not_crash():
    pdf = text_to_pdf("line of text\n" * 200 + "naïve café ??")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc.page_count > 1