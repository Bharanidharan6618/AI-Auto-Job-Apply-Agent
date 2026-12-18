"""Real-browser tests against the local fake employer site.
They are skipped automatically if Playwright's browser is not installed."""
import pymupdf
import pytest

from app.automation import mock_site
from app.automation.driver import PlaywrightDriver
from app.automation.policy import AutomationPolicy
from app.automation.runner import run_automation
from app.core.exceptions import AppError

CANDIDATE = {"full_name": "Asha Raman", "email": "asha@example.com", "phone": "+91 98765 43210", "location": "Chennai"}
DOCS = {"resume": "Asha Raman\nSUMMARY\nAspiring AI engineer.", "cover_letter": "I am applying for this role."}
ANSWERS = [{"question": "Why do you want to work here?", "answer": "I enjoy building APIs with FastAPI."}]

pytestmark = pytest.mark.usefixtures("need_browser")


def payload(site, path, mode="prepare", plan=None, **kw):
    data = {"mode": mode, "url": site + path, "allowed_hosts": [], "allow_local": True, "timeout_ms": 8000,
            "candidate": CANDIDATE, "documents": DOCS, "answers": ANSWERS}
    if plan:
        data["plan"] = plan
    data.update(kw)
    return data


@pytest.fixture()
def prepared(site, tmp_path):
    shot = tmp_path / "preview.png"
    result = run_automation(payload(site, "/apply", screenshot_path=str(shot)))
    assert result["mode"] == "automatic"
    return result, shot


def manual_code(result):
    assert result["ok"] and result["mode"] == "manual", result
    return result["manual"]["code"]


# ---------- preparing: fill but never submit ----------
def test_prepare_fills_the_form_takes_a_screenshot_and_submits_nothing(prepared):
    result, shot = prepared
    assert shot.read_bytes()[:4] == b"\x89PNG"
    assert result["signature"] and any(e["kind"] == "resume_file" for e in result["fill_plan"])
    assert mock_site.SUBMISSIONS == []  # nothing was sent


# ---------- submitting only the approved plan ----------
def test_submit_sends_the_approved_values_and_a_real_pdf(site, prepared):
    result, _ = prepared
    plan = {"fill_plan": result["fill_plan"], "signature": result["signature"]}
    out = run_automation(payload(site, "/apply", "submit", plan))["submission"]
    assert out["success"] and out["verified"] and out["clicked"] and not out["simulated"]

    received = mock_site.SUBMISSIONS[0]
    assert received["fields"]["email"] == "asha@example.com" and received["fields"]["full_name"] == "Asha Raman"
    assert received["fields"]["why"] == "I enjoy building APIs with FastAPI."
    assert received["fields"]["website"] == ""  # the hidden honeypot was left empty
    with pymupdf.open(stream=received["resume"]["data"], filetype="pdf") as doc:
        assert "Aspiring AI engineer." in doc[0].get_text()


def test_a_changed_form_is_never_submitted(site, prepared):
    result, _ = prepared
    plan = {"fill_plan": result["fill_plan"], "signature": result["signature"]}
    out = run_automation(payload(site, "/apply-v2", "submit", plan))["submission"]
    assert not out["success"] and out["code"] == "form_changed" and out["clicked"] is False
    assert mock_site.SUBMISSIONS == []


def test_site_rejection_is_reported_as_a_validation_error(site, prepared):
    result, _ = prepared
    plan = {"fill_plan": result["fill_plan"], "signature": result["signature"]}
    out = run_automation(payload(site, "/apply-reject", "submit", plan))["submission"]
    assert not out["success"] and out["code"] == "validation_error" and "no longer accepting" in out["message"]
    assert mock_site.SUBMISSIONS == []


def test_an_unconfirmed_result_is_never_called_a_success(site, prepared):
    result, _ = prepared
    plan = {"fill_plan": result["fill_plan"], "signature": result["signature"]}
    out = run_automation(payload(site, "/apply-silent", "submit", plan))["submission"]
    assert out["success"] and out["verified"] is False and out["code"] == "submit_unverified"
    assert len(mock_site.SUBMISSIONS) == 1


