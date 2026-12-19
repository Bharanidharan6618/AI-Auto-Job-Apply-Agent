"""The life of an application: which status can follow which.

System statuses (draft, awaiting_approval, approved, failed) are set only by the
workflow. The user can only move an application forward by recording facts:
'I applied', 'they invited me to interview', 'they rejected me', 'I withdrew'."""
from app.models.application import ApplicationStatus as S

USER_TRANSITIONS: dict[S, set[S]] = {
    S.draft: {S.submitted, S.withdrawn},
    S.awaiting_approval: {S.submitted, S.withdrawn},  # applying elsewhere cancels the pending approval
    S.approved: {S.submitted, S.withdrawn},           # e.g. a dry run, or a send that was not confirmed
    S.failed: {S.submitted, S.withdrawn},
    S.submitted: {S.interview, S.offer, S.rejected, S.withdrawn},
    S.interview: {S.offer, S.rejected, S.withdrawn},
    S.offer: {S.rejected, S.withdrawn},               # rescinded, or you declined
    S.rejected: set(),
    S.withdrawn: set(),
}

SUBMITTED_STATES = {S.submitted, S.interview, S.offer, S.rejected}  # the employer has it
REPLY_STATES = {S.interview, S.offer, S.rejected}                    # the employer answered
FINAL_STATES = {S.rejected, S.withdrawn}
PENDING_STATES = {S.draft, S.awaiting_approval, S.approved, S.failed}  # not (yet) with the employer


def can_transition(old: S, new: S) -> bool:
    return new in USER_TRANSITIONS.get(old, set())


def allowed_next(status: S) -> list[str]:
    order = [S.submitted, S.interview, S.offer, S.rejected, S.withdrawn]
    return [s.value for s in order if s in USER_TRANSITIONS.get(status, set())]