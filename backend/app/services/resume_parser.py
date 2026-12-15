"""Rule-based resume parsing. No AI is used and nothing is invented:
if something cannot be found, it is left empty and a warning is added."""
import re

from app.schemas.resume import EducationEntry, ExperienceEntry, ParsedResume

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"\+?\d[\d\s().-]{8,16}\d")
YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20\d\d)(?!\d)")

MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}"
DATE = rf"(?:{MONTH}|\d{{1,2}}/\d{{4}}|\d{{4}})"
DATE_RANGE_RE = re.compile(
    rf"({DATE})\s*(?:-|–|—|to)\s*({DATE}|Present|Current|Now|Till date)", re.IGNORECASE
)

SECTION_HEADINGS = {
    "education": ["education", "academic background", "academics", "qualifications"],
    "experience": [
        "experience", "work experience", "professional experience",
        "employment history", "employment", "internships", "internship experience",
    ],
    "skills": ["skills", "technical skills", "key skills", "core competencies", "technologies"],
    "projects": ["projects", "personal projects", "academic projects"],
    "other": [
        "summary", "profile", "objective", "career objective", "certifications",
        "achievements", "awards", "languages", "interests", "references", "declaration",
    ],
}
HEADING_LOOKUP = {h: s for s, names in SECTION_HEADINGS.items() for h in names}

NOT_A_NAME = {
    "resume", "curriculum", "vitae", "cv", "developer", "engineer", "intern",
    "analyst", "scientist", "student", "fresher", "profile", "summary", "objective",
}

DEGREE_SHORT = re.compile(
    r"(?<![A-Za-z])(?:B\.?\s?Tech|M\.?\s?Tech|B\.?E|M\.?E|B\.?Sc|M\.?Sc|BCA|MCA"
    r"|B\.?Com|MBA|Ph\.?D|B\.?S|M\.?S)\.?(?![A-Za-z])"
)
DEGREE_LONG = re.compile(
    r"(?<![A-Za-z])(?:bachelor|master|diploma|doctorate|associate degree)s?(?![A-Za-z])",
    re.IGNORECASE,
)
INSTITUTION_RE = re.compile(
    r"(?<![A-Za-z])(university|college|institute|school|academy|IIT|NIT)(?![A-Za-z])",
    re.IGNORECASE,
)

SKILL_VOCAB: dict[str, list[str]] = {
    "python": [], "java": [], "javascript": ["js"], "typescript": [], "c++": [],
    "c#": [], "sql": [], "mysql": [], "postgresql": ["postgres"], "mongodb": [],
    "sqlite": [], "redis": [], "html": ["html5"], "css": ["css3"], "react": ["react.js", "reactjs"],
    "node.js": ["nodejs", "node js"], "fastapi": [], "flask": [], "django": [],
    "rest api": ["rest apis", "restful api", "restful apis"], "graphql": [],
    "git": [], "github": [], "github actions": [], "docker": [], "kubernetes": [],
    "aws": [], "azure": [], "gcp": ["google cloud"], "linux": [], "bash": [],
    "pandas": [], "numpy": [], "scikit-learn": ["sklearn", "scikit learn"],
    "tensorflow": [], "pytorch": [], "keras": [], "opencv": [], "spacy": [],
    "nltk": [], "hugging face": ["huggingface"], "transformers": [],
    "langchain": [], "langgraph": [], "llm": ["llms", "large language model", "large language models"],
    "rag": [], "openai": [], "gemini": [], "prompt engineering": [],
    "machine learning": [], "deep learning": [], "nlp": ["natural language processing"],
    "computer vision": [], "generative ai": ["gen ai", "genai"], "data analysis": [],
    "data visualization": [], "matplotlib": [], "seaborn": [], "power bi": [],
    "tableau": [], "excel": [], "sqlalchemy": [], "pydantic": [], "pytest": [],
    "playwright": [], "selenium": [], "beautifulsoup": [], "faiss": [],
    "sentence transformers": [], "vector database": ["vector databases"],
    "ci/cd": ["cicd"], "jwt": [], "postman": [], "streamlit": [], "jupyter": [],
    "mlops": [], "fine-tuning": ["fine tuning"], "agile": [], "scrum": [],
    "airflow": [], "spark": ["pyspark"], "xgboost": [], "statistics": [],
}


