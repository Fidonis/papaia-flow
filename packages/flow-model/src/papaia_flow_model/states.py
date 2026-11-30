"""Run states and transitions of part 1.3.

Additions recorded in ADR 0026: a queued or waiting run can be cancelled, and
a waiting run can time out. ADR 0107 (spec change 36): a waiting run fails
when the deadline of its approval or signal passes. ADR 0028: a paused run goes to ``needs_review``
when a call that could not be aborted reports under the kill switch (P-10).
"""

from __future__ import annotations

from enum import StrEnum


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING = "waiting"
    NEEDS_REAUTH = "needs_reauth"
    NEEDS_REVIEW = "needs_review"
    PAUSED = "paused"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    COMPENSATING = "compensating"
    COMPENSATED = "compensated"
    COMPENSATION_FAILED = "compensation_failed"


S = RunState

ALLOWED: dict[RunState, frozenset[RunState]] = {
    S.QUEUED: frozenset({S.RUNNING, S.CANCELLED}),
    S.RUNNING: frozenset(
        {
            S.WAITING,
            S.NEEDS_REAUTH,
            S.NEEDS_REVIEW,
            S.SUCCEEDED,
            S.FAILED,
            S.CANCELLED,
            S.TIMED_OUT,
            S.PAUSED,
        }
    ),
    S.WAITING: frozenset({S.RUNNING, S.PAUSED, S.CANCELLED, S.FAILED, S.TIMED_OUT}),
    S.NEEDS_REAUTH: frozenset({S.RUNNING, S.CANCELLED}),
    S.NEEDS_REVIEW: frozenset({S.RUNNING, S.SUCCEEDED, S.CANCELLED}),
    S.PAUSED: frozenset({S.RUNNING, S.CANCELLED, S.NEEDS_REVIEW}),
    S.FAILED: frozenset({S.COMPENSATING}),
    S.CANCELLED: frozenset({S.COMPENSATING}),
    S.COMPENSATING: frozenset({S.COMPENSATED, S.COMPENSATION_FAILED}),
}

# States that never change again. `failed` and `cancelled` are final as well
# when no compensation is pending; the model moves on to `compensating` in the
# same transaction otherwise.
FINAL = frozenset({S.SUCCEEDED, S.TIMED_OUT, S.COMPENSATED, S.COMPENSATION_FAILED})

WAIT_REASONS = ("approval", "signal", "timer", "backoff")


def is_allowed(source: RunState, target: RunState) -> bool:
    return target in ALLOWED.get(source, frozenset())
