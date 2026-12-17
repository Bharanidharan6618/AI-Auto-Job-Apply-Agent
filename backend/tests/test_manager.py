from app.workflows.manager import backoff_seconds, choose_job, decide
from app.workflows.state import MAX_RETRIES

never = lambda job_id: False


def step(state, applied=never):
    return decide(state, applied)[0]


def base(**kw):
    state = {"phase": "prepare", "params": {}, "completed": [], "retries": {}, "last_result": None}
    state.update(kw)
    return state


def test_prepare_order_is_fixed_and_skips_search_when_a_job_is_given():
    assert step(base())["next"] == "resume_agent"
    assert step(base(completed=["resume_agent"]))["next"] == "job_search_agent"
    given = base(params={"job_id": 5}, completed=["resume_agent"])
    assert step(given)["next"] == "job_analysis_agent"
    no_discovery = base(params={"discover": False}, completed=["resume_agent"])
    assert step(no_discovery)["next"] == "job_analysis_agent"


def test_manager_picks_best_job_above_threshold():
    done = ["resume_agent", "job_search_agent", "job_analysis_agent", "job_matching_agent"]
    matches = [{"job_id": 1, "score": 40}, {"job_id": 2, "score": 72}, {"job_id": 3, "score": 65}]
    out = step(base(completed=done, matches=matches, params={"min_score": 50}))
    assert out["selected_job_id"] == 2 and out["next"] == "application_preparation_agent"


def test_no_job_above_threshold_ends_without_any_ai_step():
    done = ["resume_agent", "job_search_agent", "job_analysis_agent", "job_matching_agent"]
    out = step(base(completed=done, matches=[{"job_id": 1, "score": 40}], params={"min_score": 50}))
    assert (out["next"], out["status"], out["outcome"]) == ("finish", "completed", "no_suitable_job")


def test_already_applied_job_is_skipped_before_any_ai_step():
    done = ["resume_agent", "job_analysis_agent", "job_matching_agent"]
    out = step(base(completed=done, params={"job_id": 9, "discover": False}), applied=lambda j: j == 9)
    assert out["outcome"] == "already_applied" and out["next"] == "finish"


def test_explicit_job_ignores_min_score():
    assert choose_job({"params": {"job_id": 7, "min_score": 99}, "matches": []})[0] == 7


def test_after_preparation_the_manager_stops_at_the_human_gate():
    done = ["resume_agent", "job_search_agent", "job_analysis_agent", "job_matching_agent",
            "application_preparation_agent", "browser_prepare", "tracking_prepare"]
    state = base(completed=done, selection={"job_id": 1}, selected_job_id=1)
    out = step(state)
    assert (out["next"], out["status"], out["outcome"]) == ("finish", "awaiting_approval", "ready_for_approval")
    assert "browser_submit" not in str(out)


def test_temporary_failure_is_retried_with_backoff_then_gives_up():
    failed = lambda attempt: base(last_result={"agent": "application_preparation_agent", "ok": False,
                                               "code": "llm_unavailable", "retryable": True},
                                  retries={"application_preparation_agent": attempt})
    out, wait = decide(failed(0), never)
    assert out["next"] == "application_preparation_agent" and out["retries"]["application_preparation_agent"] == 1
    assert wait == backoff_seconds(1) and out["last_result"] is None
    out, _ = decide(failed(MAX_RETRIES), never)
    assert (out["next"], out["status"], out["outcome"]) == ("finish", "failed", "llm_unavailable")


def test_permanent_failure_is_never_retried():
    state = base(last_result={"agent": "job_matching_agent", "ok": False, "code": "embedding_unavailable",
                              "message": "x", "retryable": False})
    out, wait = decide(state, never)
    assert out["status"] == "failed" and wait == 0 and out["error"]["agent"] == "job_matching_agent"


def test_backoff_grows_and_is_capped():
    assert [backoff_seconds(n) for n in (1, 2, 3, 10)] == [0.5, 1.0, 2.0, 5.0]


def test_submit_phase_requires_a_valid_approval_check():
    assert step(base(phase="submit"))["outcome"] == "approval_invalid"
    invalid = base(phase="submit", approval_check={"valid": False, "reason_code": "plan_changed"})
    out = step(invalid)
    assert (out["status"], out["outcome"]) == ("awaiting_approval", "approval_invalid")
    expired = base(phase="submit", approval_check={"valid": False, "reason_code": "expired"})
    assert step(expired)["status"] == "expired"


def test_submit_phase_routes_approve_and_decline():
    approve = base(phase="submit", approval_check={"valid": True, "decision": "approve"})
    assert step(approve)["next"] == "browser_submit"
    assert step({**approve, "completed": ["browser_submit"]})["next"] == "tracking_finalize"
    finished = {**approve, "completed": ["browser_submit", "tracking_finalize"],
                "submission": {"success": True, "simulated": True}}
    assert step(finished)["outcome"] == "approved_dry_run"
    assert step({**finished, "submission": {"success": True, "simulated": False}})["outcome"] == "submitted"
    assert step({**finished, "submission": {"success": False}})["status"] == "failed"

    decline = base(phase="submit", approval_check={"valid": True, "decision": "decline"})
    assert step(decline)["next"] == "tracking_finalize"
    assert step({**decline, "completed": ["tracking_finalize"]})["outcome"] == "declined"
    assert "browser_submit" not in str([step(decline), step({**decline, "completed": ["tracking_finalize"]})])