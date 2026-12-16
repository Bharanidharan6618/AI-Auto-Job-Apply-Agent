import logging

import httpx

from app.services.job_normalizer import normalize_posting
from app.tools.job_sources.base import FetchResult, JobSource, SourceError
from app.tools.job_sources.http import get_json

logger = logging.getLogger(__name__)
BASE_URL = "https://api.adzuna.com/v1/api/jobs"


class AdzunaSource(JobSource):
    """Official Adzuna API. Needs a free app_id/app_key from developer.adzuna.com.
    Adzuna returns only a snippet of each description."""

    name = "adzuna"
    requires_key = True

    def __init__(self, app_id: str | None, app_key: str | None, country: str = "in"):
        self._app_id, self._app_key, self._country = app_id, app_key, country

    @property
    def configured(self) -> bool:
        return bool(self._app_id and self._app_key)

    def _map(self, item: dict):
        return normalize_posting(
            source=self.name,
            external_id=item.get("id"),
            title=item.get("title"),
            company=(item.get("company") or {}).get("display_name"),
            location=(item.get("location") or {}).get("display_name"),
            description=item.get("description"),
            url=item.get("redirect_url"),
            posted_at=item.get("created"),
        )

    async def fetch(self, client, roles, location, limit) -> FetchResult:
        if not self.configured:
            err = SourceError(self.name, "ADZUNA_APP_ID and ADZUNA_APP_KEY are not set.", "not_configured")
            return FetchResult(error=err)

        result = FetchResult()
        url = f"{BASE_URL}/{self._country}/search/1"
        for role in roles:  # one query per role, one after another
            params = {
                "app_id": self._app_id,
                "app_key": self._app_key,
                "results_per_page": min(limit, 50),
                "what": role,
            }
            if location:
                params["where"] = location
            try:
                data = await get_json(client, self.name, url, params)
            except SourceError as exc:
                result.error = exc
                break
            items = data.get("results") if isinstance(data, dict) else None
            if not isinstance(items, list):
                result.error = SourceError(self.name, "Unexpected response format.", "failed")
                break
            for item in items:
                if isinstance(item, dict):
                    posting = self._map(item)
                    if posting:
                        result.postings.append(posting)
        return result