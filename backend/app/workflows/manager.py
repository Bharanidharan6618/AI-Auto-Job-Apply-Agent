"""The Manager Agent: decides which specialised agent runs next.
It is deterministic Python (no AI), so routing is predictable and testable."""
from typing import Callable

from app.workflows.state import MAX_RETRIES


def backoff_seconds(attempt: int) -> float:
    return min(0.5 * 2 ** (attempt - 1), 5.0)


def _finish(status: str, outcome: str, **extra) -> dict:
    return {"next": "finish", "status": status, "outcome": outcome, **extra}


def choose_job(state: dict) -> tuple[int | None, str]:
    params = state.get("params") or {}
    if params.get("job_id") is not None:
        return params["job_id"], "chosen by you"
    threshold = params.get("min_score", 50)
    for match in sorted(state.get("matches") or [], key=lambda m: -m["score"]):
        if match["score"] >= threshold:
            return match["job_id"], f"best match, score {match['score']:.0f}"
    return None, f"no job reached the minimum score of {threshold:g}"


def decide(state: dict, already_applied: Callable[[int], bool]) -> tuple[dict, float]:
    """Returns (state updates, seconds to wait before running the next agent)."""
    last = state.get("last_result")
    retries = dict(state.get("retries") or {})

    # 1. Something failed: retry it if the problem is temporary, otherwise stop
    if last and not last.get("ok"):
        agent, attempt = last["agent"], retries.get(last["agent"], 0)
        if last.get("retryable") and attempt < MAX_RETRIES:
            retries[agent] = attempt + 1
            return {"next": agent, "retries": retries, "last_result": None}, backoff_seconds(attempt + 1)
        error = {"agent": agent, "code": last.get("code"), "message": last.get("message")}
        return _finish("failed", last.get("code") or "error", error=error), 0.0

    done = set(state.get("completed") or [])
    if state.get("phase") == "submit":
        return _decide_submit(state, done), 0.0
    return _decide_prepare(state, done, already_applied), 0.0


def _decide_prepare(state, done, already_applied) -> dict:
    params = state.get("params") or {}
    if "resume_agent" not in done:
        return {"next": "resume_agent"}
    if params.get("job_id") is None and params.get("discover", True) and "job_search_agent" not in done:
        return {"next": "job_search_agent"}
    for agent in ("job_analysis_agent", "job_matching_agent"):
        if agent not in done:
            return {"next": agent}

    updates: dict = {}
    if not state.get("selection"):  # the manager itself picks the job (no AI needed)
        job_id, reason = choose_job(state)
        if job_id is None:
            return {**_finish("completed", "no_suitable_job"), "selection": {"job_id": None, "reason": reason}}
        if already_applied(job_id):
            return {**_finish("completed", "already_applied"), "selected_job_id": job_id,
                    "selection": {"job_id": job_id, "reason": "you already applied to this job"}}
        updates = {"selection": {"job_id": job_id, "reason": reason}, "selected_job_id": job_id}

    for agent in ("application_preparation_agent", "browser_prepare", "tracking_prepare"):
        if agent not in done:
            return {**updates, "next": agent}
    if (state.get("form_plan") or {}).get("mode") == "manual":  # site not approved for automation
        return _finish("completed", "manual_required")
    return _finish("awaiting_approval", "ready_for_approval")  # the human gate

def _decide_submit(state, done) -> dict:
    check = state.get("approval_check") or {}
    if not check.get("valid"):
        expired = check.get("reason_code") == "expired"
        return _finish("expired" if expired else "awaiting_approval",
                       "approval_expired" if expired else "approval_invalid")
    if check["decision"] == "decline":
        if "tracking_finalize" not in done:
            return {"next": "tracking_finalize"}
        return _finish("completed", "declined")
    for agent in ("browser_submit", "tracking_finalize"):
        if agent not in done:
            return {"next": agent}
    sub = state.get("submission") or {}
    if not sub.get("success"):
        return _finish("failed", sub.get("code") or "submit_failed")
    if sub.get("simulated"):
        return _finish("completed", "approved_dry_run")
    if sub.get("verified", True) is False:  # sent, but the site did not confirm it
        return _finish("completed", "submit_unverified")
    return _finish("completed", "submitted")