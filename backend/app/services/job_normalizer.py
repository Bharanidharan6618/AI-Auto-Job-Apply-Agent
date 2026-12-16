"""Turns raw job data from any source into one clean, consistent format."""
import hashlib
import html
import re
from datetime import datetime, timezone
from html.parser import HTMLParser

from app.schemas.job import JobPosting

MAX_DESCRIPTION = 15_000
BLOCK_TAGS = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}
SKIP_TAGS = {"script", "style"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in SKIP_TAGS and self._skip:
            self._skip -= 1
        elif tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def clean_text(value: str | None) -> str:
    """HTML to plain text with tidy whitespace. Nothing is ever executed."""
    if not value:
        return ""
    extractor = _TextExtractor()
    try:
        extractor.feed(value)
        extractor.close()
        text = "".join(extractor.parts)
    except Exception:
        text = re.sub(r"<[^>]+>", " ", value)
    text = html.unescape(text).replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def parse_datetime(value) -> datetime | None:
    """Accepts ISO text or a Unix timestamp; returns naive UTC."""
    if value in (None, ""):
        return None
    try:
        if isinstance(value, (int, float)):
            seconds = value / 1000 if value > 1e11 else value
            parsed = datetime.fromtimestamp(seconds, tz=timezone.utc)
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    except (ValueError, OverflowError, OSError):
        return None


_EXP_PATTERNS = [
    re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)\s*\d{1,2}\s*\+?\s*(?:years?|yrs?)", re.I),
    re.compile(
        r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)(?:\s+of)?\s+"
        r"(?:(?:relevant|professional|work|hands-on|industry|proven|related)\s+)*experience",
        re.I,
    ),
    re.compile(
        r"experience\s*(?:of|:|-)?\s*(?:at least|minimum(?: of)?|min\.?)?\s*(\d{1,2})\s*\+?\s*(?:years?|yrs?)",
        re.I,
    ),
    re.compile(r"(?:minimum|at least|min\.?)\s*(?:of\s*)?(\d{1,2})\s*\+?\s*(?:years?|yrs?)", re.I),
]
_FRESHER = re.compile(r"\b(?:freshers?|fresh graduates?|no experience required)\b", re.I)


def extract_min_experience(text: str) -> float | None:
    """Minimum years of experience if the text clearly states it, else None."""
    for pattern in _EXP_PATTERNS:
        match = pattern.search(text)
        if match:
            years = float(match.group(1))
            if years <= 40:
                return years
    return 0.0 if _FRESHER.search(text) else None


_COMPANY_SUFFIX = re.compile(
    r"\b(pvt|private|ltd|limited|inc|llc|llp|gmbh|corp|corporation|co|plc|ag)\b"
)


def make_dedup_hash(title: str, company: str, location: str | None) -> str:
    """Same job from any source gives the same hash."""
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", title.lower())
    t = " ".join(re.sub(r"[^a-z0-9+#]+", " ", t).split())
    c = _COMPANY_SUFFIX.sub(" ", re.sub(r"[^a-z0-9 ]+", " ", company.lower()))
    c = " ".join(c.split())
    loc = (location or "").lower()
    place = "remote" if "remote" in loc else loc.split(",")[0].strip()
    return hashlib.sha256(f"{t}|{c}|{place}".encode()).hexdigest()


def normalize_posting(
    *, source: str, external_id, title, company, location, description, url, posted_at,
) -> JobPosting | None:
    """Build a JobPosting, or return None if the essential fields are missing."""
    external_id = str(external_id or "").strip()[:191]
    title = clean_text(title)[:255]
    url = (url or "").strip()
    if not external_id or not title or not url:
        return None
    if not url.lower().startswith(("http://", "https://")) or len(url) > 1000:
        return None
    description_text = clean_text(description)[:MAX_DESCRIPTION]
    location_text = clean_text(location)[:255] or None
    return JobPosting(
        source=source,
        external_id=external_id,
        title=title,
        company=clean_text(company)[:255] or "Not specified",
        location=location_text,
        description=description_text,
        url=url,
        posted_at=parse_datetime(posted_at),
        min_experience_years=extract_min_experience(f"{title}\n{description_text}"),
    )