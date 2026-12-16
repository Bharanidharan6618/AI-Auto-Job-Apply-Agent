from app.services.job_normalizer import normalize_posting
from app.tools.job_sources.base import FetchResult, JobSource

# Fake jobs for development: includes a duplicate and an irrelevant job on purpose
_JOBS = [
    ("m-1", "AI Engineer", "Acme Technologies Pvt Ltd", "Chennai, India",
     "<p>Build LLM apps. Requires 2-4 years of experience with Python and FastAPI.</p>"),
    ("m-2", "AI Engineer (m/f/d)", "ACME Technologies Private Limited", "Chennai",
     "Same job posted a second time under another id."),
    ("m-3", "Junior AI Engineer", "Beta Labs", "Remote",
     "<ul><li>Fresher friendly</li><li>Python, NLP</li></ul>"),
    ("m-4", "Python Developer", "Gamma Soft", "Bengaluru, India",
     "Minimum 3 years of experience in Django and REST APIs."),
    ("m-5", "Senior Python Backend Engineer", "Delta Corp", "Hyderabad, India",
     "At least 6 years experience with microservices."),
    ("m-6", "Head Chef", "Spice Route", "Chennai", "Cook food."),
    ("m-7", "Machine Learning Engineer", "Epsilon AI", "Pune, India",
     "1+ years of experience with PyTorch."),
]


class MockJobSource(JobSource):
    name = "mock"

    async def fetch(self, client, roles, location, limit) -> FetchResult:
        result = FetchResult()
        for ext_id, title, company, place, description in _JOBS:
            posting = normalize_posting(
                source=self.name, external_id=ext_id, title=title, company=company,
                location=place, description=description,
                url=f"https://example.com/jobs/{ext_id}", posted_at="2026-12-01T10:00:00Z",
            )
            if posting:
                result.postings.append(posting)
        return result