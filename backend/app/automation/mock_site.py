"""A local, fake employer website for testing browser automation safely.

    python -m app.automation.mock_site --port 8765

Nothing here talks to the internet. Pages:
  /apply            a normal application form
  /apply-captcha    has a CAPTCHA            -> automation must refuse
  /apply-login      needs a password         -> automation must refuse
  /apply-challenge  anti-bot interstitial    -> automation must refuse
  /apply-multistep  only a 'Next' button     -> not supported
  /apply-extra      extra required question  -> needs the user
  /apply-pattern    strict phone pattern     -> client-side validation error
  /apply-reject     server always rejects    -> server-side validation error
  /apply-silent     accepts but says nothing -> result cannot be verified
  /apply-v2         form with a new field    -> 'form changed'
  /apply-slow       answers after 4 seconds  -> timeout
  /apply-error      HTTP 500        /apply-redirect  goes to another host
  /received         JSON list of what the fake site has received
"""
import argparse
import json
import time
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape

SUBMISSIONS: list[dict] = []  # what the fake site "received" (used by tests)


def _field(label, name, input_html):
    return f'<p><label for="{name}">{label}</label><br>{input_html}</p>'


def form_page(variant: str = "", errors: list[str] | None = None, port: int = 0) -> str:
    err = "".join(f'<div role="alert" class="error">{escape(e)}</div>' for e in errors or [])
    body = [f"<h1>Apply: AI Engineer (mock company)</h1>", err, '<form method="post" enctype="multipart/form-data" action="/apply">']
    if variant == "login":
        body = ["<h1>Sign in to apply</h1>", '<form method="post"><label for="u">Email</label><input id="u" name="u">'
                '<label for="p">Password</label><input id="p" name="p" type="password"><button type="submit">Sign in</button></form>']
        return "<html><body>" + "".join(body) + "</body></html>"
    body.append(_field("Full name", "full_name", '<input id="full_name" name="full_name" required>'))
    body.append(_field("Email", "email", '<input id="email" name="email" type="email" required>'))
    phone_attr = ' pattern="[0-9]{10}" title="10 digits only"' if variant == "pattern" else ""
    body.append(_field("Phone", "phone", f'<input id="phone" name="phone" type="tel"{phone_attr}>'))
    body.append(_field("Location", "location", '<input id="location" name="location">'))
    body.append(_field("Resume (PDF)", "resume", '<input id="resume" name="resume" type="file" accept=".pdf" required>'))
    body.append(_field("Cover letter", "cover_letter", '<textarea id="cover_letter" name="cover_letter"></textarea>'))
    body.append(_field("Why do you want to work here?", "why",
                       '<textarea id="why" name="why" required></textarea>'))
    body.append('<div style="display:none"><label for="website">Leave this empty</label>'
                '<input id="website" name="website" tabindex="-1" autocomplete="off"></div>')
    if variant == "extra":
        body.append(_field("Are you legally authorised to work in this country?", "auth",
                           '<select id="auth" name="auth" required><option value="">Choose</option>'
                           '<option>Yes</option><option>No</option></select>'))
    if variant == "v2":
        body.append(_field("Favourite colour", "colour", '<input id="colour" name="colour" required>'))
    if variant == "captcha":
        body.append('<div class="g-recaptcha" data-sitekey="mock"></div>')
    if variant == "multistep":
        body.append('<button type="button" id="next">Next</button></form>')
    else:
        body.append('<button type="submit">Submit application</button></form>')
    return "<html><head><title>Apply</title></head><body>" + "".join(body) + "</body></html>"


def thanks_page() -> str:
    return "<html><body><h1>Thank you for applying!</h1><p>Your application has been received.</p></body></html>"


def parse_multipart(content_type: str, body: bytes) -> dict:
    message = BytesParser(policy=policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body)
    fields: dict = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if part.get_filename() is not None:
            fields[name] = {"filename": part.get_filename(), "data": part.get_payload(decode=True) or b""}
        else:
            fields[name] = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
    return fields


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status=200, html="", headers=None):
        data = html.encode()
        self.send_response(status)
        extra = headers or {}
        if "Content-Type" not in extra:
            self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for key, value in extra.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the browser gave up waiting (timeout tests)

    def do_GET(self):
        path = self.path.split("?")[0]
        variants = {"/apply": "", "/apply-captcha": "captcha", "/apply-login": "login",
                    "/apply-multistep": "multistep", "/apply-extra": "extra",
                    "/apply-pattern": "pattern", "/apply-v2": "v2", "/apply-reject": "",
                    "/apply-silent": ""}
        if path in variants:
            return self._send(html=form_page(variants[path]))
        if path == "/apply-challenge":
            return self._send(html="<html><body><h1>Just a moment...</h1>"
                                   "<p>Checking your browser before accessing the site.</p></body></html>")
        if path == "/received":  # what this fake site has received (for your own checking)
            summary = [{"page": x["page"], "fields": x["fields"],
                        "resume": {"filename": x["resume"].get("filename"), "bytes": len(x["resume"].get("data", b""))}}
                       for x in SUBMISSIONS]
            return self._send(html=json.dumps(summary, indent=2), headers={"Content-Type": "application/json"})
        if path == "/apply-slow":
            time.sleep(4)
            return self._send(html=form_page())
        if path == "/apply-error":
            return self._send(500, "<h1>Server error</h1>")
        if path == "/apply-redirect":
            host = self.headers.get("Host", "").replace("127.0.0.1", "localhost")
            return self._send(302, "", {"Location": f"http://{host}/apply"})
        self._send(404, "<h1>Not found</h1>")

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)
        referer_path = self.headers.get("Referer", "").split("?")[0].rsplit("/", 1)[-1]
        fields = parse_multipart(self.headers.get("Content-Type", ""), body)
        errors = []
        if fields.get("website"):
            errors.append("Bot detected.")
        if not fields.get("full_name", "").strip():
            errors.append("Full name is required.")
        if "@" not in fields.get("email", ""):
            errors.append("Please enter a valid email.")
        resume = fields.get("resume") or {}
        if not resume.get("data", b"").startswith(b"%PDF"):
            errors.append("Resume must be a PDF.")
        if len(fields.get("why", "").strip()) < 10:
            errors.append("Please tell us more about why you want to work here.")
        if referer_path == "apply-reject":
            errors.append("This position is no longer accepting applications.")
        if errors:
            return self._send(html=form_page(errors=errors))
        SUBMISSIONS.append({"fields": {k: v for k, v in fields.items() if not isinstance(v, dict)},
                            "resume": resume, "page": referer_path})
        if referer_path == "apply-silent":
            return self._send(html="<html><body><p>OK</p></body></html>")
        self._send(html=thanks_page())


def start_server(port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    server = start_server(args.port)
    print(f"Mock employer site: http://127.0.0.1:{args.port}/apply  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass