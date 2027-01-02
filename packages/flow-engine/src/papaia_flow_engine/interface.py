"""Internal interface of the execution layer (AR-03).

Everything outside this package works with these types and the
:class:`ExecutionLayer` protocol; the PostgreSQL implementation stays
replaceable behind it.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from papaia_flow_engine.retry import (
    BACKOFF_BASE_S,
    BACKOFF_CAP_S,
    DEFAULT_ATTEMPTS,
    REPEATABILITY,
    Outcome,
)
from papaia_flow_engine.run_identity import RunIdentity

LEASE_S = 30.0  # GW-20
HEARTBEAT_S = 10.0  # GW-20
SYNC_STEP_LIMIT_S = 300.0  # GW-21 default
SYNC_STEP_MAX_S = 900.0  # GW-21 upper bound; longer steps are asynchronous (AR-49)
WORKFLOW_CONCURRENCY = 10  # GW-19
WORKER_CONCURRENCY = 20  # GW-19: concurrent steps per worker
# GW-19: concurrent steps per connection, model and provider; configurable.
CONCURRENCY_LIMITS: dict[str, int] = {"connection": 5, "model": 4, "provider": 10}
DEFAULT_POOL = "default"
_POOL = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
POLL_INTERVAL_MAX_S = 1.0  # GW-44

WAITS = ("approval", "signal", "timer")
ON_FAILURE = ("end", "continue")  # continue: the planner sees the failure (try, on_error)
BACKOFF_MODES = ("exponential", "fixed")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_TRACEPARENT = re.compile(r"^00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}$")
# The characters of an X-Papaia-Correlation-Id (PLT-19); the services check
# the rest of the platform rule before a start.
_CORRELATION = re.compile(r"^[A-Za-z0-9-]{1,64}$")
# `platform` mirrors the halt of the whole platform (ADR 0134).
_SCOPE = re.compile(r"^(global|platform|(folder|workflow|provider|capability):.+)$")


class ExecutionError(RuntimeError):
    """Base class of refusals of the execution layer."""


class NotLeaderError(ExecutionError):
    """This instance no longer holds the leadership epoch (OP-116)."""


class FencedError(ExecutionError):
    """The claim is no longer valid: lease expired or reassigned (AR-14)."""


class DeferredError(ExecutionError):
    """The run is paused or waits for re-authentication; report again later."""


class RunNotFoundError(ExecutionError):
    pass


class InvalidTransitionError(ExecutionError):
    """The requested operation does not apply to the run in its current state."""


class ConcurrencyLimitError(ExecutionError):
    """``concurrency.on_conflict: reject`` and the limit is reached (FA-04)."""


# Why a run cannot be continued at its failed step (AR-30, ADR 0116).
RESUME_REFUSALS = (
    "state",  # not finished, or not failed, cancelled or timed out
    "not_planned",  # a run with a fixed plan has no planner to replay it
    "erased",  # the recorded outputs are gone (DS-02)
    "restricted",  # Art. 18
    "compensated",  # compensation undid the steps that succeeded
    "unclear_call",  # a call was marked and never reported: it may have had its effect
    "run_of_runs",  # a subflow or a batch stands behind the step that did not succeed
    "nothing_to_run",  # the kept records alone end the run again
    "no_identity",  # the run names no identity the continued run could act as (FL-14)
    "live_run",  # another unfinished run holds the key of the trigger correlation
)


class ResumeRefusedError(ExecutionError):
    """The run cannot be continued at its failed step; ``reason`` is one of
    :data:`RESUME_REFUSALS`."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class StepPlan:
    id: str
    repeatability: str = "at_most_once"  # AR-13 default
    wait: str | None = None
    wait_seconds: float | None = None  # timer duration, or deadline of approval/signal
    # The due time of the wait is set from the operating calendar of the
    # folder by flow-control when the wait starts (ADR 0077).
    calendar: bool = False
    compensation: bool = False
    max_attempts: int = DEFAULT_ATTEMPTS
    timeout_s: float = SYNC_STEP_LIMIT_S
    provider: str | None = None
    capability: str | None = None
    # Fields of the interpreter (WP5); the execution layer stores them with the plan.
    type: str | None = None
    config: Any = None
    on_failure: str = "end"
    idempotency_key: str | None = None
    backoff: str = "exponential"
    backoff_initial_s: float = BACKOFF_BASE_S
    backoff_max_s: float = BACKOFF_CAP_S
    # WP8: worker pool (OP-13) and the keys of the GW-19 limits.
    pool: str = DEFAULT_POOL
    connection: str | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        if not _POOL.match(self.pool):
            raise ValueError(f"invalid pool name {self.pool!r}")
        if self.repeatability not in REPEATABILITY:
            raise ValueError(f"unknown repeatability {self.repeatability!r}")
        if self.wait is not None and self.wait not in WAITS:
            raise ValueError(f"unknown wait {self.wait!r}")
        if self.wait == "timer" and self.wait_seconds is None and not self.calendar:
            raise ValueError("a timer needs wait_seconds or the calendar")
        if self.calendar and (self.wait is None or self.wait_seconds is not None):
            raise ValueError("a calendar due time belongs to a wait without wait_seconds")
        if self.max_attempts < 1:
            raise ValueError("max_attempts starts at 1")
        if not 0 < self.timeout_s <= SYNC_STEP_MAX_S:
            raise ValueError("synchronous steps are limited by GW-21 (AR-49)")
        if self.on_failure not in ON_FAILURE:
            raise ValueError(f"unknown on_failure {self.on_failure!r}")
        if self.backoff not in BACKOFF_MODES:
            raise ValueError(f"unknown backoff {self.backoff!r}")
        if not 0 < self.backoff_initial_s <= self.backoff_max_s:
            raise ValueError("backoff needs 0 < initial <= max")

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "repeatability": self.repeatability,
            "wait": self.wait,
            "wait_seconds": self.wait_seconds,
            "compensation": self.compensation,
            "max_attempts": self.max_attempts,
            "timeout_s": self.timeout_s,
            "provider": self.provider,
            "capability": self.capability,
            "type": self.type,
            "config": self.config,
            "on_failure": self.on_failure,
            "idempotency_key": self.idempotency_key,
            "backoff": self.backoff,
            "backoff_initial_s": self.backoff_initial_s,
            "backoff_max_s": self.backoff_max_s,
            "pool": self.pool,
            "connection": self.connection,
            "model": self.model,
            # Only when set, so a plan stays readable by the previous version
            # during a rolling upgrade (AR-28).
            **({"calendar": True} if self.calendar else {}),
        }

    def limit_keys(self) -> tuple[str, ...]:
        """Keys this step counts against while leased (GW-19)."""
        keys = []
        for kind, name in (
            ("provider", self.provider),
            ("connection", self.connection),
            ("model", self.model),
        ):
            if name:
                keys.append(f"{kind}:{name}")
        return tuple(keys)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> StepPlan:
        return cls(**data)


