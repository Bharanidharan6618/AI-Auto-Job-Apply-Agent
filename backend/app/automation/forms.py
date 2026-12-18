"""Finds the application form in a page's HTML and decides what goes into each field.

Everything here is plain Python on text, so it can be tested without a browser.
Rules that protect the candidate:
  * hidden fields (often anti-bot honeypots) are never filled
  * checkboxes, radio buttons and drop-downs are never answered for the user
  * a required field we have no verified value for stops automation (manual path)"""
import difflib
import hashlib
import json
import re
from html.parser import HTMLParser

VOID = {"input", "br", "img", "hr", "meta", "link", "area", "base", "col", "embed", "source", "track", "wbr"}
BUTTON_INPUTS = {"submit", "button", "image", "reset"}
HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.I)


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms: list[dict] = []
        self.loose = {"index": None, "attrs": {}, "fields": [], "buttons": []}
        self.cur: dict | None = None
        self.stack: list[tuple[str, bool]] = []
        self.hidden_depth = 0
        self.labels: list[dict] = []
        self.label_for: dict[str, str] = {}
        self.select: dict | None = None
        self.button: dict | None = None
        self.in_option = False
        self.in_textarea = False

    def _target(self):
        return self.cur if self.cur is not None else self.loose

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        hidden = ("hidden" in a or a.get("aria-hidden") == "true" or bool(HIDDEN_STYLE.search(a.get("style", ""))))
        if tag not in VOID:
            self.stack.append((tag, hidden))
            self.hidden_depth += hidden
        is_hidden = self.hidden_depth > 0 or (tag in VOID and hidden)

        if tag == "form":
            self.cur = {"index": len(self.forms), "attrs": a, "fields": [], "buttons": []}
            self.forms.append(self.cur)
        elif tag == "label":
            self.labels.append({"for": a.get("for"), "text": [], "fields": []})
        elif tag == "input":
            kind = (a.get("type") or "text").lower()
            if kind in BUTTON_INPUTS:
                self._target()["buttons"].append({"tag": "input", "type": kind, "text": a.get("value", ""), "id": a.get("id", ""), "name": a.get("name", ""), "hidden": is_hidden})
            else:
                self._add_field("input", kind, a, is_hidden)
        elif tag == "textarea":
            self.in_textarea = True
            self._add_field("textarea", "textarea", a, is_hidden)
        elif tag == "select":
            self.select = self._add_field("select", "select", a, is_hidden)
            self.select["options"] = []
        elif tag == "option" and self.select is not None:
            self.in_option = True
            self.select["options"].append({"value": a.get("value", ""), "text": ""})
        elif tag == "button":
            self.button = {"tag": "button", "type": (a.get("type") or "submit").lower(), "text": "",
                           "id": a.get("id", ""), "name": a.get("name", ""), "hidden": is_hidden}
            self._target()["buttons"].append(self.button)

    def _add_field(self, tag, kind, a, hidden):
        field = {
            "tag": tag, "type": kind, "name": a.get("name", ""), "id": a.get("id", ""),
            "label": "", "placeholder": a.get("placeholder", ""),
            "required": "required" in a or a.get("aria-required") == "true",
            "options": [], "accept": a.get("accept", ""), "autocomplete": a.get("autocomplete", ""),
            "aria_label": a.get("aria-label", ""), "hidden": hidden or kind == "hidden",
        }
        self._target()["fields"].append(field)
        if self.labels:
            self.labels[-1]["fields"].append(field)
        return field

    def handle_endtag(self, tag):
        if tag == "label" and self.labels:
            label = self.labels.pop()
            text = " ".join(" ".join(label["text"]).split())
            for field in label["fields"]:
                field["label"] = field["label"] or text
            if label["for"]:
                self.label_for[label["for"]] = text
        elif tag == "form":
            self.cur = None
        elif tag == "select":
            self.select = None
        elif tag == "option":
            self.in_option = False
        elif tag == "textarea":
            self.in_textarea = False
        elif tag == "button":
            self.button = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                _, was_hidden = self.stack.pop(i)
                self.hidden_depth -= was_hidden
                break

    def handle_data(self, data):
        if self.in_option and self.select is not None and self.select["options"]:
            self.select["options"][-1]["text"] += data
        elif self.button is not None:
            self.button["text"] += data
        elif self.labels and self.select is None and not self.in_textarea:
            self.labels[-1]["text"].append(data)


