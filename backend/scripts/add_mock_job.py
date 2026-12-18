"""Adds a fake job whose application link is a page of the local mock site.
Development only.   python scripts\\add_mock_job.py [path] [port]
Examples:  python scripts\\add_mock_job.py            (the normal form)
           python scripts\\add_mock_job.py /apply-captcha"""
import sys

from sqlalchemy import select

from app.core.config import settings
from app.database.session import SessionLocal
from app.models import Job
from app.services.job_normalizer import make_dedup_hash

if settings.environment == "production":
    sys.exit("This script is for development only.")

path = sys.argv[1] if len(sys.argv) > 1 else "/apply"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
if not path.startswith("/apply"):
    sys.exit("The path must be one of the mock site's /apply... pages.")

title, company, location = f"AI Engineer (mock form {path})", "Mock Company", "Remote"
description = (
    "We are testing browser automation.\nRequirements:\n- Python, FastAPI and MySQL\n- NLP basics\n"
    "- 1+ years of experience\nNice to have:\n- Docker\n" + "We build AI products. " * 20
)
url = f"http://127.0.0.1:{port}{path}"
with SessionLocal() as db:
    job = db.scalar(select(Job).where(Job.source == "mockform", Job.external_id == path))
    if job is None:
        job = Job(source="mockform", external_id=path, title=title, company=company, location=location,
                  description=description, dedup_hash=make_dedup_hash(title, company, location + path), url=url)
        db.add(job)
    else:
        job.url = url
    db.commit()
    print(f"Job id {job.id} points to {job.url}")