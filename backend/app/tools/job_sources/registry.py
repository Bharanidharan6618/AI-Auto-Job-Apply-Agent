from app.core.config import settings
from app.core.constants import SOURCE_ATTRIBUTION
from app.schemas.job import SourceInfo
from app.tools.job_sources.adzuna import AdzunaSource
from app.tools.job_sources.arbeitnow import ArbeitnowSource
from app.tools.job_sources.base import JobSource
from app.tools.job_sources.mock import MockJobSource


def _secret(value) -> str | None:
    return value.get_secret_value() if value else None


def build_sources() -> dict[str, JobSource]:
    """All available connectors. To add a source, add one line here."""
    sources: list[JobSource] = [
        AdzunaSource(
            _secret(settings.adzuna_app_id),
            _secret(settings.adzuna_app_key),
            settings.adzuna_country,
        ),
        ArbeitnowSource(),
    ]
    if settings.environment != "production":
        sources.append(MockJobSource())
    return {s.name: s for s in sources}


def describe_sources() -> list[SourceInfo]:
    return [
        SourceInfo(
            name=s.name, configured=s.configured, requires_key=s.requires_key,
            attribution=SOURCE_ATTRIBUTION.get(s.name),
        )
        for s in build_sources().values()
    ]