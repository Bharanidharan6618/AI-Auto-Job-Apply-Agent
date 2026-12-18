"""Stops automation on pages that are protected against it or need an account.
We never try to solve, bypass or work around any of these."""
import re

CHECKS = [
    ("captcha_detected", "The page has a CAPTCHA, which must be completed by a person.",
     re.compile(r"g-recaptcha|recaptcha/api|hcaptcha|h-captcha|cf-turnstile|challenges\.cloudflare\.com|captcha", re.I)),
    ("anti_bot_challenge", "The site is checking whether a person is visiting.",
     re.compile(r"checking your browser|verify (that )?you are (a )?human|just a moment\.\.\.|are you a robot|"
                r"unusual traffic|attention required", re.I)),
    ("login_required", "The page requires you to sign in or create an account.",
     re.compile(r'type=["\']?password|sign in to apply|log ?in to apply|create an account to apply', re.I)),
]


def blocked_reason(html: str) -> tuple[str, str] | None:
    for code, message, pattern in CHECKS:
        if pattern.search(html):
            return code, message
    return None


SUCCESS = re.compile(
    r"thank you for (applying|your application)|application (has been )?(received|submitted|sent)|"
    r"successfully (applied|submitted)|we('ve| have) received your application", re.I)


def judge_submission(url_before: str, url_after: str, body_text: str, error_messages: list[str],
                     form_still_present: bool) -> dict:
    """Decides what happened after the submit button was pressed."""
    path_after = url_after.split("?")[0].lower()
    if SUCCESS.search(body_text or "") or re.search(r"thank|success|confirmation", path_after):
        return {"success": True, "verified": True, "code": None, "message": "The site confirmed the application."}
    messages = [m.strip() for m in error_messages if m and m.strip()]
    if messages and form_still_present:
        return {"success": False, "verified": True, "code": "validation_error",
                "message": "The site rejected the form: " + " | ".join(messages)[:400]}
    return {"success": True, "verified": False, "code": "submit_unverified",
            "message": "The form was sent but the site did not clearly confirm it. Check the employer site "
                       "before applying again."}