@dataclass(frozen=True)
class RunPlan:
    workflow: str
    folder: str
    deployment_digest: str
    steps: tuple[StepPlan, ...]
    run_timeout_s: float | None = None

    def __post_init__(self) -> None:
        if not _DIGEST.match(self.deployment_digest):
            raise ValueError("deployment_digest must be sha256:<64 hex> (AR-05)")
        if not self.steps:
            raise ValueError("a run has at least one step")
        ids = [s.id for s in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("step ids must be unique")
        if not self.workflow or not self.folder:
            raise ValueError("workflow and folder are required")


@dataclass(frozen=True)
class Claim:
    run_id: int
    idx: int
    step_id: str
    fence: int
    attempt: int
    repeatability: str
    worker: str
    lease_until: dt.datetime
    deadline: dt.datetime
    plan: StepPlan | None = None  # what the worker executes (type, rendered config)
    traceparent: str | None = None  # trace of the run (OP-29, ADR 0081)
    own_trace: str | None = None  # the trace that leaves Flow (ADR 0237)
    # First attempt of a run continued at its failed step (ADR 0116).
    origin_run: int | None = None

    @property
    def idempotency_key(self) -> str:
        """Declared key of the step, else ``<run_id>:<step_id>:<attempt_group>``
        (AR-13, FL-41).

        The step path of the interpreter already contains the iteration, e.g.
        ``each[2]/send``. A run continued at its failed step keeps the run id
        of the first attempt, so the step that failed is sent with the key it
        had before. Every attempt of a step, and the attempt after a held
        run is continued, belongs to the one attempt group ``0``: the target
        keeps one entry (ADR 0157).
        """
        if self.plan is not None and self.plan.idempotency_key:
            return self.plan.idempotency_key
        return step_key(self.origin_run or self.run_id, self.step_id)


ATTEMPT_GROUP = 0


def step_key(run_id: int, step_id: str, group: int = ATTEMPT_GROUP) -> str:
    """The idempotency key of a step without a declared key (FL-41)."""
    return f"{run_id}:{step_id}:{group}"


@dataclass(frozen=True)
class CompensationClaim:
    """Lease on the next compensation call of a run (AR-17, ADR 0033).

    ``unfinished`` counts earlier attempts at the same compensation that were
    marked but never reported: the call may have had its effect.
    """

    run_id: int
    path: str
    fence: int
    attempt: int
    unfinished: int
    worker: str
    lease_until: dt.datetime
    plan: StepPlan | None = None


class HeartbeatStatus(StrEnum):
    CONTINUE = "continue"
    ABORT = "abort"  # kill switch (P-10) or step deadline reached


class ReviewDecision(StrEnum):
    OCCURRED = "occurred"
    NOT_OCCURRED = "not_occurred"
    CANCEL = "cancel"


@dataclass(frozen=True)
class StepView:
    id: str
    status: str
    attempts: int
    not_sent: int
    output: Any
    error: Any = None
    # For the run view (FL-07): when the step left ``pending`` first and when
    # it ended (None while it runs or never ran), and the planned type,
    # provider and capability, from which the view tells writing steps.
    started_at: dt.datetime | None = None
    finished_at: dt.datetime | None = None
    type: str | None = None
    provider: str | None = None
    capability: str | None = None


@dataclass(frozen=True)
class WaitView:
    """A run waiting at a step for a reason (approval, signal, timer), with the
    exact start of the wait from the journal (ADR 0077)."""

    run_id: int
    position: int
    step_id: str
    config: Any
    workflow: str
    folder: str
    deployment_digest: str
    started_by: str
    since: dt.datetime
    due_at: dt.datetime | None


@dataclass(frozen=True)
class RunView:
    run_id: int
    workflow: str
    folder: str
    deployment_digest: str
    state_format: int
    state: str
    position: int
    wait_reason: str | None
    finished: bool
    steps: tuple[StepView, ...]
    compensation_pending: tuple[str, ...]
    compensated: tuple[str, ...]
    leased: bool
    queue_state: str | None
    input: Any = None
    started_at: dt.datetime | None = None
    output: Any = None
    # Notes of the run (ADR 0187), payload like ``output``.
    notes: dict[str, str] | None = None
    started_by: str = ""
    run_mode: str = "service"
    # Data-subject rights (ADR 0087): the payload was erased, or processing
    # is restricted.
    erased_at: dt.datetime | None = None
    restricted: bool = False
    # W3C traceparent of the start (OP-29, ADR 0081); None for runs started
    # before it was kept.
    traceparent: str | None = None
    # The trace of the run that leaves Flow (ADR 0237); None without an OTLP
    # endpoint.
    own_trace: str | None = None
    # Recovery (ADR 0116): the run this one continues and the first attempt
    # of the chain; why the run failed or timed out; the watchdog flag.
    retry_of: int | None = None
    origin_run: int | None = None
    failed_step: str | None = None
    error_class: str | None = None
    error_code: str | None = None
    stuck_reason: str | None = None
    # Named identity of the run (D-06): trigger, identity_kind, subject and
    # initiator; None for a run started before runs carried one.
    identity: dict[str, Any] | None = None
    # Correlation id of the start (PLT-19, ADR 0132); None for runs started
    # before it was kept.
    correlation_id: str | None = None
    # Why a paused run waits: the cause of its last move in the journal
    # (``unapproved``, ``connection_withdrawn``, ``retries_exhausted``, ...);
    # None unless paused.
    hold_cause: str | None = None
    # Held after the retries of its step (FL-41, ADR 0157): a person continues it.
    # Takes precedence over ``hold_cause`` in the run view.
    held: bool = False
    # What started the run: the sequence of its event, and its start key.
    trigger_event: int | None = None
    start_key: str | None = None


@dataclass(frozen=True)
class SignalTarget:
    """The run a signal that names a run is for (ADR 0238): the unfinished
    run itself or the one that continues it. ``waiting``: it waits for the
    signal now, so the signal wakes it."""

    run_id: int
    folder: str
    waiting: bool


@dataclass(frozen=True)
class RunEnding:
    """How a finished run ended, for its trace (ADR 0237): names, times and
    codes, nothing of its payload."""

    workflow: str
    folder: str
    state: str
    own_trace: str | None
    started_at: dt.datetime
    finished_at: dt.datetime
    # The run failed on its way; False for one that was cancelled.
    failed: bool
    error_class: str | None
    error_code: str | None
    # The class the failed step itself reported, more exact than its outcome.
    step_class: str | None
    # A step with tools ended because its token budget was used up.
    budget: bool = False


@dataclass(frozen=True)
class RunSummary:
    """One line of a run listing (FA-19, ``GET /runs``)."""

    run_id: int
    workflow: str
    folder: str
    deployment_digest: str
    state: str
    wait_reason: str | None
    started_at: dt.datetime
    finished: bool
    started_by: str = ""
    run_mode: str = "service"
    restricted: bool = False
    retry_of: int | None = None
    failed_step: str | None = None
    error_class: str | None = None
    stuck_reason: str | None = None
    identity: dict[str, Any] | None = None
    # When the run ended; None while it goes on (the duration of the list).
    finished_at: dt.datetime | None = None
    # The id of the step a waiting or held run stands at; None otherwise.
    at_step: str | None = None


@dataclass(frozen=True)
class FoundRun(RunSummary):
    """A run of :meth:`ExecutionLayer.find_runs`.

    ``by_itself``: an event or a schedule started it, not a person's hand. A
    run that repeats such a run keeps it, whoever asked for the repetition:
    it works on the same event. So do a chunk run and a subflow run of it, and
    so does a run whose origin can no longer be told."""

    by_itself: bool = False


# Reasons of the watchdog flag (ADR 0116).
STUCK_REASONS = ("wait_overdue", "wait_long", "queue_age")


@dataclass(frozen=True)
class HeldRun:
    """What the services need to tell of a hold (FL-41, ADR 0157): metadata,
    never run data. ``hold`` counts the holds of the run from 1."""

    run_id: int
    hold: int
    workflow: str
    folder: str
    deployment_digest: str
    step: str
    started_by: str
    origin_run: int | None = None


@dataclass(frozen=True)
class StuckRun:
    """A run the watchdog round flagged in this round."""

    run_id: int
    workflow: str
    folder: str
    reason: str
    since: dt.datetime


@dataclass(frozen=True)
class FailedRun:
    """A run that failed or timed out, for the failure handler round
    (ADR 0116). Metadata only; ``source`` is the source of its start event."""

    run_id: int
    workflow: str
    folder: str
    deployment_digest: str
    state: str
    failed_step: str | None
    error_class: str
    error_code: str | None
    started_by: str
    source: str | None
    # Key of a run flow-control started itself (a chunk, a handler run).
    start_key: str | None = None


@dataclass(frozen=True)
class FinishedRun:
    """A finished run whose payload is still kept (retention, ADR 0088)."""

    run_id: int
    workflow: str
    folder: str
    deployment_digest: str
    state: str
    finished_at: dt.datetime
    restricted: bool = False


@dataclass(frozen=True)
class JournalRow:
    source: str | None
    target: str
    cause: str
    epoch: int | None


@dataclass(frozen=True)
class ReviewRate:
    """Share of runs of a workflow that went to ``needs_review`` (AR-48, GW-68)."""

    workflow: str
    runs: int
    reviews: int

    @property
    def rate(self) -> float:
        return self.reviews / self.runs if self.runs else 0.0


@dataclass(frozen=True)
class ProviderReviewRate:
    """Share of the runs that called a provider and went to ``needs_review``
    because of one of its steps (GW-68, spec change 20)."""

    provider: str
    runs: int
    reviews: int

    @property
    def rate(self) -> float:
        return self.reviews / self.runs if self.runs else 0.0


@dataclass(frozen=True)
class Metrics:
    queue: dict[str, int] = field(default_factory=dict)
    oldest_ready_age_s: float = 0.0
    oldest_xmin_age: int = 0
    oldest_transaction_s: float = 0.0
    alerts: tuple[str, ...] = ()
    review_rates: tuple[ReviewRate, ...] = ()
    provider_review_rates: tuple[ProviderReviewRate, ...] = ()


@dataclass(frozen=True)
class AuditRow:
    """Operator action with actor and reason (AR-48, AR-22), or the start of
    a run (``run.started``, FLO-52-A1): the reason is then the way of the
    start, the detail the deployment digest and the identity kind."""

    action: str
    actor: str
    reason: str
    run_id: int | None
    scope: str | None
    detail: Any
    # When the row was written; None only for rows built outside the database.
    at: dt.datetime | None = None


# -- planning (interpreter, WP5) ------------------------------------------------


@dataclass(frozen=True)
class StepRecord:
    plan: StepPlan
    status: str
    output: Any
    error: Any


@dataclass(frozen=True)
class PlanContext:
    run_id: int
    workflow: str
    folder: str
    deployment_digest: str
    input: Any
    started_at: dt.datetime
    steps: tuple[StepRecord, ...]
    # First attempt of a run continued at its failed step (ADR 0116): what a
    # planner keeps per run, it keeps for the whole chain.
    origin_run: int | None = None


@dataclass(frozen=True)
class Extend:
    """Append these steps to the run; the first one runs next."""

    steps: tuple[StepPlan, ...]

    def __post_init__(self) -> None:
        if not self.steps:
            raise ValueError("Extend needs at least one step")


@dataclass(frozen=True)
class Complete:
    """End the run: ``succeeded`` or ``failed`` (then compensation, AR-17).
    ``notes`` are the notes of the run (ADR 0187), payload like ``output``."""

    outcome: str
    output: Any = None
    notes: Mapping[str, str] | None = None

    def __post_init__(self) -> None:
        if self.outcome not in ("succeeded", "failed"):
            raise ValueError(f"unknown outcome {self.outcome!r}")


@runtime_checkable
class Planner(Protocol):
    """Decides what a run does next once its planned steps are done.

    Called by the execution layer inside the transaction that finished the
    last planned step; it must be deterministic and side-effect free.

    A planner that keeps something per run outside that transaction may offer
    ``async def forget(run_id: int) -> None``: the layer calls it for a run it
    planned and then rolled back (a refused retry from the failed step).
    """

    async def next(self, context: PlanContext) -> Extend | Complete: ...


ON_CONFLICT = ("queue", "reject", "cancel_oldest")


# ``RunStart.told_at`` of a run nobody has entered anything into (ADR 0246).
NOBODY_ENTERED = dt.datetime(9999, 1, 1, tzinfo=dt.UTC)


@dataclass(frozen=True)
class RunStart:
    workflow: str
    folder: str
    deployment_digest: str
    input: Any = None
    run_timeout_s: float | None = None
    concurrency_key: str | None = None
    concurrency_max: int = 1
    on_conflict: str = "queue"
    # Sequence number of the accepted event that starts the run (WP7); a second
    # start with the same number returns the existing run.
    trigger_event: int | None = None
    # person_id of the person who started the run; empty for triggers and
    # service starts (SE-05: external triggers never map to a person).
    started_by: str = ""
    # run_as mode of the release (SE-01); decides the rights on run data.
    run_mode: str = "service"
    # Key of a run flow-control starts itself (ADR 0078: one run per chunk of
    # a batch); a second start with the same key returns the existing run.
    start_key: str | None = None
    # W3C traceparent of the span that starts the run (OP-29, ADR 0081).
    traceparent: str | None = None
    # At most one unfinished run per key (ADR 0116): a start with the key of
    # a run that has not ended returns that run.
    live_key: str | None = None
    # Named identity of the run (FL-14, D-06). The execution layer refuses a
    # start without one; the plain form (command socket) becomes the record.
    identity: RunIdentity | None = None
    # Correlation id of the request that starts the run (PLT-19, ADR 0132);
    # the rows of the run for the audit of the platform carry it.
    correlation_id: str | None = None
    # The run this one belongs to (ADR 0240): the parent of a subflow or the run
    # of a batch. Set by flow-control, never from an event; 0: not known.
    above_run: int | None = None
    # Up to which moment the releases of debug were known to who entered the
    # input (ADR 0246). Set by flow-control alone; None: not told, or not known.
    told_at: dt.datetime | None = None
    # The earlier run whose input this one starts with again: the least state
    # of it and the runs above it counts.
    data_of: int | None = None

    def __post_init__(self) -> None:
        if self.identity is not None:
            object.__setattr__(self, "identity", RunIdentity.of(self.identity))
            self._check_identity(self.identity)
        if not _DIGEST.match(self.deployment_digest):
            raise ValueError("deployment_digest must be sha256:<64 hex> (AR-05)")
        if not self.workflow or not self.folder:
            raise ValueError("workflow and folder are required")
        if self.run_mode not in RUN_MODES:
            raise ValueError(f"unknown run mode {self.run_mode!r}")
        if self.start_key is not None and not 1 <= len(self.start_key.encode()) <= 200:  # noqa: PLR2004
            raise ValueError("start_key has 1 to 200 bytes")
        if self.live_key is not None and not 1 <= len(self.live_key.encode()) <= 200:  # noqa: PLR2004
            raise ValueError("live_key has 1 to 200 bytes")
        if self.traceparent is not None and not _TRACEPARENT.match(self.traceparent):
            raise ValueError("traceparent must be a W3C trace context of version 00")
        if self.trigger_event is not None and self.trigger_event < 1:
            raise ValueError("trigger_event starts at 1")
        if self.correlation_id is not None and not _CORRELATION.fullmatch(self.correlation_id):
            raise ValueError("correlation_id has 1 to 64 of A-Z, a-z, 0-9 and '-'")
        if self.on_conflict not in ON_CONFLICT:
            raise ValueError(f"unknown on_conflict {self.on_conflict!r}")
        if self.concurrency_max < 1:
            raise ValueError("concurrency max starts at 1")

    def _check_identity(self, identity: RunIdentity) -> None:
        """The identity agrees with the run mode and, for a person, with the
        person who started the run; nothing else may act in the run."""
        expected = {"caller": "person", "owner": "person", "service": "service"}.get(self.run_mode)
        if identity.identity_kind != expected:
            raise ValueError(f"run mode {self.run_mode!r} does not act as {identity.identity_kind}")
        if identity.identity_kind == "person" and identity.subject != self.started_by:
            raise ValueError("a person run acts as the person in started_by")


RUN_MODES = ("caller", "approver", "service", "owner")


def check_scope(scope: str) -> str:
    if not _SCOPE.match(scope):
        raise ValueError(f"invalid kill switch scope {scope!r}")
    return scope


@runtime_checkable
class ExecutionLayer(Protocol):
    """Operations of ``flow-control`` on runs; every write is fenced by the epoch."""

    async def enqueue(self, plan: RunPlan) -> int: ...

    async def claim(
        self,
        worker: str,
        slots: int,
        workflow_limit: int = WORKFLOW_CONCURRENCY,
        *,
        pool: str = DEFAULT_POOL,
        limits: dict[str, int] | None = None,
        worker_limit: int = WORKER_CONCURRENCY,
    ) -> list[Claim]: ...

    async def mark(self, claim: Claim) -> None: ...

    async def heartbeat(self, claim: Claim) -> HeartbeatStatus: ...

    async def report(
        self,
        claim: Claim,
        outcome: Outcome,
        output: Any = None,
        retry_after: float | None = None,
    ) -> None: ...

    async def reap(self, gap_s: float = 0.0) -> int: ...

    async def wake_due(self) -> int: ...

    async def start(self, start: RunStart) -> int: ...

    async def resume(
        self, run_id: int, *, started_by: str = "", traceparent: str | None = None
    ) -> int: ...

    async def failures(self, limit: int = 100, *, after: int = 0) -> list[FailedRun]: ...

    async def notice_failure(
        self,
        run_id: int,
        outcome: str,
        *,
        handler: str | None = None,
        handler_run: int | None = None,
    ) -> bool: ...

    async def flag_stuck(
        self, *, overdue_s: float, long_wait_s: Mapping[str, float], queue_age_s: float
    ) -> list[StuckRun]: ...

    async def stuck_counts(self) -> dict[str, int]: ...

    async def entered(self, run_id: int, told_at: dt.datetime | None) -> None: ...

    async def forget_told(self) -> None: ...

    async def signal(
        self,
        run_id: int,
        kind: str,
        output: Any = None,
        position: int | None = None,
        *,
        told_at: dt.datetime | None = None,
    ) -> None: ...

    async def waits(self, reason: str, limit: int = 500) -> list[WaitView]: ...

    async def set_wait_due(self, run_id: int, position: int, due_at: dt.datetime) -> bool: ...

    async def deliver_signal(
        self,
        name: str,
        correlation: str,
        payload: Any = None,
        workflow: str | None = None,
        *,
        run_id: int | None = None,
        person: str | None = None,
        told_at: dt.datetime | None = None,
    ) -> list[int]: ...

    async def signal_target(
        self, run_id: int, name: str, correlation: str, *, workflow: str, person: str
    ) -> SignalTarget | None: ...

    async def cancel(
        self, run_id: int, actor: str | None = None, reason: str | None = None
    ) -> None: ...

    async def kill_switches(self) -> list[str]: ...

    async def set_kill_switch(
        self, scope: str, on: bool, reason: str | None = None, actor: str | None = None
    ) -> int: ...

    async def token_expired(self, run_id: int, keep_lease: bool = True) -> None: ...

    async def hold_unapproved(self, run_id: int) -> None: ...

    async def release_unapproved(self) -> int: ...

    async def hold_withdrawn(self, run_id: int) -> None: ...

    async def release_withdrawn(self, after_s: float) -> int: ...

    async def reauthenticated(self, run_id: int) -> None: ...

    async def revoke_identity(self, subject: str) -> list[int]: ...

    async def hold_after_restore(self) -> dict[str, list[int]]: ...

    async def release_after_restore(self, subject: str) -> list[int]: ...

    async def restore_held_subjects(self) -> list[str]: ...

    async def hold_revoked(self, run_id: int, *, restore: bool = False) -> None: ...

    async def identity_revoked(self, run_id: int) -> bool: ...

    async def run_identity(self, run_id: int) -> tuple[str | None, str | None, bool]: ...

    async def resolve_review(
        self,
        run_id: int,
        decision: ReviewDecision,
        actor: str | None = None,
        reason: str | None = None,
    ) -> None: ...

    async def continue_held(self, run_id: int, actor: str, reason: str) -> None: ...

    async def time_out(self, run_id: int) -> None: ...

    async def compensation_result(self, run_id: int, ok: bool) -> None: ...

    async def run(self, run_id: int) -> RunView: ...

    async def journal(self, run_id: int) -> list[JournalRow]: ...

    async def metrics(self) -> Metrics: ...

    async def audit(
        self,
        run_id: int | None = None,
        *,
        limit: int | None = None,
        action: str | None = None,
        actors: Collection[str] | None = None,
        since: dt.datetime | None = None,
        until: dt.datetime | None = None,
    ) -> list[AuditRow]: ...

    async def compensating(self, limit: int = 100) -> list[int]: ...

    async def claim_compensation(
        self, worker: str, pool: str = DEFAULT_POOL
    ) -> CompensationClaim | None: ...

    async def mark_compensation(self, claim: CompensationClaim) -> None: ...

    async def heartbeat_compensation(self, claim: CompensationClaim) -> HeartbeatStatus: ...

    async def report_compensation(self, claim: CompensationClaim, ok: bool) -> None: ...

    # -- data-subject rights and retention (DS-09, DS-02; ADR 0087, 0088) ----------

    async def find_runs(
        self,
        *,
        started_by: str | None = None,
        values: tuple[str, ...] = (),
        limit: int = 500,
        before: int | None = None,
    ) -> list[FoundRun]: ...

    async def erase_run(self, run_id: int, *, actor: str, reason: str) -> bool: ...

    async def restrict_run(self, run_id: int, on: bool, *, actor: str, reason: str) -> None: ...

    async def restricted_among(self, run_ids: Iterable[int]) -> frozenset[int]: ...

    async def expired_runs(
        self, finished_before: dt.datetime, *, after: int = 0, limit: int = 500
    ) -> list[FinishedRun]: ...

    async def drop_runs(self, finished_before: dt.datetime, limit: int = 1000) -> list[int]: ...
