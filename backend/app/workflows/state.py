"""The shared state that every agent reads and writes, plus workflow constants."""
import hashlib
import json
import operator
from datetime import timedelta
from typing import Annotated, Any, TypedDict

MAX_RETRIES = 2
APPROVAL_TTL = timedelta(hours=24)  # an approval is only valid for a fresh preview

# Temporary problems worth retrying. Quota errors are NOT here: retrying would
# only burn more of the free quota.
RETRYABLE = {
    "llm_unavailable", "llm_unreachable", "llm_timeout", "llm_empty_response",
    "llm_invalid_response", "llm_truncated", "unsupported_claims",
    "version_conflict", "sources_unavailable",
    "navigation_failed", "navigation_timeout", "browser_timeout", "browser_crashed",
}

WORKER_AGENTS = (
    "resume_agent", "job_search_agent", "job_analysis_agent", "job_matching_agent",
    "application_preparation_agent", "browser_prepare", "tracking_prepare",
    "browser_submit", "tracking_finalize",
)


class WorkflowState(TypedDict, total=False):
    # identity
    run_id: str
    user_id: int
    resume_id: int | None
    params: dict[str, Any]
    # control (the manager owns these)
    phase: str                      # "prepare" or "submit"
    status: str                     # running | awaiting_approval | completed | failed | expired
    outcome: str | None
    next: str
    last_result: dict | None
    retries: dict[str, int]
    selection: dict | None
    error: dict | None
    # lists that grow: each agent adds its own entries
    completed: Annotated[list[str], operator.add]
    steps: Annotated[list[dict], operator.add]
    # agent outputs (small summaries and ids, never full texts)
    resume_summary: dict
    discovery: dict
    analysis: dict
    matches: list[dict]
    selected_job_id: int | None
    documents: dict[str, int]
    application_id: int | None
    form_plan: dict | None
    preview_image: dict | None
    plan_hash: str | None
    prepared_at: str | None
    approval: dict | None
    approval_check: dict | None
    submission: dict | None
    result: dict | None


def hash_plan(plan: dict) -> str:
    text = json.dumps(plan, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()