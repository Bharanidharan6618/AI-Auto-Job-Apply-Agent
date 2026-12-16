import asyncio

import httpx

from app.tools.job_sources.adzuna import AdzunaSource
from app.tools.job_sources.arbeitnow import ArbeitnowSource

ADZUNA_OK = {"results": [{
    "id": "123", "title": "Python <strong>Developer</strong>",
    "company": {"display_name": "Acme"}, "location": {"display_name": "Chennai, Tamil Nadu"},
    "description": "Needs 2+ years of experience...", "created": "2026-12-01T10:00:00Z",
    "redirect_url": "https://www.adzuna.in/land/ad/123",
}]}
ARBEITNOW_OK = {"data": [{
    "slug": "ai-engineer-berlin-1", "company_name": "Beta GmbH", "title": "AI Engineer (m/f/d)",
    "description": "<p>Build things</p>", "remote": True, "url": "https://www.arbeitnow.com/jobs/x",
    "tags": [], "job_types": [], "location": "Berlin", "created_at": 1764583200,
}, {"slug": None, "title": "Broken job"}]}


def run(source, handler, roles=("Python Developer",)):
    async def go():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            return await source.fetch(client, list(roles), None, 10)
    return asyncio.run(go())


def adzuna():
    return AdzunaSource("id", "key", "in")


def test_adzuna_success_and_normalization():
    result = run(adzuna(), lambda r: httpx.Response(200, json=ADZUNA_OK))
    assert result.error is None and len(result.postings) == 1
    job = result.postings[0]
    assert job.title == "Python Developer" and job.min_experience_years == 2.0


def test_adzuna_not_configured_makes_no_request():
    def handler(request):
        raise AssertionError("no request expected")
    result = run(AdzunaSource(None, None), handler)
    assert result.error.status == "not_configured"


def test_adzuna_rate_limit_is_not_retried():
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(429)
    result = run(adzuna(), handler)
    assert result.error.status == "rate_limited" and len(calls) == 1


def test_adzuna_bad_credentials_hide_the_key():
    result = run(adzuna(), lambda r: httpx.Response(401))
    assert result.error.status == "failed" and "key" not in result.error.message.lower().replace("credentials", "")


def test_server_error_is_retried_then_reported(monkeypatch):
    async def no_sleep(_): pass
    monkeypatch.setattr("app.tools.job_sources.http.asyncio.sleep", no_sleep)
    calls = []
    def handler(request):
        calls.append(1)
        return httpx.Response(503)
    result = run(adzuna(), handler)
    assert result.error.status == "failed" and len(calls) == 3


def test_timeout_is_reported(monkeypatch):
    async def no_sleep(_): pass
    monkeypatch.setattr("app.tools.job_sources.http.asyncio.sleep", no_sleep)
    def handler(request):
        raise httpx.ReadTimeout("slow")
    assert run(adzuna(), handler).error.status == "timeout"


def test_invalid_json_and_unexpected_shape():
    assert run(adzuna(), lambda r: httpx.Response(200, text="<html>")).error.status == "failed"
    assert run(adzuna(), lambda r: httpx.Response(200, json=["x"])).error.status == "failed"


def test_partial_results_kept_when_a_later_role_fails():
    state = {"n": 0}
    def handler(request):
        state["n"] += 1
        return httpx.Response(200, json=ADZUNA_OK) if state["n"] == 1 else httpx.Response(429)
    result = run(adzuna(), handler, roles=("AI Engineer", "Python Developer"))
    assert len(result.postings) == 1 and result.error.status == "rate_limited"


def test_arbeitnow_parsing_skips_broken_items():
    result = run(ArbeitnowSource(), lambda r: httpx.Response(200, json=ARBEITNOW_OK))
    assert len(result.postings) == 1
    job = result.postings[0]
    assert job.location == "Berlin (Remote)" and job.posted_at is not None