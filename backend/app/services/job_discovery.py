import asyncio
import logging
import time

import httpx
from starlette.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.constants import TARGET_ROLES
from app.core.exceptions import AppError
from app.schemas.job import DiscoveryResponse, SourceReport
from app.services import job_service
from app.services.job_relevance import is_relevant
from app.tools.job_sources.base import FetchResult, SourceError
from app.tools.job_sources.registry import build_sources

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 15 * 60
# Remembers recent fetches (in memory, per server process) to protect free quotas
_last_fetch: dict[tuple, float] = {}


def reset_cooldowns() -> None:
    _last_fetch.clear()


def _build_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.job_fetch_timeout_seconds),
        headers={
            "User-Agent": "AIJobApplyAgent/0.1 (personal portfolio project)",
            "Accept": "application/json",
        },
        follow_redirects=False,
    )


async def discover_jobs(
    db,
    *,
    source_names: list[str] | None,
    roles: list[str] | None,
    location: str | None,
    limit: int,
    client: httpx.AsyncClient | None = None,
) -> DiscoveryResponse:
    available = build_sources()
    names = source_names or [n for n in available if n != "mock"]
    unknown = [n for n in names if n not in available]
    if unknown:
        raise AppError(422, "unknown_source", f"Unknown source(s): {unknown}. See GET /jobs/sources.")
    roles = roles or list(TARGET_ROLES)

    reports: dict[str, SourceReport] = {}
    to_fetch = []
    now = time.monotonic()
    for name in names:
        source = available[name]
        key = (name, tuple(sorted(roles)), (location or "").lower())
        if name != "mock" and now - _last_fetch.get(key, -COOLDOWN_SECONDS) < COOLDOWN_SECONDS:
            reports[name] = SourceReport(
                source=name, status="skipped_recent",
                message="Fetched recently; showing stored jobs. Try again in a few minutes.",
            )
        else:
            to_fetch.append((source, key))

    results: list = []
    if to_fetch:
        own_client = client is None
        client = client or _build_client()
        try:
            results = await asyncio.gather(
                *(s.fetch(client, roles, location, limit) for s, _ in to_fetch),
                return_exceptions=True,
            )
        finally:
            if own_client:
                await client.aclose()

    postings, irrelevant = [], 0
    for (source, key), outcome in zip(to_fetch, results):
        if isinstance(outcome, BaseException):
            logger.error("Source %s crashed (%s)", source.name, type(outcome).__name__)
            outcome = FetchResult(error=SourceError(source.name, "Unexpected error in this source."))
        relevant = [p for p in outcome.postings if is_relevant(p.title, p.min_experience_years, roles)]
        irrelevant += len(outcome.postings) - len(relevant)
        postings.extend(relevant)

        if outcome.error is None:
            _last_fetch[key] = time.monotonic()
            reports[source.name] = SourceReport(source=source.name, status="ok", fetched=len(outcome.postings))
        else:
            note = " Partial results were saved." if outcome.postings else ""
            reports[source.name] = SourceReport(
                source=source.name, status=outcome.error.status,
                fetched=len(outcome.postings), message=outcome.error.message + note,
            )

    saved = await run_in_threadpool(job_service.save_postings, db, postings)
    return DiscoveryResponse(
        sources=[reports[n] for n in names],
        new=saved.new, updated=saved.updated,
        duplicates=saved.duplicates, irrelevant=irrelevant,
    )