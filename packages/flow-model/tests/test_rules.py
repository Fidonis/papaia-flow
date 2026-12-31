"""Targeted rules of the execution model: attempt mark, not_sent, fencing,
needs_review, waiting, kill switch, outage, compensation (AR-13, AR-14,
AR-16, AR-17, AR-48, B-05, ADR 0006)."""

from __future__ import annotations

import pytest

from papaia_flow_model.model import Model, StepSpec, StepStatus
from papaia_flow_model.states import RunState

S = RunState


def st(model: Model) -> RunState:
    """The run state, read through a call so that type narrowing does not stick."""
    return model.state


def run(model: Model, *kinds: str) -> list[bool]:
    return [model.apply(kind) for kind in kinds]


def amo(step_id: str = "a") -> StepSpec:
    return StepSpec(step_id, repeatability="at_most_once")


def test_happy_path() -> None:
    m = Model([StepSpec("a"), StepSpec("b")])
    assert all(run(m, "claim", "mark", "call_ok", "report", "claim", "mark", "call_ok", "report"))
    assert st(m) is S.SUCCEEDED
    assert m.final
    assert m.sink == {"a": 1, "b": 1}
    assert [(e.source, e.target) for e in m.journal] == [
        (S.QUEUED, S.RUNNING),
        (S.RUNNING, S.SUCCEEDED),
    ]
    assert m.violations() == []


def test_call_needs_attempt_mark() -> None:
    m = Model([amo()])
    assert run(m, "claim", "call_ok") == [True, False]
    assert m.sink == {}


def test_crash_before_mark_reruns_even_at_most_once() -> None:
    m = Model([amo()])
    run(m, "claim", "worker_crash", "lease_expiry")
    assert st(m) is S.RUNNING
    assert m.steps[0].status is StepStatus.PENDING
    assert all(run(m, "claim", "mark", "call_ok", "report"))
    assert st(m) is S.SUCCEEDED
    assert m.sink == {"a": 1}


def test_crash_after_mark_of_at_most_once_needs_review() -> None:
    m = Model([amo()])
    run(m, "claim", "mark", "worker_crash", "lease_expiry")
    assert st(m) is S.NEEDS_REVIEW
    assert m.steps[0].status is StepStatus.UNCLEAR
    assert not m.apply("claim")  # never retried by itself


def test_crash_after_mark_of_idempotent_retries() -> None:
    m = Model([StepSpec("a", repeatability="idempotent")])
    run(m, "claim", "mark", "call_ok", "worker_crash", "lease_expiry")
    assert st(m) is S.RUNNING
    assert all(run(m, "claim", "mark", "call_ok", "report"))
    assert st(m) is S.SUCCEEDED
    assert m.sink == {"a": 1}  # the target deduplicates by idempotency key
    assert m.calls == {"a": 2}


