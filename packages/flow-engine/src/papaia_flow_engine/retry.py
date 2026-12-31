"""What the execution layer does with the outcome of a step attempt.

Error classes of AR-57 plus ``not_sent`` (ADR 0006). Retries with backoff and
jitter only for ``retryable`` and ``rate_limited`` and only for ``safe`` and
``idempotent`` steps (AR-15); an unclear outcome of an ``at_most_once`` step
goes to ``needs_review`` (AR-13).

FL-41 (ADR 0157): once the attempts of the step are used, or when an
``at_most_once`` step is told to try later, the run is held for a person
instead of failing; an unclear outcome of a repeatable step counts against
the same attempts.

A call that was never sent (``not_sent``) uses no attempt. It is repeated with
growing pauses; a declared error path runs after :data:`NOT_SENT_MAX` of them
(ADR 0157, addendum 2).
"""

from __future__ import annotations

import random
from enum import StrEnum

REPEATABILITY = ("safe", "idempotent", "at_most_once")

# Defaults of a step (FL-41): three attempts, exponential from 10 s, at most 5 min.
DEFAULT_ATTEMPTS = 3
BACKOFF_BASE_S = 10.0
BACKOFF_CAP_S = 300.0

# A call that was never sent does not use an attempt (ADR 0006). It is repeated
# with growing pauses, and a declared error path runs after so many of a step
# (ADR 0157, addendum 2): about one to two minutes.
NOT_SENT_MAX = 8
NOT_SENT_PAUSE_S = 1.0
NOT_SENT_PAUSE_CAP_S = 60.0


class Outcome(StrEnum):
    OK = "ok"
    NOT_SENT = "not_sent"
    RETRYABLE = "retryable"
    RATE_LIMITED = "rate_limited"
    INVALID_INPUT = "invalid_input"
    AUTH = "auth"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    PERMANENT = "permanent"
    UNKNOWN_OUTCOME = "unknown_outcome"


class Action(StrEnum):
    ADVANCE = "advance"  # step succeeded
    RESEND = "resend"  # nothing was sent; the attempt does not count
    RESEND_COUNTED = "resend_counted"  # unclear, but repeating is harmless
    BACKOFF = "backoff"  # wait, then a new attempt
    REVIEW = "review"  # needs_review, never repeated by the engine
    HOLD = "hold"  # held for a person who continues the run (FL-41)
    FAIL = "fail"


_RETRY_CLASSES = frozenset({Outcome.RETRYABLE, Outcome.RATE_LIMITED})


def decide(outcome: Outcome, repeatability: str, attempts: int, max_attempts: int) -> Action:
    if repeatability not in REPEATABILITY:
        raise ValueError(f"unknown repeatability {repeatability!r}")
    if outcome is Outcome.OK:
        return Action.ADVANCE
    if outcome is Outcome.NOT_SENT:
        return Action.RESEND
    if outcome not in _RETRY_CLASSES and outcome is not Outcome.UNKNOWN_OUTCOME:
        return Action.FAIL
    if repeatability == "at_most_once":
        # Unclear: a person checks the target; told to try later: held.
        return Action.REVIEW if outcome is Outcome.UNKNOWN_OUTCOME else Action.HOLD
    if attempts >= max_attempts:
        return Action.HOLD
    return Action.RESEND_COUNTED if outcome is Outcome.UNKNOWN_OUTCOME else Action.BACKOFF


def not_sent_pause(count: int, rng: random.Random | None = None) -> float:
    """Pause after the ``count``-th call that was not sent: doubling from 1 s to
    60 s, of which a random part of up to a half is taken off, so that the runs
    that wait for the same target do not come back at once."""
    if count < 1:
        raise ValueError("count starts at 1")
    ceiling: float = min(NOT_SENT_PAUSE_CAP_S, NOT_SENT_PAUSE_S * 2.0 ** min(count - 1, 16))
    # Jitter spreads retries; it is no security measure.
    return (rng or random).uniform(ceiling / 2, ceiling)


def backoff_seconds(
    attempt: int,
    retry_after: float | None = None,
    rng: random.Random | None = None,
    *,
    mode: str = "exponential",
    initial_s: float = BACKOFF_BASE_S,
    max_s: float = BACKOFF_CAP_S,
) -> float:
    """Backoff before the next attempt (FA-04 ``retry``).

    ``exponential``: full jitter up to ``initial_s * 2^(attempt-1)``, capped at
    ``max_s``; ``fixed``: always ``initial_s``. ``retry_after`` of the target
    is a floor, capped at ``BACKOFF_CAP_S``.
    """
    if attempt < 1:
        raise ValueError("attempt starts at 1")
    if mode == "fixed":
        delay = min(initial_s, max_s)
    else:
        ceiling = min(max_s, initial_s * 2.0 ** (attempt - 1))
        # Jitter spreads retries; it is no security measure.
        delay = (rng or random).uniform(0.0, ceiling)  # noqa: S311
    if retry_after is not None:
        delay = max(delay, min(retry_after, BACKOFF_CAP_S))
    return delay
