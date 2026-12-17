"""Job Search Agent: collects new jobs from the permitted sources (Step 10).
Deterministic. If some sources fail but stored jobs exist, the workflow continues."""
import asyncio

from sqlalchemy import func, select

from app.core.exceptions import AppError
from app.models import Job
from app.services import job_discovery


def job_search_agent(deps, state):
    p = state.get("params") or {}
    report = asyncio.run(job_discovery.discover_jobs(
        deps.db, source_names=p.get("sources"), roles=p.get("roles"),
        location=p.get("location"), limit=p.get("limit_per_source", 20),
    ))
    usable = {"ok", "skipped_recent"}
    failed = [s for s in report.sources if s.status not in usable]
    stored = deps.db.scalar(select(func.count()).select_from(Job))
    if failed and len(failed) == len(report.sources) and not stored:
        raise AppError(502, "sources_unavailable",
                       "No job source could be reached and there are no stored jobs yet.")
    summary = {
        "new": report.new, "updated": report.updated, "duplicates": report.duplicates,
        "irrelevant": report.irrelevant,
        "sources": {s.source: s.status for s in report.sources},
    }
    return {"discovery": summary,
            "_detail": f"{report.new} new jobs; " + ", ".join(f"{k}={v}" for k, v in summary["sources"].items())}