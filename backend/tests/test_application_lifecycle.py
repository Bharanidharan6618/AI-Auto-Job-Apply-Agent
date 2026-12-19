import pytest

from app.models.application import ApplicationStatus as S
from app.services import application_lifecycle as lc

USER_SETTABLE = [S.submitted, S.interview, S.offer, S.rejected, S.withdrawn]

EXPECTED = {
    S.draft: {S.submitted, S.withdrawn},
    S.awaiting_approval: {S.submitted, S.withdrawn},
    S.approved: {S.submitted, S.withdrawn},
    S.failed: {S.submitted, S.withdrawn},
    S.submitted: {S.interview, S.offer, S.rejected, S.withdrawn},
    S.interview: {S.offer, S.rejected, S.withdrawn},
    S.offer: {S.rejected, S.withdrawn},
    S.rejected: set(),
    S.withdrawn: set(),
}


@pytest.mark.parametrize("old", list(S))
@pytest.mark.parametrize("new", list(S))
def test_every_status_pair_is_decided_explicitly(old, new):
    assert lc.can_transition(old, new) == (new in EXPECTED[old])


def test_all_nine_statuses_are_covered():
    assert set(EXPECTED) == set(S) and len(S) == 9


def test_users_can_never_set_system_statuses():
    reachable = set().union(*lc.USER_TRANSITIONS.values())
    assert reachable <= set(USER_SETTABLE)
    assert not reachable & {S.draft, S.awaiting_approval, S.approved, S.failed}


def test_closed_statuses_have_no_way_out():
    for status in lc.FINAL_STATES:
        assert lc.allowed_next(status) == []


def test_every_status_belongs_to_a_stage_of_the_lifecycle():
    stages = lc.PENDING_STATES | lc.SUBMITTED_STATES | {S.withdrawn}
    assert stages == set(S)
    assert lc.REPLY_STATES <= lc.SUBMITTED_STATES


def test_allowed_next_lists_are_ordered_and_readable():
    assert lc.allowed_next(S.submitted) == ["interview", "offer", "rejected", "withdrawn"]
    assert lc.allowed_next(S.draft) == ["submitted", "withdrawn"]