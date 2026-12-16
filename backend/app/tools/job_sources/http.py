import asyncio
import logging
from typing import Any

import httpx

from app.tools.job_sources.base import SourceError

logger = logging.getLogger(__name__)


async def get_json(
    client: httpx.AsyncClient,
    source: str,
    url: str,
    params: dict | None = None,
    retries: int = 2,
    backoff: float = 0.5,
) -> Any:
    """GET with timeouts, limited retries and safe errors.

    Never logs or raises the URL: some APIs need the key in the URL.
    """
    delay = backoff
    for attempt in range(retries + 1):
        last_try = attempt == retries
        try:
            response = await client.get(url, params=params)
        except httpx.TimeoutException:
            if last_try:
                raise SourceError(source, "The source timed out.", "timeout")
        except httpx.HTTPError as exc:
            logger.warning("%s network error (%s)", source, type(exc).__name__)
            if last_try:
                raise SourceError(source, "Could not reach the source.", "failed")
        else:
            code = response.status_code
            if code == 429:  # do not hammer a source that asked us to slow down
                raise SourceError(source, "Rate limit reached. Try again later.", "rate_limited")
            if code in (401, 403):
                raise SourceError(source, "Access denied. Check the API credentials.", "failed")
            if code >= 500:
                if last_try:
                    raise SourceError(source, f"The source had a server error ({code}).", "failed")
            elif code >= 400:
                raise SourceError(source, f"The source rejected the request ({code}).", "failed")
            else:
                try:
                    return response.json()
                except ValueError:
                    raise SourceError(source, "The source returned invalid data.", "failed")
        await asyncio.sleep(delay)
        delay *= 2
    raise SourceError(source, "The source could not be reached.", "failed")  # pragma: no cover