"""The run automaton of part 1.3 (plus the additions of ADR 0026)."""

from __future__ import annotations

import pytest

from papaia_flow_model.states import ALLOWED, FINAL, RunState, is_allowed

S = RunState

# Part 1.3, written out edge by edge.
SPEC_EDGES = {
    (S.QUEUED, S.RUNNING),
    (S.RUNNING, S.WAITING),
    (S.WAITING, S.RUNNING),
    (S.RUNNING, S.NEEDS_REAUTH),
    (S.NEEDS_REAUTH, S.RUNNING),
    (S.NEEDS_REAUTH, S.CANCELLED),
    (S.RUNNING, S.NEEDS_REVIEW),
    (S.NEEDS_REVIEW, S.RUNNING),
    (S.NEEDS_REVIEW, S.SUCCEEDED),
    (S.NEEDS_REVIEW, S.CANCELLED),
    (S.RUNNING, S.SUCCEEDED),
    (S.RUNNING, S.FAILED),
    (S.RUNNING, S.CANCELLED),
    (S.RUNNING, S.TIMED_OUT),
    (S.RUNNING, S.PAUSED),
    (S.WAITING, S.PAUSED),
    (S.PAUSED, S.RUNNING),
    (S.PAUSED, S.CANCELLED),
    (S.FAILED, S.COMPENSATING),
    (S.CANCELLED, S.COMPENSATING),
    (S.COMPENSATING, S.COMPENSATED),
    (S.COMPENSATING, S.COMPENSATION_FAILED),
}
# ADR 0026: cancel before start and while waiting, timeout while waiting.
ADDED_EDGES = {(S.QUEUED, S.CANCELLED), (S.WAITING, S.CANCELLED), (S.WAITING, S.TIMED_OUT)}
# ADR 0028: a call that could not be aborted under a kill switch ends in review (P-10).
ADDED_EDGES |= {(S.PAUSED, S.NEEDS_REVIEW)}
# ADR 0107 (spec change 36): the deadline of an approval or signal fails the run.
ADDED_EDGES |= {(S.WAITING, S.FAILED)}


def test_edges_are_exactly_part_1_3_plus_adr_0026_0028_and_0107() -> None:
    edges = {(a, b) for a, targets in ALLOWED.items() for b in targets}
    assert edges == SPEC_EDGES | ADDED_EDGES


def test_final_states_have_no_outgoing_edges() -> None:
    for state in FINAL:
        assert ALLOWED.get(state, frozenset()) == frozenset()


def test_failed_and_cancelled_only_lead_to_compensation() -> None:
    assert ALLOWED[S.FAILED] == {S.COMPENSATING}
    assert ALLOWED[S.CANCELLED] == {S.COMPENSATING}


@pytest.mark.parametrize(
    ("a", "b"),
    [(S.SUCCEEDED, S.RUNNING), (S.QUEUED, S.WAITING), (S.WAITING, S.SUCCEEDED)],
)
def test_other_edges_are_rejected(a: RunState, b: RunState) -> None:
    assert not is_allowed(a, b)