def _skill_patterns() -> list[tuple[str, re.Pattern]]:
    patterns = []
    for canonical, aliases in SKILL_VOCAB.items():
        for term in [canonical, *aliases]:
            regex = r"(?<![A-Za-z0-9+#])" + re.escape(term) + r"(?![A-Za-z0-9+#])"
            patterns.append((canonical, re.compile(regex, re.IGNORECASE)))
    return patterns


_SKILL_PATTERNS = _skill_patterns()


def extract_email(text: str) -> str | None:
    match = EMAIL_RE.search(text)
    return match.group(0).lower() if match else None


def extract_phone(text: str) -> str | None:
    for match in PHONE_RE.finditer(text):
        if 10 <= sum(c.isdigit() for c in match.group(0)) <= 13:
            return " ".join(match.group(0).split())
    return None


def extract_name(lines: list[str]) -> str | None:
    """Guess the name from the first lines. Returns None when unsure."""
    for line in lines[:8]:
        line = line.strip()
        if not line or "@" in line or any(c.isdigit() for c in line):
            continue
        words = line.split()
        if not 2 <= len(words) <= 4 or len(line) > 50:
            continue
        if any(w.lower().strip(".,") in NOT_A_NAME for w in words):
            continue
        if line.lower() in HEADING_LOOKUP:
            continue
        if all(re.fullmatch(r"[A-Za-z][A-Za-z.'\-]*", w) for w in words):
            return line.title() if line.isupper() else line
    return None


def extract_skills(text: str) -> list[str]:
    return sorted({name for name, pattern in _SKILL_PATTERNS if pattern.search(text)})


def split_sections(lines: list[str]) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {"header": []}
    current = "header"
    for line in lines:
        key = line.strip().rstrip(":").lower()
        if key in HEADING_LOOKUP:
            current = HEADING_LOOKUP[key]
            sections.setdefault(current, [])
        else:
            sections[current].append(line.strip())
    return sections


def parse_education(lines: list[str]) -> list[EducationEntry]:
    entries = []
    for i, line in enumerate(lines):
        if not (DEGREE_SHORT.search(line) or DEGREE_LONG.search(line)):
            continue
        nearby = lines[max(0, i - 1): i + 2]
        institution = next((l for l in nearby if INSTITUTION_RE.search(l)), None)
        years = sorted({int(y) for l in nearby for y in YEAR_RE.findall(l)})
        entries.append(
            EducationEntry(degree_line=line[:200], institution_line=institution, years=years)
        )
    return entries


def _is_bullet(line: str) -> bool:
    return line.lstrip().startswith(("-", "•", "*", "▪", "·"))


def parse_experience(lines: list[str]) -> list[ExperienceEntry]:
    hits = [(i, DATE_RANGE_RE.search(l)) for i, l in enumerate(lines)]
    hits = [(i, m) for i, m in hits if m]

    def pre_header(i: int, previous: int) -> int | None:
        j = i - 1
        if j > previous and lines[j] and not _is_bullet(lines[j]) and len(lines[j]) <= 80:
            return j
        return None

    entries = []
    for k, (i, match) in enumerate(hits):
        previous = hits[k - 1][0] if k > 0 else -1
        start_header = pre_header(i, previous)
        if k + 1 < len(hits):
            nxt = hits[k + 1][0]
            end = nxt - 1 if pre_header(nxt, i) is not None else nxt
        else:
            end = len(lines)

        remainder = DATE_RANGE_RE.sub("", lines[i]).strip(" |,-–—()")
        collected = []
        if start_header is not None:
            collected.append(lines[start_header])
        if len(remainder) >= 3:
            collected.append(remainder)
        collected += [l for l in lines[i + 1:end] if l][:6]
        entries.append(
            ExperienceEntry(
                date_range=match.group(0), start=match.group(1), end=match.group(2),
                lines=[l[:300] for l in collected],
            )
        )
    return entries


def parse_resume(text: str) -> ParsedResume:
    lines = [l.strip() for l in text.splitlines()]
    sections = split_sections(lines)
    parsed = ParsedResume(
        name=extract_name([l for l in lines if l]),
        email=extract_email(text),
        phone=extract_phone(text),
        skills=extract_skills(text),
        education=parse_education(sections.get("education", [])),
        experience=parse_experience(sections.get("experience", [])),
        sections_found=sorted(k for k in sections if k not in ("header", "other") and sections[k]),
    )
    for label, value in (
        ("name", parsed.name), ("email", parsed.email), ("phone", parsed.phone),
        ("skills", parsed.skills), ("education", parsed.education),
        ("experience", parsed.experience),
    ):
        if not value:
            parsed.warnings.append(f"No {label} could be detected.")
    return parsed