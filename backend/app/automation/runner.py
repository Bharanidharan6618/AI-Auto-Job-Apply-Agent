"""Runs ONE browser session in its own process:   python -m app.automation.runner < job.json

Why a separate process: a crash or hang cannot take the web server down, the
browser can be killed on a timeout, and every run starts with a clean browser
(no cookies, no saved logins).

Rules enforced here:
  * only sites allowed by the policy are opened (also after redirects)
  * CAPTCHAs, logins and anti-bot pages stop the run (manual path)
  * hidden fields are never filled, drop-downs and checkboxes are never answered
  * the form is only submitted in 'submit' mode, using the plan the user approved"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

from app.automation import forms, safety
from app.automation.documents import text_to_pdf
from app.automation.policy import AutomationPolicy

RESULT_MARKER = "@@RESULT@@"


def _manual(code: str, message: str, **extra) -> dict:
    return {"ok": True, "mode": "manual", "manual": {"code": code, "reason": message}, **extra}


def _error(code: str, message: str, retryable: bool) -> dict:
    return {"ok": False, "error": {"code": code, "message": message, "retryable": retryable}}


def _launch(playwright):
    path = os.environ.get("AUTOMATION_CHROMIUM_PATH") or None
    extra = json.loads(os.environ.get("AUTOMATION_CHROMIUM_ARGS", "[]"))
    return playwright.chromium.launch(headless=True, executable_path=path, args=["--disable-gpu", *extra])


def run_automation(payload: dict) -> dict:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
    from playwright.sync_api import sync_playwright

    policy = AutomationPolicy(payload["allowed_hosts"], payload["allow_local"],
                              set(payload["local_hosts"]) if payload.get("local_hosts") else None)
    decision = policy.check(payload["url"])
    if not decision.supported:
        return _manual("unsupported_site", decision.reason)

    timeout = payload.get("timeout_ms", 20000)
    workdir = tempfile.mkdtemp(prefix="jobagent-")
    try:
        with sync_playwright() as pw:
            try:
                browser = _launch(pw)
            except PlaywrightError as exc:
                text = str(exc)
                if "Executable doesn't exist" in text or "playwright install" in text:
                    return _error("browser_not_installed",
                                  "The browser is not installed. Run: python -m playwright install chromium", False)
                return _error("browser_crashed", "The browser could not start.", True)
            try:
                return _session(browser, payload, policy, timeout, workdir, PlaywrightError, PlaywrightTimeout)
            finally:
                browser.close()
    except PlaywrightTimeout:
        return _error("browser_timeout", "The browser took too long.", True)
    except PlaywrightError:
        return _error("browser_crashed", "The browser stopped unexpectedly.", True)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _session(browser, payload, policy, timeout, workdir, PlaywrightError, PlaywrightTimeout) -> dict:
    # A brand-new, isolated browser context: no cookies, no storage, no downloads
    context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=False,
                                  service_workers="block", locale="en-US")
    context.set_default_timeout(timeout)
    page = context.new_page()
    context.on("page", lambda extra: extra.close())  # pop-ups are closed

    try:
        response = page.goto(payload["url"], wait_until="domcontentloaded", timeout=timeout)
    except PlaywrightTimeout:
        return _error("navigation_timeout", "The job page took too long to load.", True)
    except PlaywrightError as exc:
        if "net::ERR_" in str(exc):
            return _error("navigation_failed", "The job page could not be reached.", True)
        raise
    status = response.status if response else 0
    if 400 <= status < 500:
        return _manual("page_not_found", f"The job page returned HTTP {status}; the job may be closed.")
    if status >= 500 or status == 0:
        return _error("navigation_failed", f"The job site had an error (HTTP {status}).", True)
    if not policy.host_allowed(page.url):
        return _manual("redirected_off_site", "The link redirected to a site that is not on your approved list.")
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except PlaywrightTimeout:
        pass

    html = page.content()
    blocked = safety.blocked_reason(html)
    if blocked:
        return _manual(*blocked)
    analysis = forms.analyse_html(html)
    if not analysis["supported"]:
        return _manual(analysis["code"], analysis["reason"])

    candidate, documents = payload["candidate"], payload["documents"]
    if payload["mode"] == "submit":
        plan_entries = payload["plan"]["fill_plan"]
        live, _ = forms.build_fill_plan(analysis["fields"], candidate, documents, payload["answers"])
        if forms.plan_signature(live) != payload["plan"]["signature"]:
            return {"ok": True, "submission": {"success": False, "simulated": False, "verified": True,
                    "clicked": False, "code": "form_changed",
                    "message": "The form changed since you approved it. Nothing was submitted."}}
    else:
        plan_entries, problems = forms.build_fill_plan(analysis["fields"], candidate, documents, payload["answers"])
        if problems:
            return _manual("missing_required_fields",
                           "Some required fields need your own input: " + "; ".join(problems[:5]),
                           fill_plan=plan_entries)

    scope = page.locator("form").nth(analysis["form_index"]) if analysis["form_index"] is not None else page
    failure = _fill(scope, plan_entries, documents, payload["answers"], PlaywrightError)
    if failure:
        return _manual(*failure) if payload["mode"] == "prepare" else _no_click(*failure)

    if analysis["form_index"] is not None:
        invalid = scope.evaluate("f => Array.from(f.elements).filter(e => e.willValidate && !e.checkValidity())"
                                 ".map(e => (e.name || e.id) + ': ' + e.validationMessage)")
        if invalid:
            message = "The form's own checks failed: " + "; ".join(invalid[:5])
            return _manual("validation_error", message) if payload["mode"] == "prepare" else _no_click("validation_error", message)

    if payload["mode"] == "prepare":
        shot = payload.get("screenshot_path")
        if shot:
            Path(shot).parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=shot, full_page=True)
        return {"ok": True, "mode": "automatic", "fill_plan": plan_entries,
                "signature": forms.plan_signature(plan_entries), "screenshot": shot,
                "notes": ["The form was filled in a private browser session and NOT submitted. "
                          "Nothing was sent to the employer."]}
    return _submit(page, scope, analysis, timeout, PlaywrightError, PlaywrightTimeout)


def _no_click(code: str, message: str) -> dict:
    return {"ok": True, "submission": {"success": False, "simulated": False, "verified": True,
            "clicked": False, "code": code, "message": message}}


def _fill(scope, entries, documents, answers, PlaywrightError):
    """Fills every 'ready' entry, then reads each value back to be sure."""
    for entry in entries:
        if entry["status"] != "ready" or entry["action"] == "none":
            continue
        locator = scope.locator(entry["selector"]).first
        try:
            if not locator.is_visible():
                if entry["required"]:
                    return "form_changed", f"The required field '{entry['label']}' is not visible."
                continue  # a hidden optional field (possibly a honeypot) is left alone
            if entry["action"] == "upload":
                locator.set_input_files({"name": entry["filename"], "mimeType": "application/pdf",
                                         "buffer": text_to_pdf(documents[entry["doc"]])})
                if locator.evaluate("el => el.files.length") != 1:
                    return "upload_failed", f"The file for '{entry['label']}' was not accepted."
            else:
                value = documents[entry["doc"]] if entry.get("doc") else entry["value"]
                locator.fill(value)
                if locator.input_value() != value:
                    return "fill_failed", f"The field '{entry['label']}' did not keep the value."
        except PlaywrightError:
            return "fill_failed", f"The field '{entry['label']}' could not be filled."
    return None


def _submit(page, scope, analysis, timeout, PlaywrightError, PlaywrightTimeout) -> dict:
    button = scope.locator(analysis["submit"]["selector"]).first
    before = page.url
    try:
        if not button.is_visible():
            return _no_click("form_changed", "The submit button is not visible.")
        clicked = True
        button.click()
    except PlaywrightError:
        return _no_click("submit_failed", "The submit button could not be clicked.")

    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout)
        page.wait_for_timeout(500)
        try:
            page.wait_for_load_state("networkidle", timeout=3000)
        except PlaywrightTimeout:
            pass
        body = page.inner_text("body")[:5000]
        errors = page.eval_on_selector_all(
            '[role=alert], .error, .errors, .invalid-feedback, .field-error, [aria-invalid="true"]',
            "els => els.map(e => e.innerText || e.getAttribute('aria-label') || '')")
        still = page.locator("form").count() > 0
    except (PlaywrightError, PlaywrightTimeout):
        # The click happened, so we cannot be sure whether it worked: never report a failure
        return {"ok": True, "submission": {"success": True, "simulated": False, "verified": False,
                "clicked": clicked, "code": "submit_unverified",
                "message": "The page stopped responding after submitting. Check the employer site before applying again."}}
    verdict = safety.judge_submission(before, page.url, body, errors, still)
    return {"ok": True, "submission": {**verdict, "simulated": False, "clicked": clicked}}


def main() -> int:
    payload = json.loads(sys.stdin.read())
    try:
        result = run_automation(payload)
    except Exception as exc:  # never print details: they may contain personal data
        result = _error("browser_crashed", f"The browser helper failed ({type(exc).__name__}).", True)
    sys.stdout.write("\n" + RESULT_MARKER + json.dumps(result) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())