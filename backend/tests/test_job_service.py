import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.models import Job
from app.services import job_discovery, job_service
from app.services.job_normalizer import normalize_posting


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def posting(ext_id, title="AI Engineer", company="Acme Pvt Ltd", location="Chennai", source="s"):
    return normalize_posting(
        source=source, external_id=ext_id, title=title, company=company, location=location,
        description="Needs 2 years of experience", url=f"https://example.com/{ext_id}",
        posted_at="2026-12-01T00:00:00Z",
    )


def test_duplicates_are_detected(db):
    batch = [posting("1"), posting("1"), posting("2", company="ACME Private Limited"),
             posting("3", title="Python Developer")]
    result = job_service.save_postings(db, batch)
    assert (result.new, result.duplicates) == (2, 2)

    again = job_service.save_postings(db, [posting("1"), posting("9", source="other")])
    assert again.new == 0 and again.duplicates == 1  # "9" duplicates job 1 by content
    assert db.query(Job).count() == 2


def test_changed_job_is_updated_not_duplicated(db):
    job_service.save_postings(db, [posting("1")])
    changed = normalize_posting(
        source="s", external_id="1", title="AI Engineer", company="Acme Pvt Ltd",
        location="Chennai", description="New text, 3 years of experience",
        url="https://example.com/1", posted_at="2026-12-01T00:00:00Z",
    )
    result = job_service.save_postings(db, [changed])
    assert result.updated == 1 and db.query(Job).count() == 1


def test_search_filters(db):
    job_service.save_postings(db, [
        posting("1"),
        posting("2", title="Python Developer", company="Beta", location="Berlin (Remote)"),
    ])
    search = lambda **kw: job_service.search_jobs(db, job_service.JobFilters(**kw), 1, 20)
    assert search(q="python")[0] == 1
    assert search(remote=True)[0] == 1
    assert search(location="chennai")[0] == 1
    assert search(max_experience_years=1)[0] == 0
    assert search(q="100%")[0] == 0  # wildcard characters are escaped


def test_discovery_with_mock_source(db, monkeypatch):
    monkeypatch.setattr(job_discovery.settings, "environment", "development", raising=False)
    job_discovery.reset_cooldowns()
    run = lambda: asyncio.run(job_discovery.discover_jobs(
        db, source_names=["mock"], roles=None, location=None, limit=10))
    first = run()
    assert first.sources[0].status == "ok"
    assert first.new == 5 and first.duplicates == 1 and first.irrelevant == 1
    second = run()
    assert second.new == 0


def test_unknown_source_is_rejected(db):
    from app.core.exceptions import AppError
    with pytest.raises(AppError):
        asyncio.run(job_discovery.discover_jobs(
            db, source_names=["linkedin"], roles=None, location=None, limit=10))