# ---------- pages we must not automate ----------
@pytest.mark.parametrize("path,code", [
    ("/apply-captcha", "captcha_detected"), ("/apply-login", "login_required"),
    ("/apply-challenge", "anti_bot_challenge"), ("/apply-multistep", "unsupported_form"),
    ("/apply-extra", "missing_required_fields"), ("/apply-pattern", "validation_error"),
    ("/missing", "page_not_found"),
])
def test_unsafe_or_unsupported_pages_go_to_the_manual_path(site, path, code):
    assert manual_code(run_automation(payload(site, path))) == code
    assert mock_site.SUBMISSIONS == []


def test_a_site_that_is_not_approved_is_never_opened(site):
    out = run_automation(payload(site, "/apply", url="https://example.com/jobs/1", allow_local=False))
    assert manual_code(out) == "unsupported_site"


def test_redirect_to_a_site_that_is_not_approved_is_refused(site):
    out = run_automation(payload(site, "/apply-redirect", local_hosts=["127.0.0.1"]))
    assert manual_code(out) == "redirected_off_site"


# ---------- navigation failures ----------
def test_navigation_problems_are_reported_as_retryable_errors(site):
    for kwargs, code in [({"url": "http://127.0.0.1:9/apply"}, "navigation_failed"),
                         ({"url": site + "/apply-error"}, "navigation_failed"),
                         ({"url": site + "/apply-slow", "timeout_ms": 1500}, "navigation_timeout")]:
        out = run_automation(payload(site, "/", **kwargs))
        assert not out["ok"] and out["error"]["code"] == code and out["error"]["retryable"]


def test_missing_browser_gives_a_clear_install_hint(site, monkeypatch):
    monkeypatch.setenv("AUTOMATION_CHROMIUM_PATH", "/nonexistent/chrome")
    out = run_automation(payload(site, "/apply"))
    assert not out["ok"] and out["error"]["code"] in ("browser_not_installed", "browser_crashed")


# ---------- the driver (separate process) ----------
def driver(**kw):
    return PlaywrightDriver(AutomationPolicy([], allow_local=True), page_timeout=8, run_timeout=60, **kw)


def spec(site, path):
    return {"url": site + path, "candidate": CANDIDATE, "documents": DOCS, "answers": ANSWERS}


def test_driver_runs_the_helper_process_end_to_end(site):
    d = driver()
    plan_info = d.prepare(spec(site, "/apply"))
    assert plan_info["mode"] == "automatic" and plan_info["automation_supported"]
    plan = {"mode": "automatic", "fill_plan": plan_info["fill_plan"], "signature": plan_info["signature"]}
    result = d.submit(plan, spec(site, "/apply"))
    assert result["success"] and result["verified"] and len(mock_site.SUBMISSIONS) == 1


def test_driver_gives_manual_instructions_without_starting_a_browser(site):
    out = driver().prepare({**spec(site, "/apply"), "url": "https://example.com/jobs/1"})
    assert out["mode"] == "manual" and out["manual"]["code"] == "unsupported_site"
    blocked = driver().submit({"mode": "manual"}, spec(site, "/apply"))
    assert blocked["success"] is False and blocked["code"] == "unsupported_site"


def test_a_hung_browser_is_stopped_and_never_reported_as_failed_submission(site):
    slow = PlaywrightDriver(AutomationPolicy([], allow_local=True), page_timeout=30, run_timeout=2)
    with pytest.raises(AppError) as error:
        slow.prepare(spec(site, "/apply-slow"))
    assert error.value.code == "browser_timeout"
    lost = slow.submit({"mode": "automatic", "fill_plan": [], "signature": "x"}, spec(site, "/apply-slow"))
    assert lost["code"] == "browser_lost" and lost["verified"] is False and lost["success"] is True