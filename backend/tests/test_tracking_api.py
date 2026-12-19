import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.routes import analytics, auth, tracking
from app.core.exceptions import AppError
from app.database.base import Base
from app.database.session import get_db
from app.models import Job


@pytest.fixture()
def api():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    for router in (auth.router, tracking.saved_router, tracking.router, analytics.router):
        app.include_router(router)

    @app.exception_handler(AppError)
    async def handler(request: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content={"detail": {"code": exc.code, "message": exc.message}})

    def override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override
    with Session(engine) as session:
        for n in (1, 2, 3):
            session.add(Job(source="s", external_id=str(n), dedup_hash=f"h{n}", title=f"AI Engineer {n}",
                            company=f"Company {n}", location="Chennai", url=f"https://example.com/{n}", description="d"))
        session.commit()
    return TestClient(app)


def login(client, email):
    client.post("/auth/register", json={"email": email, "full_name": "Test User", "password": "Practice123"})
    token = client.post("/auth/login", data={"username": email, "password": "Practice123"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


ENDPOINTS = [
    ("PUT", "/saved-jobs/1", {"note": "x"}), ("GET", "/saved-jobs", None), ("DELETE", "/saved-jobs/1", None),
    ("GET", "/applications", None), ("GET", "/applications/pending-approvals", None),
    ("POST", "/applications", {"job_id": 1}), ("GET", "/applications/1", None),
    ("POST", "/applications/1/mark-submitted", {}), ("POST", "/applications/1/status", {"status": "interview"}),
    ("POST", "/applications/1/notes", {"note": "x"}), ("GET", "/analytics/summary", None),
    ("GET", "/analytics/timeline", None), ("GET", "/analytics/breakdown", None),
]


@pytest.mark.parametrize("method,path,body", ENDPOINTS)
def test_every_endpoint_requires_login(api, method, path, body):
    assert api.request(method, path, json=body).status_code == 401


def test_a_complete_job_search_over_http(api):
    h = login(api, "a@example.com")
    first = api.put("/saved-jobs/1", json={"note": "dream job"}, headers=h)
    again = api.put("/saved-jobs/1", json={"note": "still great"}, headers=h)
    assert (first.status_code, again.status_code) == (201, 200) and again.json()["note"] == "still great"
    assert api.get("/saved-jobs", headers=h).json()["total"] == 1

    created = api.post("/applications", json={"job_id": 1, "note": "going to apply"}, headers=h)
    assert created.status_code == 201 and created.json()["status"] == "draft"
    application_id = created.json()["id"]
    assert api.get("/saved-jobs", headers=h).json()["items"][0]["application_status"] == "draft"
    duplicate = api.post("/applications", json={"job_id": 1}, headers=h)
    assert duplicate.status_code == 409 and duplicate.json()["detail"]["code"] == "application_exists"
    assert api.get("/applications/pending-approvals", headers=h).json() == []  # not mistaken for an application id

    refused = api.post(f"/applications/{application_id}/status", json={"status": "interview"}, headers=h)
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "invalid_transition"
    done = api.post(f"/applications/{application_id}/mark-submitted", json={"note": "via their site"}, headers=h).json()
    assert done["status"] == "submitted" and done["allowed_next_statuses"] == ["interview", "offer", "rejected", "withdrawn"]
    interview = api.post(f"/applications/{application_id}/status", json={"status": "interview"}, headers=h).json()
    assert interview["status"] == "interview" and interview["responded_at"]
    note = api.post(f"/applications/{application_id}/notes", json={"note": "phone screen Friday"}, headers=h)
    assert note.status_code == 201 and note.json()["actor"] == "user"

    detail = api.get(f"/applications/{application_id}", headers=h).json()
    assert [l["event"] for l in detail["logs"]] == ["created", "status_submitted", "status_interview", "note"]
    history = api.get("/applications", params={"status": ["interview", "offer"], "q": "company 1"}, headers=h).json()
    assert history["total"] == 1 and history["items"][0]["job"]["company"] == "Company 1"

    summary = api.get("/analytics/summary", headers=h).json()
    assert summary["funnel"]["applied"] == 1 and summary["funnel"]["interviews"] == 1
    assert summary["rates"]["interview_rate"] == 1.0 and summary["funnel"]["saved_jobs"] == 1
    assert api.get("/analytics/timeline", params={"weeks": 4}, headers=h).json()["weeks"] == 4
    rows = api.get("/analytics/breakdown", params={"dimension": "company"}, headers=h).json()["rows"]
    assert rows == [{"label": "Company 1", "applications": 1, "applied": 1, "responded": 1}]


def test_users_cannot_see_or_change_each_others_records(api):
    a, b = login(api, "a@example.com"), login(api, "b@example.com")
    api.put("/saved-jobs/1", json={}, headers=a)
    application_id = api.post("/applications", json={"job_id": 1, "status": "submitted"}, headers=a).json()["id"]

    assert api.get(f"/applications/{application_id}", headers=b).status_code == 404
    assert api.post(f"/applications/{application_id}/status", json={"status": "rejected"}, headers=b).status_code == 404
    assert api.post(f"/applications/{application_id}/notes", json={"note": "hi"}, headers=b).status_code == 404
    assert api.post(f"/applications/{application_id}/mark-submitted", json={}, headers=b).status_code == 404
    assert api.get("/applications", headers=b).json()["total"] == 0
    assert api.get("/saved-jobs", headers=b).json()["total"] == 0
    assert api.delete("/saved-jobs/1", headers=b).status_code == 404
    assert api.get("/analytics/summary", headers=b).json()["funnel"]["total_applications"] == 0
    assert api.get("/analytics/breakdown", params={"dimension": "source"}, headers=b).json()["rows"] == []

    mine = api.get(f"/applications/{application_id}", headers=a).json()
    assert mine["status"] == "submitted"  # untouched by user B's attempts
    assert api.post("/applications", json={"job_id": 1}, headers=b).status_code == 201  # B may track the same job


def test_bad_input_is_rejected_with_clear_errors(api):
    h = login(api, "a@example.com")
    application_id = api.post("/applications", json={"job_id": 1, "status": "submitted"}, headers=h).json()["id"]
    for path, body in [(f"/applications/{application_id}/status", {"status": "approved"}),   # system status
                       (f"/applications/{application_id}/status", {"status": "draft"}),
                       (f"/applications/{application_id}/notes", {"note": "   "}),
                       ("/applications", {"job_id": 1, "status": "offer"})]:
        assert api.post(path, json=body, headers=h).status_code == 422, (path, body)
    assert api.get("/applications", params={"page_size": 500}, headers=h).status_code == 422
    assert api.get("/applications", params={"status": "bogus"}, headers=h).status_code == 422
    assert api.get("/analytics/breakdown", params={"dimension": "bogus"}, headers=h).status_code == 422
    assert api.post("/applications", json={"job_id": 999}, headers=h).status_code == 404
    assert api.post(f"/applications/{application_id}/status",
                    json={"status": "interview", "occurred_at": "2999-01-01T00:00:00Z"}, headers=h).status_code == 422