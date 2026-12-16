from app.services.job_normalizer import normalize_posting
from app.tools.job_sources.base import FetchResult, JobSource, SourceError
from app.tools.job_sources.http import get_json

URL = "https://www.arbeitnow.com/api/job-board-api"


class ArbeitnowSource(JobSource):
    """Arbeitnow's free public API (no key). Europe-focused, with remote jobs.
    The API cannot filter by keyword, so we fetch one page and filter later."""

    name = "arbeitnow"

    async def fetch(self, client, roles, location, limit) -> FetchResult:
        result = FetchResult()
        try:
            data = await get_json(client, self.name, URL, {"page": 1})
        except SourceError as exc:
            result.error = exc
            return result
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            result.error = SourceError(self.name, "Unexpected response format.", "failed")
            return result

        for item in items:
            if not isinstance(item, dict):
                continue
            place = item.get("location") or ""
            if item.get("remote") and "remote" not in place.lower():
                place = f"{place} (Remote)".strip()
            posting = normalize_posting(
                source=self.name,
                external_id=item.get("slug"),
                title=item.get("title"),
                company=item.get("company_name"),
                location=place,
                description=item.get("description"),
                url=item.get("url"),
                posted_at=item.get("created_at"),
            )
            if posting:
                result.postings.append(posting)
        return result