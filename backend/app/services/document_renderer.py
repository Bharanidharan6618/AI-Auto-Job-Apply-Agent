"""Turns structured document data into plain text (for preview and copy-paste)."""


def _line(*items) -> str:
    return " | ".join(str(i) for i in items if i)


def render_resume(d: dict) -> str:
    out = [d["name"], _line(d.get("email"), d.get("phone"), d.get("location"))]
    if d.get("headline"):
        out.append(d["headline"])
    out += ["", "SUMMARY", d["summary"], "", "SKILLS", ", ".join(d["skills"])]
    if d["experience"]:
        out += ["", "EXPERIENCE"]
        for e in d["experience"]:
            dates = f"{e.get('start_date', '')} - {e.get('end_date') or 'Present'}"
            out.append(f"{e['title']}, {e['company']} ({dates})")
            out += [f"- {b}" for b in e["bullets"]]
    if d["education"]:
        out += ["", "EDUCATION"]
        for e in d["education"]:
            years = f"{e.get('start_year', '')} - {e.get('end_year') or ''}".strip(" -")
            field = f" in {e['field_of_study']}" if e.get("field_of_study") else ""
            out.append(f"{e['degree']}{field}, {e['institution']} ({years})")
    return "\n".join(out)


def render_cover_letter(d: dict) -> str:
    return "\n\n".join([
        d["name"] + "\n" + _line(d.get("email"), d.get("phone")),
        d["salutation"], *d["paragraphs"], d["closing"] + "\n" + d["name"],
    ])


def render_answers(items: list[dict]) -> str:
    blocks = []
    for item in items:
        answer = item["answer"] or "(Needs your own answer: " + (item.get("reason") or "not enough information") + ")"
        blocks.append(f"Q{item['index'] + 1}: {item['question']}\nA: {answer}")
    return "\n\n".join(blocks)