def _css(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _selector(field: dict) -> str | None:
    if field["id"]:
        return f'[id="{_css(field["id"])}"]'
    if field["name"]:
        return f'[name="{_css(field["name"])}"]'
    return None


def _field_text(field: dict) -> str:
    return " ".join([field["label"], field["aria_label"], field["name"], field["id"],
                     field["placeholder"], field["autocomplete"]]).lower()


def classify(field: dict) -> str:
    text, kind = _field_text(field), field["type"]
    if kind == "file":
        if "cover" in text:
            return "cover_letter_file"
        return "resume_file" if re.search(r"resume|cv|curriculum|file|upload|attach", text) else "other_file"
    if kind in ("checkbox", "radio"):
        return "choice"
    if field["tag"] == "select":
        return "select"
    if kind == "email" or re.search(r"e-?mail", text):
        return "email"
    if kind == "tel" or re.search(r"phone|mobile|telephone|contact number", text):
        return "phone"
    if re.search(r"first.?name|given.?name", text):
        return "first_name"
    if re.search(r"last.?name|surname|family.?name", text):
        return "last_name"
    if re.search(r"full.?name|your name|applicant name|\bname\b", text) and "company" not in text:
        return "full_name"
    if field["tag"] == "textarea" and re.search(r"cover.?letter|motivation letter", text):
        return "cover_letter_text"
    if re.search(r"linkedin|github|portfolio|website|personal url|\burl\b", text):
        return "web_link"
    if re.search(r"\bcity\b|location|address|where are you based|\bcountry\b", text):
        return "location"
    if field["tag"] == "textarea" or kind in ("text", "search"):
        return "question"
    return "other"


def _normalise(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", text.lower()).split())


def match_question(label: str, answers: list[dict]) -> dict | None:
    """Pair a form question with one of the user's prepared questions."""
    target = _normalise(label)
    best, best_score = None, 0.0
    for item in answers:
        other = _normalise(item["question"])
        if not target or not other:
            continue
        ratio = difflib.SequenceMatcher(None, target, other).ratio()
        a, b = set(target.split()), set(other.split())
        overlap = len(a & b) / max(len(a | b), 1)
        score = max(ratio, overlap)
        if score > best_score:
            best, best_score = item, score
    return best if best_score >= 0.55 else None


def analyse_html(html: str) -> dict:
    parser = _Parser()
    parser.feed(html)
    parser.close()
    candidates = parser.forms or ([parser.loose] if parser.loose["fields"] else [])
    for form in parser.forms + [parser.loose]:
        for field in form["fields"]:
            if not field["label"] and field["id"] in parser.label_for:
                field["label"] = parser.label_for[field["id"]]
    if not candidates:
        return {"supported": False, "code": "form_not_found", "reason": "No application form was found on the page."}

    def score(form):
        fields = [f for f in form["fields"] if not f["hidden"]]
        points = 3 * any(f["type"] == "file" for f in fields) + 2 * any(classify(f) == "email" for f in fields) + len(fields)
        marker = (form["attrs"].get("action", "") + form["attrs"].get("id", "") + form["attrs"].get("class", "")).lower()
        return points - (10 if re.search(r"search|subscribe|newsletter|login|signin", marker) else 0)

    form = max(candidates, key=score)
    visible = [f for f in form["fields"] if not f["hidden"]]
    if not visible:
        return {"supported": False, "code": "form_not_found", "reason": "The form has no visible fields."}

    submits = [b for b in form["buttons"] if not b["hidden"] and b["type"] in ("submit", "image")]
    applying = [b for b in submits if re.search(r"apply|submit|send", b["text"], re.I) or b["tag"] == "input"]
    if not (applying or submits):
        steps = [b for b in form["buttons"] if re.search(r"next|continue", b["text"], re.I)]
        reason = ("This is a multi-step form, which is not supported." if steps
                  else "No submit button was found.")
        return {"supported": False, "code": "unsupported_form", "reason": reason}
    button = (applying or submits)[0]
    if button["tag"] == "input":
        selector = 'input[type="submit"]' if button["type"] == "submit" else 'input[type="image"]'
    else:
        text = _css(" ".join(button["text"].split()))
        selector = f'button:has-text("{text}")' if text else 'button[type="submit"]'

    fields = []
    for field in form["fields"]:
        fields.append({**field, "kind": classify(field), "selector": _selector(field)})
    return {"supported": True, "form_index": form.get("index"), "fields": fields,
            "submit": {"selector": selector, "text": " ".join(button["text"].split())}}


def build_fill_plan(fields: list[dict], candidate: dict, docs: dict, answers: list[dict]):
    """Returns (plan entries, problems). Problems are required fields we cannot fill."""
    first, _, last = (candidate.get("full_name") or "").partition(" ")
    plain = {"full_name": candidate.get("full_name"), "first_name": first or None,
             "last_name": last or None, "email": candidate.get("email"),
             "phone": candidate.get("phone"), "location": candidate.get("location")}
    entries, problems = [], []
    for field in fields:
        if field["hidden"] or field["kind"] in ("other_file",) and not field["required"]:
            continue
        kind = field["kind"]
        label = field["label"] or field["aria_label"] or field["placeholder"] or field["name"] or field["id"]
        entry = {"kind": kind, "label": label[:120], "selector": field["selector"],
                 "required": field["required"], "action": "fill", "status": "ready", "value": None}
        reason = None
        if kind in plain:
            entry["value"] = plain[kind]
        elif kind == "resume_file":
            entry.update(action="upload", doc="resume", filename="resume.pdf")
            reason = None if "resume" in docs else "no approved resume document"
        elif kind == "cover_letter_file":
            entry.update(action="upload", doc="cover_letter", filename="cover_letter.pdf")
            reason = None if "cover_letter" in docs else "no cover letter document"
        elif kind == "cover_letter_text":
            entry.update(doc="cover_letter")
            reason = None if "cover_letter" in docs else "no cover letter document"
        elif kind == "question":
            match = match_question(field["label"] or field["placeholder"], answers)
            if match and match.get("answer"):
                entry.update(value=match["answer"], question=match["question"])
            elif match:
                reason = "this question needs your own answer"
            else:
                reason = "no prepared answer for this question"
        elif kind in ("choice", "select", "web_link", "other_file", "other"):
            reason = "not answered automatically"
            entry["action"] = "none"
        if entry["selector"] is None:
            reason = reason or "the field cannot be located reliably"
        if entry["action"] == "fill" and not entry.get("doc") and not entry["value"] and reason is None:
            reason = "no verified value in your profile"
        if reason:
            entry["status"] = "missing" if field["required"] else "skipped"
            entry["reason"] = reason
            if field["required"]:
                problems.append(f"{entry['label'] or entry['kind']}: {reason}")
        entries.append(entry)
    return entries, problems


def plan_signature(entries: list[dict]) -> str:
    shape = sorted([e["kind"], e["selector"], e["action"], e["required"]] for e in entries)
    return hashlib.sha256(json.dumps(shape).encode()).hexdigest()