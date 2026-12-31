"""Executable model of a run (AR-26): run automaton of part 1.3 and the step
attempt protocol of the execution layer (AR-13, AR-14, ADR 0006).

A step attempt: ``claim`` (lease with a new fence), ``mark`` (attempt mark,
written by the worker directly before the call), ``call_*`` (the target),
``report`` (result under a valid fence). Waiting steps hold no lease.

Rules modelled here:

* The call needs the attempt mark; the mark needs ``flow-control``.
* A refused connection is ``not_sent`` and retried, also for
  ``at_most_once`` (ADR 0006).
* An unclear outcome of an ``at_most_once`` step (lost response, or lease
  lost after the mark) leads to ``needs_review``, never to a retry.
* ``safe`` and ``idempotent`` steps are retried after an unclear outcome;
  retryable errors only for them and within ``max_attempts`` (AR-15).
* Once the attempts are used, or when an ``at_most_once`` step is told to
  try later, the run is held (``paused`` with ``held``) until a person
  continues it; no kill switch releases it (FL-41, ADR 0157). Continuing
  starts both counts of the step again: attempts and calls not sent.
* Results under an old fence are rejected (AR-14).
* While a run is paused or waits for re-authentication, leases are extended.

Assumption: a worker that lost its lease does not start a call (it checks its
lease when writing the attempt mark and by heartbeat; WP4 enforces this).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from papaia_flow_model.states import FINAL, RunState, is_allowed

S = RunState

# Switch used by tests to show that the property test finds a broken rule.
REVIEW_ON_UNCLEAR = True

REPEATABILITY = ("safe", "idempotent", "at_most_once")
WAITS = ("approval", "signal", "timer")


class StepStatus(StrEnum):
    PENDING = "pending"
    CLAIMED = "claimed"
    MARKED = "marked"
    WAITING = "waiting"
    UNCLEAR = "unclear"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class StepSpec:
    id: str
    repeatability: str = "at_most_once"  # AR-13 default
    wait: str | None = None
    compensation: bool = False
    max_attempts: int = 3

    def __post_init__(self) -> None:
        if self.repeatability not in REPEATABILITY:
            raise ValueError(f"repeatability {self.repeatability!r}")
        if self.wait is not None and self.wait not in WAITS:
            raise ValueError(f"wait {self.wait!r}")

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StepSpec:
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id}
        if self.repeatability != "at_most_once":
            out["repeatability"] = self.repeatability
        if self.wait:
            out["wait"] = self.wait
        if self.compensation:
            out["compensation"] = True
        if self.max_attempts != 3:  # noqa: PLR2004 - default
            out["max_attempts"] = self.max_attempts
        return out


@dataclass
class Step:
    spec: StepSpec
    status: StepStatus = StepStatus.PENDING
    attempts: int = 0
    not_sent: int = 0


@dataclass
class Worker:
    fence: int = 0
    phase: str = "none"  # none | claimed | marked | called
    alive: bool = True
    result: str | None = None


@dataclass(frozen=True)
class JournalEntry:
    source: RunState
    target: RunState
    cause: str


@dataclass
class Model:
    specs: Iterable[StepSpec]
    state: RunState = S.QUEUED
    wait_reason: str | None = None
    steps: list[Step] = field(init=False)
    position: int = 0
    control_up: bool = True
    kill: bool = False
    fence: int = 0
    worker: Worker = field(default_factory=Worker)
    zombie: Worker | None = None
    sink: dict[str, int] = field(default_factory=dict)
    calls: dict[str, int] = field(default_factory=dict)
    calls_after_done: int = 0
    fenced_reports: int = 0
    journal: list[JournalEntry] = field(default_factory=list)
    compensation_pending: list[str] = field(default_factory=list)
    compensated: list[str] = field(default_factory=list)
    held: bool = False

    EVENTS = (
        "claim",
        "mark",
        "call_ok",
        "call_refused",
        "call_error_retryable",
        "call_error_permanent",
        "call_ambiguous",
        "call_lost",
        "report",
        "worker_crash",
        "lease_expiry",
        "approve",
        "signal",
        "timer",
        "cancel",
        "kill_on",
        "kill_off",
        "control_down",
        "control_up",
        "token_expired",
        "reauth",
        "review_occurred",
        "review_not_occurred",
        "review_cancel",
        "continue_held",
        "wait_timeout",
        "run_timeout",
        "compensate_ok",
        "compensate_fail",
    )

    def __post_init__(self) -> None:
        self.steps = [Step(spec) for spec in self.specs]
        if not self.steps:
            raise ValueError("a run has at least one step")

    # -- public -------------------------------------------------------------

    @property
    def final(self) -> bool:
        return self.state in FINAL or (
            self.state in (S.FAILED, S.CANCELLED) and not self.compensation_pending
        )

    @property
    def leases(self) -> int:
        return 0 if self.worker.phase == "none" else 1

    @property
    def current(self) -> Step | None:
        return self.steps[self.position] if self.position < len(self.steps) else None

    def enabled(self) -> list[str]:
        if self.final:
            return []
        return [kind for kind in self.EVENTS if self._guard(kind)]

    def apply(self, kind: str) -> bool:
        """Apply one event; False if it does not apply in this state."""
        if kind not in self.EVENTS or self.final:
            return False
        if kind == "report" and self.zombie is not None and self.worker.result is None:
            if self.control_up:
                self.zombie = None
                self.fenced_reports += 1
            return False
        if not self._guard(kind):
            return False
        getattr(self, "_do_" + kind)()
        return True

    def violations(self) -> list[str]:
        out: list[str] = []
        previous = S.QUEUED
        for entry in self.journal:
            if entry.source is not previous:
                out.append(f"journal gap: {previous} then {entry.source}")
            if not is_allowed(entry.source, entry.target):
                out.append(f"transition {entry.source} -> {entry.target} is not in part 1.3")
            previous = entry.target
        if previous is not self.state:
            out.append(f"state {self.state} without journal entry")
        for step in self.steps:
            effects = self.sink.get(step.spec.id, 0)
            if step.spec.repeatability != "safe" and effects > 1:
                out.append(f"{step.spec.repeatability} step {step.spec.id} has {effects} effects")
        if self.calls_after_done:
            out.append("a step was called again after it succeeded")
        if self.state is S.WAITING and self.leases:
            out.append("a waiting run holds a worker lease")
        current = self.current
        if self.state is S.NEEDS_REVIEW and (
            current is None or current.status is not StepStatus.UNCLEAR
        ):
            out.append("needs_review without an unclear step")
        if self.held and (self.state is not S.PAUSED or self.leases):
            out.append("a held run is not paused or holds a lease")
        return out

    # -- helpers ------------------------------------------------------------

    def _move(self, target: RunState, cause: str) -> None:
        self.journal.append(JournalEntry(self.state, target, cause))
        self.state = target
        if target is not S.WAITING:
            self.wait_reason = None
        if target is not S.PAUSED:
            self.held = False

    def _hold(self, step: Step) -> None:
        step.status = StepStatus.PENDING
        self._move(S.PAUSED, "retries_exhausted")
        self.held = True

    def _revoke(self) -> None:
        if self.worker.phase == "called" and self.worker.alive:
            self.zombie = self.worker
        self.worker = Worker()

    def _end(self, target: RunState, cause: str) -> None:
        """failed or cancelled, then compensation in reverse order (AR-17)."""
        self._revoke()
        self._move(target, cause)
        self.compensation_pending = [
            s.spec.id
            for s in self.steps
            if s.spec.compensation and s.status is StepStatus.SUCCEEDED
        ]
        if self.compensation_pending:
            self._move(S.COMPENSATING, cause)

    def _step_done(self, cause: str) -> None:
        step = self.steps[self.position]
        step.status = StepStatus.SUCCEEDED
        self.position += 1
        if self.state is not S.RUNNING:
            if self.position == len(self.steps) and self.state is S.NEEDS_REVIEW:
                self._move(S.SUCCEEDED, cause)
                return
            self._move(S.RUNNING, cause)
        if self.position == len(self.steps):
            self._move(S.SUCCEEDED, cause)

    def _unclear(self, step: Step, cause: str) -> None:
        if step.spec.repeatability == "at_most_once" and REVIEW_ON_UNCLEAR:
            step.status = StepStatus.UNCLEAR
            self._move(S.NEEDS_REVIEW, cause)
        elif step.attempts < step.spec.max_attempts:
            step.status = StepStatus.PENDING
        else:
            self._hold(step)

    def _call(self, result: str, effect: bool) -> None:
        step = self.steps[self.position]
        sid = step.spec.id
        if step.status is StepStatus.SUCCEEDED:
            self.calls_after_done += 1
        if result != "not_sent":
            self.calls[sid] = self.calls.get(sid, 0) + 1
        if effect and step.spec.repeatability != "safe":
            if step.spec.repeatability == "idempotent":
                self.sink[sid] = 1  # the target deduplicates by idempotency key
            else:
                self.sink[sid] = self.sink.get(sid, 0) + 1
        self.worker.phase = "called"
        self.worker.result = result

    # -- guards -------------------------------------------------------------

    def _guard(self, kind: str) -> bool:
        guard: Callable[[], bool] = getattr(self, "_can_" + kind)
        return guard()

    def _can_claim(self) -> bool:
        step = self.current
        return (
            self.control_up
            and not self.kill
            and self.state in (S.QUEUED, S.RUNNING)
            and self.worker.phase == "none"
            and step is not None
            and step.status in (StepStatus.PENDING, StepStatus.WAITING)
        )

    def _can_mark(self) -> bool:
        # No attempt mark, hence no call, while a kill switch pauses the run
        # (P-10, ADR 0027); the claim waits for the switch to be released.
        return (
            self.control_up
            and self.worker.phase == "claimed"
            and self.worker.alive
            and self.state in (S.RUNNING, S.NEEDS_REAUTH)
        )

    def _calling(self) -> bool:
        return self.worker.phase == "marked" and self.worker.alive

    _can_call_ok = _calling
    _can_call_refused = _calling
    _can_call_error_retryable = _calling
    _can_call_error_permanent = _calling
    _can_call_ambiguous = _calling
    _can_call_lost = _calling

    def _can_report(self) -> bool:
        # A report while paused is the end of a call that could not be
        # aborted under the kill switch (P-10, ADR 0028).
        return (
            self.control_up
            and self.state in (S.RUNNING, S.PAUSED)
            and self.worker.phase == "called"
            and self.worker.alive
            and self.worker.fence == self.fence
        )

    def _can_worker_crash(self) -> bool:
        return self.worker.phase != "none" and self.worker.alive

    def _can_lease_expiry(self) -> bool:
        return self.control_up and self.state is S.RUNNING and self.worker.phase != "none"

    def _woken(self, *reasons: str) -> bool:
        return self.control_up and self.state is S.WAITING and self.wait_reason in reasons

    def _can_approve(self) -> bool:
        return self._woken("approval")

    def _can_signal(self) -> bool:
        return self._woken("signal")

    def _can_timer(self) -> bool:
        return self._woken("timer", "backoff")

    def _can_cancel(self) -> bool:
        return self.control_up and self.state in (
            S.QUEUED,
            S.RUNNING,
            S.WAITING,
            S.PAUSED,
            S.NEEDS_REAUTH,
            S.NEEDS_REVIEW,
        )

    def _can_kill_on(self) -> bool:
        return self.control_up and not self.kill

    def _can_kill_off(self) -> bool:
        return self.control_up and self.kill

    def _can_control_down(self) -> bool:
        return self.control_up

    def _can_control_up(self) -> bool:
        return not self.control_up

    def _can_token_expired(self) -> bool:
        return self.control_up and self.state is S.RUNNING

    def _can_reauth(self) -> bool:
        return self.control_up and self.state is S.NEEDS_REAUTH

    def _reviewing(self) -> bool:
        return self.control_up and self.state is S.NEEDS_REVIEW

    def _can_review_occurred(self) -> bool:
        step = self.current
        return self._reviewing() and step is not None and self.sink.get(step.spec.id, 0) > 0

    def _can_review_not_occurred(self) -> bool:
        step = self.current
        return self._reviewing() and step is not None and self.sink.get(step.spec.id, 0) == 0

    _can_review_cancel = _reviewing

    def _can_continue_held(self) -> bool:
        return self.control_up and self.state is S.PAUSED and self.held

    def _can_wait_timeout(self) -> bool:
        return self._woken("approval", "signal")

    def _can_run_timeout(self) -> bool:
        return self.control_up and self.state in (S.RUNNING, S.WAITING)

    def _compensating(self) -> bool:
        return self.control_up and self.state is S.COMPENSATING

    _can_compensate_ok = _compensating
    _can_compensate_fail = _compensating

    # -- effects ------------------------------------------------------------

    def _do_claim(self) -> None:
        step = self.steps[self.position]
        if self.state is S.QUEUED:
            self._move(S.RUNNING, "claim")
        if step.spec.wait is not None:
            step.status = StepStatus.WAITING
            self._move(S.WAITING, "claim")
            self.wait_reason = step.spec.wait
            return
        step.attempts += 1
        step.status = StepStatus.CLAIMED
        self.fence += 1
        self.worker = Worker(fence=self.fence, phase="claimed")

    def _do_mark(self) -> None:
        self.worker.phase = "marked"
        self.steps[self.position].status = StepStatus.MARKED

    def _do_call_ok(self) -> None:
        self._call("ok", effect=True)

    def _do_call_refused(self) -> None:
        self._call("not_sent", effect=False)

    def _do_call_error_retryable(self) -> None:
        self._call("retryable", effect=False)

    def _do_call_error_permanent(self) -> None:
        self._call("permanent", effect=False)

    def _do_call_ambiguous(self) -> None:
        self._call("unclear", effect=True)

    def _do_call_lost(self) -> None:
        self._call("unclear", effect=False)

    def _do_report(self) -> None:
        result = self.worker.result
        self.worker = Worker()
        step = self.steps[self.position]
        if self.state is S.PAUSED:
            self._report_paused(step, result)
            return
        if result == "ok":
            self._step_done("report")
        elif result == "not_sent":
            step.status = StepStatus.PENDING
            step.not_sent += 1
            step.attempts -= 1
        elif result == "retryable":
            if step.spec.repeatability != "at_most_once" and step.attempts < step.spec.max_attempts:
                step.status = StepStatus.PENDING
                self._move(S.WAITING, "backoff")
                self.wait_reason = "backoff"
            else:
                self._hold(step)
        elif result == "permanent":
            step.status = StepStatus.FAILED
            self._end(S.FAILED, "report")
        else:
            self._unclear(step, "report")

    def _report_paused(self, step: Step, result: str | None) -> None:
        """P-10: the call ran to its end although the kill switch was on.

        Nothing was sent: the attempt does not count. A step with possible
        external effect (``at_most_once``) goes to review; a repeatable step
        is simply repeated once the switch is released.
        """
        if result == "not_sent":
            step.status = StepStatus.PENDING
            step.not_sent += 1
            step.attempts -= 1
        elif step.spec.repeatability == "at_most_once":
            step.status = StepStatus.UNCLEAR
            self._move(S.NEEDS_REVIEW, "kill_switch")
        else:
            step.status = StepStatus.PENDING

    def _do_worker_crash(self) -> None:
        self.worker.alive = False
        self.worker.result = None

    def _do_lease_expiry(self) -> None:
        marked = self.worker.phase in ("marked", "called")
        self._revoke()
        step = self.steps[self.position]
        if marked:
            self._unclear(step, "lease_expiry")
        else:
            step.status = StepStatus.PENDING

    def _wake(self, cause: str) -> None:
        if self.wait_reason == "backoff":
            self._move(S.RUNNING, cause)
        else:
            self._step_done(cause)

    def _do_approve(self) -> None:
        self._wake("approve")

    def _do_signal(self) -> None:
        self._wake("signal")

    def _do_timer(self) -> None:
        self._wake("timer")

    def _do_cancel(self) -> None:
        self._end(S.CANCELLED, "cancel")

    def _do_kill_on(self) -> None:
        self.kill = True
        if self.state in (S.RUNNING, S.WAITING):
            self._move(S.PAUSED, "kill_switch")

    def _do_kill_off(self) -> None:
        self.kill = False
        if self.state is S.PAUSED and not self.held:
            self._move(S.RUNNING, "kill_switch")

    def _do_control_down(self) -> None:
        self.control_up = False

    def _do_control_up(self) -> None:
        self.control_up = True

    def _do_token_expired(self) -> None:
        self._move(S.NEEDS_REAUTH, "token_expired")

    def _do_reauth(self) -> None:
        self._move(S.RUNNING, "reauth")

    def _do_review_occurred(self) -> None:
        self._step_done("review_occurred")

    def _do_review_not_occurred(self) -> None:
        self.steps[self.position].status = StepStatus.PENDING
        self._move(S.RUNNING, "review_not_occurred")

    def _do_continue_held(self) -> None:
        # Attempts and refused connections count again (ADR 0157, addendum 2).
        step = self.steps[self.position]
        step.attempts = 0
        step.not_sent = 0
        self._move(S.RUNNING, "continue")

    def _do_review_cancel(self) -> None:
        self._end(S.CANCELLED, "review_cancel")

    def _do_wait_timeout(self) -> None:
        """The deadline of an approval or a signal fails the step (ADR 0107)."""
        self.steps[self.position].status = StepStatus.FAILED
        self._end(S.FAILED, "wait_timeout")

    def _do_run_timeout(self) -> None:
        self._revoke()
        self._move(S.TIMED_OUT, "run_timeout")

    def _do_compensate_ok(self) -> None:
        self.compensated.append(self.compensation_pending.pop())
        if not self.compensation_pending:
            self._move(S.COMPENSATED, "compensate")

    def _do_compensate_fail(self) -> None:
        self._move(S.COMPENSATION_FAILED, "compensate")