def test_refused_connection_is_not_sent_and_retried() -> None:
    m = Model([amo()])
    run(m, "claim", "mark", "call_refused", "report")
    assert st(m) is S.RUNNING
    assert m.steps[0].status is StepStatus.PENDING
    assert m.steps[0].not_sent == 1
    run(m, "claim", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED
    assert m.sink == {"a": 1}


def test_ambiguous_at_most_once_goes_to_review() -> None:
    m = Model([amo()])
    run(m, "claim", "mark", "call_ambiguous", "report")
    assert st(m) is S.NEEDS_REVIEW


def test_ambiguous_safe_step_is_retried() -> None:
    m = Model([StepSpec("a", repeatability="safe")])
    run(m, "claim", "mark", "call_ambiguous", "report")
    assert st(m) is S.RUNNING
    assert m.steps[0].status is StepStatus.PENDING


def test_review_decisions() -> None:
    occurred = Model([amo(), StepSpec("b")])
    run(occurred, "claim", "mark", "call_ok", "worker_crash", "lease_expiry")
    assert st(occurred) is S.NEEDS_REVIEW
    assert not occurred.apply("review_not_occurred")  # the target shows the effect
    assert occurred.apply("review_occurred")
    assert st(occurred) is S.RUNNING
    assert occurred.steps[0].status is StepStatus.SUCCEEDED

    last = Model([amo()])
    run(last, "claim", "mark", "call_ok", "worker_crash", "lease_expiry", "review_occurred")
    assert st(last) is S.SUCCEEDED

    not_occurred = Model([amo()])
    run(not_occurred, "claim", "mark", "worker_crash", "lease_expiry")
    assert not not_occurred.apply("review_occurred")
    assert not_occurred.apply("review_not_occurred")
    run(not_occurred, "claim", "mark", "call_ok", "report")
    assert st(not_occurred) is S.SUCCEEDED
    assert not_occurred.sink == {"a": 1}

    cancel = Model([amo()])
    run(cancel, "claim", "mark", "worker_crash", "lease_expiry", "review_cancel")
    assert st(cancel) is S.CANCELLED


def test_stale_report_after_lease_expiry_is_fenced() -> None:
    m = Model([StepSpec("a", repeatability="idempotent")])
    run(m, "claim", "mark", "call_ok", "lease_expiry")
    assert not m.apply("report")  # the frozen worker's result is rejected
    assert m.fenced_reports == 1
    assert st(m) is S.RUNNING


def test_retry_only_for_repeatable_steps() -> None:
    safe = Model([StepSpec("a", repeatability="safe")])
    run(safe, "claim", "mark", "call_error_retryable", "report")
    assert st(safe) is S.WAITING
    assert safe.wait_reason == "backoff"
    assert safe.leases == 0
    run(safe, "timer")
    assert st(safe) is S.RUNNING

    once = Model([amo()])
    run(once, "claim", "mark", "call_error_retryable", "report")
    assert (st(once), once.held) == (S.PAUSED, True)

    permanent = Model([StepSpec("a", repeatability="safe")])
    run(permanent, "claim", "mark", "call_error_permanent", "report")
    assert st(permanent) is S.FAILED


def test_retry_budget() -> None:
    m = Model([StepSpec("a", repeatability="safe", max_attempts=2)])
    run(m, "claim", "mark", "call_error_retryable", "report", "timer")
    run(m, "claim", "mark", "call_error_retryable", "report")
    assert (st(m), m.held) == (S.PAUSED, True)


def test_held_run_waits_for_a_person() -> None:
    # FL-41, FLO-31-A1/A2: retries of the step, then held; continuing sends
    # the step again with its idempotency key, the target keeps one entry.
    m = Model([StepSpec("a", repeatability="idempotent", max_attempts=2), StepSpec("b")])
    run(m, "claim", "mark", "call_error_retryable", "report", "timer")
    run(m, "claim", "mark", "call_ambiguous", "report")
    assert (st(m), m.held, m.leases) == (S.PAUSED, True, 0)
    assert m.journal[-1].cause == "retries_exhausted"
    assert not m.apply("claim")
    run(m, "kill_on", "kill_off")
    assert st(m) is S.PAUSED  # no kill switch releases a held run
    assert m.apply("continue_held")
    assert (st(m), m.held, m.steps[0].attempts) == (S.RUNNING, False, 0)
    assert m.journal[-1].cause == "continue"
    run(m, "claim", "mark", "call_ok", "report", "claim", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED
    assert m.sink == {"a": 1, "b": 1}
    assert m.violations() == []


def test_continuing_counts_refused_connections_again() -> None:
    # ADR 0157, addendum 2: the count starts again, as it does for the attempts.
    m = Model([StepSpec("a", repeatability="safe", max_attempts=1)])
    run(m, "claim", "mark", "call_refused", "report")
    run(m, "claim", "mark", "call_error_retryable", "report")
    assert (m.held, m.steps[0].attempts, m.steps[0].not_sent) == (True, 1, 1)
    run(m, "continue_held")
    assert (m.steps[0].attempts, m.steps[0].not_sent) == (0, 0)


def test_unclear_outcome_of_repeatable_step_holds_at_its_budget() -> None:
    m = Model([StepSpec("a", repeatability="safe", max_attempts=2)])
    run(m, "claim", "mark", "call_lost", "report")
    assert (st(m), m.held) == (S.RUNNING, False)
    run(m, "claim", "mark", "worker_crash", "lease_expiry")
    assert (st(m), m.held) == (S.PAUSED, True)


def test_continue_only_for_a_held_run() -> None:
    fresh = Model([StepSpec("a")])
    assert not fresh.apply("continue_held")
    paused = Model([StepSpec("a")])
    run(paused, "claim", "kill_on")
    assert not paused.apply("continue_held")  # the kill switch decides
    held = Model([amo()])
    run(held, "claim", "mark", "call_error_retryable", "report", "cancel")
    assert st(held) is S.CANCELLED
    assert not held.apply("continue_held")


def test_waiting_holds_no_worker_and_wakes() -> None:
    m = Model([StepSpec("w", wait="approval"), StepSpec("s", wait="signal"), StepSpec("b")])
    run(m, "claim")
    assert (m.state, m.wait_reason, m.leases) == (S.WAITING, "approval", 0)
    assert not m.apply("signal")
    run(m, "approve", "claim")
    assert (m.state, m.wait_reason) == (S.WAITING, "signal")
    run(m, "signal", "claim", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED


def test_kill_switch_pauses_and_extends_leases() -> None:
    m = Model([StepSpec("a")])
    run(m, "claim", "mark", "call_ok", "kill_on")
    assert st(m) is S.PAUSED
    assert not m.apply("lease_expiry")
    assert not m.apply("claim")
    run(m, "kill_off", "report")
    assert st(m) is S.SUCCEEDED


def test_call_that_could_not_be_aborted_goes_to_review() -> None:
    # P-10, T-11: a step with possible external effect that ran to its end
    # while the kill switch was on puts the run into needs_review (ADR 0028).
    m = Model([amo(), StepSpec("b")])
    run(m, "claim", "mark", "kill_on", "call_ok")
    assert st(m) is S.PAUSED
    assert m.apply("report")
    assert st(m) is S.NEEDS_REVIEW
    assert m.current is not None and m.current.status is StepStatus.UNCLEAR
    assert m.leases == 0
    assert not m.apply("claim")
    run(m, "review_occurred")
    assert (st(m), m.position) == (S.RUNNING, 1)
    assert not m.apply("claim")  # still killed
    run(m, "kill_off", "claim", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED
    assert m.violations() == []


def test_refused_call_under_kill_switch_stays_paused() -> None:
    m = Model([amo()])
    run(m, "claim", "mark", "kill_on", "call_refused", "report")
    assert st(m) is S.PAUSED
    step = m.current
    assert step is not None
    assert (step.status, step.attempts, step.not_sent) == (StepStatus.PENDING, 0, 1)
    run(m, "kill_off", "claim", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED


@pytest.mark.parametrize("repeatability", ["safe", "idempotent"])
def test_repeatable_call_under_kill_switch_is_repeated_later(repeatability: str) -> None:
    m = Model([StepSpec("a", repeatability=repeatability)])
    run(m, "claim", "mark", "kill_on", "call_ok", "report")
    assert st(m) is S.PAUSED
    assert m.current is not None and m.current.status is StepStatus.PENDING
    run(m, "kill_off", "claim", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED
    assert m.violations() == []


def test_kill_switch_blocks_the_attempt_mark_of_a_claimed_step() -> None:
    # P-10: no new call starts while the kill switch is on (ADR 0027).
    m = Model([StepSpec("a")])
    run(m, "claim", "kill_on")
    assert st(m) is S.PAUSED
    assert not m.apply("mark")
    run(m, "kill_off", "mark", "call_ok", "report")
    assert st(m) is S.SUCCEEDED


def test_kill_switch_while_waiting() -> None:
    m = Model([StepSpec("w", wait="timer")])
    run(m, "claim", "kill_on")
    assert st(m) is S.PAUSED
    run(m, "kill_off")
    assert st(m) is S.RUNNING
    run(m, "claim", "timer")
    assert st(m) is S.SUCCEEDED


def test_outage_of_flow_control() -> None:
    m = Model([StepSpec("a")])
    run(m, "claim", "mark", "control_down")
    assert m.apply("call_ok")  # the worker reaches the target
    assert not m.apply("report")
    assert not m.apply("lease_expiry")
    assert not m.apply("cancel")
    run(m, "control_up", "report")
    assert st(m) is S.SUCCEEDED


def test_mark_needs_flow_control() -> None:
    m = Model([amo()])
    run(m, "claim", "control_down")
    assert not m.apply("mark")


def test_reauth() -> None:
    m = Model([StepSpec("a")])
    run(m, "claim", "token_expired")
    assert st(m) is S.NEEDS_REAUTH
    run(m, "reauth")
    assert st(m) is S.RUNNING
    other = Model([StepSpec("a")])
    run(other, "claim", "token_expired", "cancel")
    assert st(other) is S.CANCELLED


def test_cancel_in_every_open_state() -> None:
    queued = Model([StepSpec("a")])
    assert queued.apply("cancel")
    assert st(queued) is S.CANCELLED
    waiting = Model([StepSpec("w", wait="approval")])
    run(waiting, "claim", "cancel")
    assert st(waiting) is S.CANCELLED


def test_timeouts() -> None:
    m = Model([StepSpec("w", wait="approval")])
    run(m, "claim", "run_timeout")
    assert st(m) is S.TIMED_OUT
    assert m.final
    assert not m.apply("approve")


def test_final_state_is_immutable() -> None:
    m = Model([StepSpec("a")])
    run(m, "claim", "mark", "call_ok", "report")
    journal = list(m.journal)
    for kind in Model.EVENTS:
        assert not m.apply(kind)
    assert st(m) is S.SUCCEEDED
    assert m.journal == journal


def test_compensation_in_reverse_order() -> None:
    m = Model(
        [
            StepSpec("a", compensation=True),
            StepSpec("b", compensation=True),
            StepSpec("c", repeatability="safe"),
        ]
    )
    for _ in range(2):
        run(m, "claim", "mark", "call_ok", "report")
    run(m, "claim", "mark", "call_error_permanent", "report")
    assert st(m) is S.COMPENSATING
    run(m, "compensate_ok", "compensate_ok")
    assert st(m) is S.COMPENSATED
    assert m.compensated == ["b", "a"]
    assert [e.target for e in m.journal][-3:] == [S.FAILED, S.COMPENSATING, S.COMPENSATED]


def test_compensation_failure() -> None:
    m = Model([StepSpec("a", compensation=True), StepSpec("w", wait="approval")])
    run(m, "claim", "mark", "call_ok", "report", "claim", "cancel", "compensate_fail")
    assert st(m) is S.COMPENSATION_FAILED
    assert m.final


def test_failure_without_compensation_is_final() -> None:
    m = Model([StepSpec("a")])
    run(m, "claim", "mark", "call_error_permanent", "report")
    assert st(m) is S.FAILED
    assert m.final


def test_unknown_event() -> None:
    m = Model([StepSpec("a")])
    assert not m.apply("does_not_exist")


def test_step_spec_validation_and_round_trip() -> None:
    with pytest.raises(ValueError, match="repeatability"):
        StepSpec("a", repeatability="twice")
    with pytest.raises(ValueError, match="wait"):
        StepSpec("a", wait="forever")
    with pytest.raises(ValueError, match="at least one step"):
        Model([])
    spec = StepSpec("a", repeatability="safe", wait=None, compensation=True, max_attempts=2)
    assert StepSpec.from_dict(spec.to_dict()) == spec
    assert StepSpec("b").to_dict() == {"id": "b"}
