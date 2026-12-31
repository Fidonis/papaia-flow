"""Outcome handling of a step report (AR-13, AR-15, ADR 0006) without a database."""

from __future__ import annotations

import random

import pytest

from papaia_flow_engine.retry import (
    BACKOFF_BASE_S,
    BACKOFF_CAP_S,
    DEFAULT_ATTEMPTS,
    NOT_SENT_MAX,
    Action,
    Outcome,
    backoff_seconds,
    decide,
    not_sent_pause,
)

ALL = list(Outcome)
NON_RETRYABLE_ERRORS = [
    Outcome.INVALID_INPUT,
    Outcome.AUTH,
    Outcome.FORBIDDEN,
    Outcome.NOT_FOUND,
    Outcome.CONFLICT,
    Outcome.PERMANENT,
]


def test_error_classes_of_ar_57_and_not_sent() -> None:
    assert {o.value for o in Outcome} == {
        "ok",
        "not_sent",
        "retryable",
        "rate_limited",
        "invalid_input",
        "auth",
        "forbidden",
        "not_found",
        "conflict",
        "permanent",
        "unknown_outcome",
    }


@pytest.mark.parametrize("repeatability", ["safe", "idempotent", "at_most_once"])
def test_ok_advances(repeatability: str) -> None:
    assert decide(Outcome.OK, repeatability, attempts=1, max_attempts=3) is Action.ADVANCE


@pytest.mark.parametrize("repeatability", ["safe", "idempotent", "at_most_once"])
def test_not_sent_is_retried_without_counting(repeatability: str) -> None:
    # A refused connection reached nobody: also at_most_once is sent again (ADR 0006).
    assert decide(Outcome.NOT_SENT, repeatability, attempts=3, max_attempts=3) is Action.RESEND


def test_the_pause_after_a_call_that_was_not_sent_grows_to_a_minute() -> None:
    rng = random.Random(1)
    ceilings = [1, 2, 4, 8, 16, 32, 60, 60]
    for count, ceiling in enumerate(ceilings, 1):
        pauses = [not_sent_pause(count, rng) for _ in range(50)]
        assert ceiling / 2 <= min(pauses) < max(pauses) <= ceiling
    # The error path runs after one to two minutes.
    assert 60 < sum(ceilings[: NOT_SENT_MAX - 1]) / 2 < sum(ceilings[: NOT_SENT_MAX - 1]) < 125
    assert not_sent_pause(10_000) <= 60
    with pytest.raises(ValueError, match="starts at 1"):
        not_sent_pause(0)


@pytest.mark.parametrize("outcome", [Outcome.RETRYABLE, Outcome.RATE_LIMITED])
@pytest.mark.parametrize("repeatability", ["safe", "idempotent"])
def test_retryable_classes_back_off_for_repeatable_steps(
    outcome: Outcome, repeatability: str
) -> None:
    assert decide(outcome, repeatability, attempts=1, max_attempts=3) is Action.BACKOFF
    assert decide(outcome, repeatability, attempts=2, max_attempts=3) is Action.BACKOFF


@pytest.mark.parametrize("outcome", [Outcome.RETRYABLE, Outcome.RATE_LIMITED])
@pytest.mark.parametrize("repeatability", ["safe", "idempotent"])
def test_exhausted_retries_hold_the_run(outcome: Outcome, repeatability: str) -> None:
    # FL-41, FLO-31-A1: after the retries of the step the run is held for a person.
    assert decide(outcome, repeatability, attempts=3, max_attempts=3) is Action.HOLD


@pytest.mark.parametrize("outcome", [Outcome.RETRYABLE, Outcome.RATE_LIMITED])
def test_at_most_once_is_never_retried_but_held(outcome: Outcome) -> None:
    # The target said "try later": nothing repeats by itself, a person continues.
    assert decide(outcome, "at_most_once", attempts=1, max_attempts=9) is Action.HOLD


@pytest.mark.parametrize("outcome", NON_RETRYABLE_ERRORS)
@pytest.mark.parametrize("repeatability", ["safe", "idempotent", "at_most_once"])
def test_other_error_classes_fail(outcome: Outcome, repeatability: str) -> None:
    assert decide(outcome, repeatability, attempts=1, max_attempts=3) is Action.FAIL


def test_unknown_outcome_of_at_most_once_needs_review() -> None:
    assert (
        decide(Outcome.UNKNOWN_OUTCOME, "at_most_once", attempts=1, max_attempts=3) is Action.REVIEW
    )


@pytest.mark.parametrize("repeatability", ["safe", "idempotent"])
def test_unknown_outcome_of_repeatable_step_is_sent_again(repeatability: str) -> None:
    # The idempotency key makes the repeated call harmless (retry after a timeout).
    assert (
        decide(Outcome.UNKNOWN_OUTCOME, repeatability, attempts=2, max_attempts=3)
        is Action.RESEND_COUNTED
    )


@pytest.mark.parametrize("repeatability", ["safe", "idempotent"])
def test_unknown_outcome_holds_once_the_attempts_are_used(repeatability: str) -> None:
    assert decide(Outcome.UNKNOWN_OUTCOME, repeatability, attempts=3, max_attempts=3) is Action.HOLD


def test_defaults_of_the_specification() -> None:
    # FL-41: three attempts, exponential from 10 s, at most 5 min.
    assert (DEFAULT_ATTEMPTS, BACKOFF_BASE_S, BACKOFF_CAP_S) == (3, 10.0, 300.0)


def test_every_outcome_has_a_decision() -> None:
    for outcome in ALL:
        for repeatability in ("safe", "idempotent", "at_most_once"):
            assert isinstance(decide(outcome, repeatability, 1, 3), Action)


def test_unknown_repeatability_is_rejected() -> None:
    with pytest.raises(ValueError, match="repeatability"):
        decide(Outcome.OK, "sometimes", attempts=1, max_attempts=3)


def test_backoff_has_full_jitter_within_the_exponential_cap() -> None:
    rng = random.Random(7)
    for attempt in range(1, 15):
        ceiling = min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** (attempt - 1))
        values = [backoff_seconds(attempt, rng=rng) for _ in range(200)]
        assert all(0.0 <= v <= ceiling for v in values)
        # Jitter: not every retry waits the same time.
        assert len({round(v, 6) for v in values}) > 1


def test_rate_limited_waits_at_least_retry_after() -> None:
    rng = random.Random(1)
    for _ in range(100):
        assert backoff_seconds(1, retry_after=42.0, rng=rng) >= 42.0


def test_retry_after_is_capped() -> None:
    assert backoff_seconds(1, retry_after=10**9, rng=random.Random(2)) <= BACKOFF_CAP_S


def test_backoff_needs_a_positive_attempt() -> None:
    with pytest.raises(ValueError, match="attempt"):
        backoff_seconds(0)


def test_fixed_backoff_with_declared_interval() -> None:
    rng = random.Random(3)
    for attempt in (1, 2, 5):
        assert backoff_seconds(attempt, rng=rng, mode="fixed", initial_s=2.0, max_s=10.0) == 2.0


def test_exponential_backoff_respects_declared_bounds() -> None:
    rng = random.Random(4)
    values = [
        backoff_seconds(a, rng=rng, initial_s=2.0, max_s=5.0)
        for a in range(1, 8)
        for _ in range(50)
    ]
    assert max(values) <= 5.0
    assert min(values) >= 0.0
