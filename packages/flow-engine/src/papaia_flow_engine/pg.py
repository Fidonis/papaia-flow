"""PostgreSQL implementation of the execution layer (ADR 0005, 0006).

Every operation is one transaction that first checks the leadership epoch
(OP-116). State changes go through ``_move``; the database adds the journal
row and rejects transitions outside part 1.3 and writes to finished runs
(AR-04). The step attempt follows the executable model (AR-26): claim with a
new fence, attempt mark directly before the call under a valid lease, report
under the same fence.

Planned runs (``start``, ADR 0029) grow step by step: when the planned steps
are done, the :class:`Planner` is asked in the same transaction for the next
steps or the end of the run. Operator actions are written to an append-only
audit with actor and reason (AR-48).
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import random
import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, ClassVar, Protocol

import asyncpg

from papaia_flow_engine import ops
from papaia_flow_engine.interface import (
    CONCURRENCY_LIMITS,
    DEFAULT_POOL,
    LEASE_S,
    NOBODY_ENTERED,
    WORKER_CONCURRENCY,
    WORKFLOW_CONCURRENCY,
    AuditRow,
    Claim,
    CompensationClaim,
    Complete,
    ConcurrencyLimitError,
    DeferredError,
    Extend,
    FailedRun,
    FencedError,
    FinishedRun,
    FoundRun,
    HeartbeatStatus,
    HeldRun,
    InvalidTransitionError,
    JournalRow,
    Metrics,
    NotLeaderError,
    PlanContext,
    Planner,
    ProviderReviewRate,
    ResumeRefusedError,
    ReviewDecision,
    ReviewRate,
    RunEnding,
    RunNotFoundError,
    RunPlan,
    RunStart,
    RunSummary,
    RunView,
    SignalTarget,
    StepPlan,
    StepRecord,
    StepView,
    StuckRun,
    WaitView,
    check_scope,
)
from papaia_flow_engine.retry import (
    NOT_SENT_MAX,
    Action,
    Outcome,
    backoff_seconds,
    decide,
    not_sent_pause,
)
from papaia_flow_engine.run_identity import MISSING, RunIdentity, RunIdentityError, for_run

XMIN_AGE_ALERT = 1_000_000
TRANSACTION_AGE_ALERT_S = 300.0
# GW-68: alert above 1 % of the runs of a workflow in 24 h, from 5 reviews on.
REVIEW_RATE_ALERT = 0.01
REVIEW_RATE_MIN_CASES = 5
REVIEW_RATE_WINDOW = dt.timedelta(hours=24)

_CLAIM_ROUNDS = 8
_CANCELLABLE = ("queued", "running", "waiting", "paused", "needs_reauth", "needs_review")
# States a run can be continued from at its failed step (ADR 0116).
_RESUMABLE = ("failed", "cancelled", "timed_out")
# Steps behind which a run of its own stands (subflow, batch): what did not
# succeed there cannot be planned again without a second child.
_RUNS_OF_RUNS = ("subflow", "batch")
_ERROR_CLASS_MAX = 64
_SUBJECT_MAX = 255
_ERROR_CODE_MAX = 100
# The shape of a code of the error catalogue (scripts/check_error_catalogue.py).
_ERROR_CODE = re.compile(r"FLOW-[A-Z0-9]+(?:-[A-Z0-9]+)+")
_ERROR_CODE_OTHER = "other"


# A run of the workflow $4 the person $5 started; a run that acts as a person
# acts as this one (ADR 0238).
_RUN_OF_PERSON = (
    "r.workflow = $4 AND r.started_by = $5"
    " AND (r.identity_kind IS DISTINCT FROM 'person' OR r.subject = $5)"
)
# The run waits for the signal $2, alone or as one of several, with the
# correlation $3.
_WAITS_FOR = (
    "r.wait_reason = 'signal'"
    " AND r.steps -> r.position -> 'config' ->> 'correlation' = $3"
    " AND (r.steps -> r.position -> 'config' ->> 'signal' = $2"
    "  OR r.steps -> r.position -> 'config' -> 'signals' ? $2)"
)


@dataclass(frozen=True)
class _Seed:
    """The step records a continued run starts with (ADR 0116)."""

    retry_of: int
    origin_run: int
    plan_time: dt.datetime
    plans: list[Any]  # the stored plan documents, unchanged
    outputs: list[Any]


@dataclass
class _Run:
    run_id: int
    workflow: str
    folder: str
    state: str
    position: int
    wait_reason: str | None
    steps: list[StepPlan]
    compensation_pending: list[str] = field(default_factory=list)
    compensated: list[str] = field(default_factory=list)
    planned: bool = False
    concurrency_key: str | None = None
    traceparent: str | None = None
    own_trace: str | None = None
    origin_run: int | None = None

    @property
    def step(self) -> StepPlan:
        return self.steps[self.position]

    @property
    def step_id(self) -> str | None:
        return self.steps[self.position].id if self.position < len(self.steps) else None


# Receives an operator action in its transaction: connection, action, actor,
# run id and scope. Reason and detail stay in ``flow_exec.audit``.
AuditForward = Callable[[asyncpg.Connection, str, str, int | None, str | None], Awaitable[None]]
# Called with (connection, run id, start) inside the transaction that creates a run.
StartForward = Callable[[asyncpg.Connection, int, RunStart], Awaitable[None]]
# Whether a run may have a trace of its own (ADR 0237, ADR 0240), asked in the
# transaction that creates it or takes its next step. It must not raise.


class OwnTraces(Protocol):
    async def starts(self, con: asyncpg.Connection, start: RunStart) -> bool: ...

    async def goes_on(self, con: asyncpg.Connection, run_id: int) -> bool: ...


# Called with the run id once the transaction that ended the run is committed;
# it must not wait or raise.
FinishedForward = Callable[[int], None]
# Called with the connection and the held run inside the transaction that
# holds it (FL-41): the services record the notice to the responsible person.
HoldForward = Callable[[asyncpg.Connection, HeldRun], Awaitable[object]]
HELD_REASON = "retries_exhausted"
# The row of a new run in the run audit (FLO-52-A1) and the way of a run that
# continues another one at its failed step; the other ways are the triggers.
START_ACTION = "run.started"
RETRY_WAY = "retry"
# What the run view says about a held run (modul-flow, error catalogue).
TARGET_UNREACHABLE = "FLOW-TARGET-UNREACHABLE"
MODEL_UNREACHABLE = "FLOW-MODEL-UNREACHABLE"


# Whether an event or a schedule started the run ``r``. An input with
# ``flowsubscription`` is the event of a subscription, also in a repetition by
# hand: the answer is yes and no parent is looked up. The parent of a chunk or
# subflow run is taken from the input Flow built, and is an older run. One gone,
# or erased where a repetition by hand cannot be told from a start by hand,
# leaves it open: then the answer is yes, and a person looks at the run. So
# does the run of a failure workflow, which tells of another run.
_BY_ITSELF = (
    "(WITH RECURSIVE up AS ("
    " SELECT r.run_id, r.input, r.trigger_kind, true AS there, false AS erased"
    " UNION ALL"
    " SELECT p.run_id, p.input, p.trigger_kind, p.run_id IS NOT NULL, p.erased_at IS NOT NULL"
    " FROM (SELECT up.run_id, CASE WHEN up.input #>> '{parent,run_id}' ~ '^[1-9][0-9]{0,17}$'"
    "   THEN (up.input #>> '{parent,run_id}')::bigint END AS parent FROM up"
    "  WHERE up.there AND NOT up.input ? 'flowsubscription' AND up.input ->> 'source'"
    "   IN ('urn:papaia:flow:batch', 'urn:papaia:flow:subflow')) AS c"
    " LEFT JOIN flow_exec.runs p ON p.run_id = c.parent AND p.run_id < c.run_id)"
    " SELECT bool_or(NOT up.there"
    "  OR coalesce(up.trigger_kind IN ('event', 'schedule'), false)"
    "  OR coalesce(up.input ? 'flowsubscription', false)"
    "  OR coalesce(up.input ->> 'source' = 'urn:papaia:flow:failure', false)"
    "  OR (up.erased AND coalesce(up.trigger_kind, 'manual') = 'manual'))"
    " FROM up)"
)


def _new_trace() -> str:
    """A random trace id and the id of the root span of a run, never those of
    a caller or an event: two runs of one event would share them (ADR 0237)."""
    return f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01"


async def restricted_runs(
    con: asyncpg.Connection | asyncpg.Pool, run_ids: Iterable[int]
) -> frozenset[int]:
    """The runs of ``run_ids`` whose processing is restricted (Art. 18), read
    on ``con``: a caller in a transaction needs no second connection."""
    rows = await con.fetch(
        "SELECT run_id FROM flow_exec.runs WHERE run_id = ANY($1::bigint[]) AND restricted",
        list(run_ids),
    )
    return frozenset(r["run_id"] for r in rows)


class PgExecutionLayer:
    def __init__(
        self,
        pool: asyncpg.Pool,
        epoch: int,
        *,
        lease_s: float = LEASE_S,
        rng: random.Random | None = None,
        xmin_age_alert: int = XMIN_AGE_ALERT,
        transaction_age_alert_s: float = TRANSACTION_AGE_ALERT_S,
        planner: Planner | None = None,
    ) -> None:
        self._planner = planner
        self._pool = pool
        self.epoch = epoch
        self._lease_span = dt.timedelta(seconds=lease_s)
        self._rng = rng or random.Random()  # noqa: S311 - jitter only
        self._xmin_age_alert = xmin_age_alert
        self._transaction_age_alert_s = transaction_age_alert_s
        # Called with (connection, action, actor, run_id, scope) inside the
        # transaction of every operator action; the services hand the action
        # on to the audit of the platform when they run in its stack.
        self.audit_forward: AuditForward | None = None
        # Called inside the transaction of every new run (FLO-52-A1, ADR
        # 0132); ``new_correlation`` gives a run started without a
        # correlation id its own, so every row of the run carries one.
        self.start_forward: StartForward | None = None
        self.new_correlation: Callable[[], str] | None = None
        # Called inside the transaction of every hold (FL-41, ADR 0157).
        self.on_hold: HoldForward | None = None
        # Called after the commit that ends a run (ADR 0237). The runs ended
        # by a transaction are kept under its connection until then.
        self.on_finished: FinishedForward | None = None
        self._ended: dict[int, list[int]] = {}
        # Which runs get a trace of their own; None without an OTLP endpoint.
        self.own_traces: OwnTraces | None = None

    # -- transaction and helpers ----------------------------------------------

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[asyncpg.Connection]:
        ended: list[int] = []
        async with self._pool.acquire() as con:
            self._ended[id(con)] = ended
            try:
                async with con.transaction():
                    current = await con.fetchval(
                        "SELECT epoch FROM flow_exec.leadership WHERE id = 1 FOR SHARE"
                    )
                    if current != self.epoch:
                        raise NotLeaderError(
                            f"epoch {self.epoch} is not the current epoch {current}"
                        )
                    await con.execute(
                        "SELECT set_config('flow_exec.epoch', $1, true)", str(self.epoch)
                    )
                    yield con
            finally:
                del self._ended[id(con)]
        if self.on_finished is not None:
            for run_id in ended:
                self.on_finished(run_id)

    @staticmethod
    async def _clock(con: asyncpg.Connection) -> dt.datetime:
        now: dt.datetime = await con.fetchval("SELECT clock_timestamp()")
        return now

    async def _load(self, con: asyncpg.Connection, run_id: int) -> _Run:
        # Lock order everywhere: queue row, then run row (no deadlocks).
        await con.execute("SELECT 1 FROM flow_exec.queue WHERE run_id = $1 FOR UPDATE", run_id)
        row = await con.fetchrow(
            "SELECT run_id, workflow, folder, state, position, wait_reason, steps,"
            " compensation_pending, compensated, finished_at, planned, concurrency_key,"
            " traceparent, own_trace, origin_run FROM flow_exec.runs WHERE run_id = $1"
            " FOR UPDATE",
            run_id,
        )
        if row is None:
            raise RunNotFoundError(str(run_id))
        if row["finished_at"] is not None:
            raise InvalidTransitionError(f"run {run_id} is finished in state {row['state']}")
        return _Run(
            run_id=row["run_id"],
            workflow=row["workflow"],
            folder=row["folder"],
            state=row["state"],
            position=row["position"],
            wait_reason=row["wait_reason"],
            steps=[StepPlan.from_json(s) for s in row["steps"]],
            compensation_pending=list(row["compensation_pending"]),
            compensated=list(row["compensated"]),
            planned=row["planned"],
            concurrency_key=row["concurrency_key"],
            traceparent=row["traceparent"],
            own_trace=row["own_trace"],
            origin_run=row["origin_run"],
        )

    async def _own_trace(self, con: asyncpg.Connection, run: _Run) -> None:
        """Give ``run`` its own trace if it was created without an OTLP
        endpoint. Once drawn it stays, whoever claims the next step."""
        if self.own_traces is None or run.own_trace is not None:
            return
        if await self.own_traces.goes_on(con, run.run_id):
            run.own_trace = _new_trace()
            await con.execute(
                "UPDATE flow_exec.runs SET own_trace = $2 WHERE run_id = $1",
                run.run_id,
                run.own_trace,
            )

    @staticmethod
    async def _failure(con: asyncpg.Connection, run: _Run, step_id: str | None, error: Any) -> None:
        """Why the run fails or times out, written before it ends: the step,
        the error class and the code of the error if it names one (ADR 0116).
        The row in ``failure_notices`` hands the run to the handler round."""
        kind, code = "failed", None
        if isinstance(error, dict):
            kind = str(error.get("class") or "failed")
            detail = error.get("detail")
            raw = error.get("code")
            if raw is None and isinstance(detail, dict):
                raw = detail.get("code")
            if raw is not None:
                # What a provider names is foreign text and can hold data of
                # the run; run metadata and the event of the failure handler
                # keep a code of the error catalogue or the fixed value.
                listed = isinstance(raw, str) and len(raw) <= _ERROR_CODE_MAX
                code = raw if listed and _ERROR_CODE.fullmatch(raw) else _ERROR_CODE_OTHER
        await con.execute(
            "UPDATE flow_exec.runs SET failed_step = $2, error_class = $3, error_code = $4"
            " WHERE run_id = $1",
            run.run_id,
            step_id,
            kind[:_ERROR_CLASS_MAX],
            code,
        )
        await con.execute(
            "INSERT INTO flow_exec.failure_notices (run_id) VALUES ($1) ON CONFLICT DO NOTHING",
            run.run_id,
        )

    @staticmethod
    async def _move(
        con: asyncpg.Connection, run: _Run, target: str, cause: str, wait_reason: str | None = None
    ) -> None:
        await con.execute("SELECT set_config('flow_exec.cause', $1, true)", cause)
        await con.execute(
            "UPDATE flow_exec.runs SET state = $2, wait_reason = $3,"
            " held_reason = CASE WHEN $2 = 'paused' THEN held_reason END WHERE run_id = $1",
            run.run_id,
            target,
            wait_reason if target == "waiting" else None,
        )
        run.state = target
        run.wait_reason = wait_reason if target == "waiting" else None

    @staticmethod
    async def _step_set(con: asyncpg.Connection, run: _Run, sql_set: str, *args: Any) -> None:
        await con.execute(
            f"UPDATE flow_exec.step_states SET {sql_set} WHERE run_id = $1 AND idx = $2",  # noqa: S608 - fixed fragments
            run.run_id,
            run.position,
            *args,
        )

    async def _queue_ready(self, con: asyncpg.Connection, run: _Run, pause_s: float = 0.0) -> None:
        """Ready for a worker, after ``pause_s``: a claim takes due rows only."""
        step = run.step
        await con.execute(
            "UPDATE flow_exec.queue SET state = 'ready', idx = $2,"
            " due_at = clock_timestamp() + make_interval(secs => $7::float8),"
            " lease_until = NULL, fence = NULL, worker = NULL, marked = false, deadline = NULL,"
            " provider = $3, capability = $4, pool = $5, limit_keys = $6 WHERE run_id = $1",
            run.run_id,
            run.position,
            step.provider,
            step.capability,
            step.pool,
            list(step.limit_keys()),
            pause_s,
        )

    @staticmethod
    async def _queue_hold(con: asyncpg.Connection, run: _Run, keep_lease: bool = False) -> None:
        """Not assignable (paused, re-authentication, review, compensation).

        A pause or an expired token keeps a running lease: the worker may
        finish its call and report once the run continues (OP-92).
        """
        await con.execute(
            "UPDATE flow_exec.queue SET state = 'held', lease_until = NULL, fence = NULL,"
            " worker = NULL, marked = false WHERE run_id = $1 AND (state <> 'leased' OR NOT $2)",
            run.run_id,
            keep_lease,
        )

    @staticmethod
    async def _queue_wait(con: asyncpg.Connection, run: _Run, seconds: float | None) -> None:
        await con.execute(
            "UPDATE flow_exec.queue SET state = 'waiting', idx = $2, lease_until = NULL,"
            " fence = NULL, worker = NULL, marked = false, deadline = NULL,"
            " due_at = CASE WHEN $3::float8 IS NULL THEN NULL"
            "  ELSE clock_timestamp() + make_interval(secs => $3::float8) END"
            " WHERE run_id = $1",
            run.run_id,
            run.position,
            seconds,
        )

    async def _finish(self, con: asyncpg.Connection, run: _Run) -> None:
        await con.execute(
            "UPDATE flow_exec.runs SET finished_at = clock_timestamp(),"
            " compensation_pending = $2, compensated = $3, stuck_reason = NULL,"
            " stuck_since = NULL WHERE run_id = $1",
            run.run_id,
            run.compensation_pending,
            run.compensated,
        )
        self._ended[id(con)].append(run.run_id)
        await con.execute("DELETE FROM flow_exec.queue WHERE run_id = $1", run.run_id)
        if run.concurrency_key is not None:
            await self._admit(con, run.concurrency_key)

    async def _admit(self, con: asyncpg.Connection, key: str) -> None:
        """Admit the oldest run waiting for a slot of ``key`` (FA-04 ``queue``)."""
        row = await con.fetchrow(
            "SELECT run_id, concurrency_max FROM flow_exec.runs WHERE concurrency_key = $1"
            " AND finished_at IS NULL AND NOT admitted ORDER BY run_id LIMIT 1",
            key,
        )
        if row is None:
            return
        if await self._active(con, key) >= row["concurrency_max"]:
            return
        run = await self._load(con, row["run_id"])
        await con.execute("UPDATE flow_exec.runs SET admitted = true WHERE run_id = $1", run.run_id)
        await self._advance(con, run, "admitted")

    @staticmethod
    async def _active(con: asyncpg.Connection, key: str) -> int:
        n: int = await con.fetchval(
            "SELECT count(*) FROM flow_exec.runs WHERE concurrency_key = $1"
            " AND finished_at IS NULL AND admitted",
            key,
        )
        return n

    async def _context(self, con: asyncpg.Connection, run: _Run) -> PlanContext:
        row = await con.fetchrow(
            # A continued run is planned with the start time of its first
            # attempt, so the replay computes what it computed there.
            "SELECT deployment_digest, input, coalesce(plan_time, created_at) AS created_at,"
            " origin_run FROM flow_exec.runs WHERE run_id = $1",
            run.run_id,
        )
        states = await con.fetch(
            "SELECT idx, status, output, error FROM flow_exec.step_states"
            " WHERE run_id = $1 ORDER BY idx",
            run.run_id,
        )
        return PlanContext(
            run_id=run.run_id,
            workflow=run.workflow,
            folder=run.folder,
            deployment_digest=row["deployment_digest"],
            input=row["input"],
            started_at=row["created_at"],
            steps=tuple(
                StepRecord(run.steps[s["idx"]], s["status"], s["output"], s["error"])
                for s in states
            ),
            origin_run=row["origin_run"],
        )

    async def _advance(
        self,
        con: asyncpg.Connection,
        run: _Run,
        cause: str,
        decision: Extend | Complete | None = None,
    ) -> None:
        """Ask the planner what follows the planned steps (ADR 0029)."""
        assert self._planner is not None  # noqa: S101 - planned runs need a planner
        if decision is None:
            decision = await self._planner.next(await self._context(con, run))
        if isinstance(decision, Extend):
            ids = {s.id for s in run.steps}
            new_ids = [s.id for s in decision.steps]
            if len(set(new_ids)) != len(new_ids) or ids & set(new_ids):
                raise InvalidTransitionError(f"planner repeated a step id of run {run.run_id}")
            first = len(run.steps)
            run.steps.extend(decision.steps)
            await con.execute(
                "UPDATE flow_exec.runs SET steps = steps || $2::jsonb WHERE run_id = $1",
                run.run_id,
                [s.to_json() for s in decision.steps],
            )
            await con.executemany(
                "INSERT INTO flow_exec.step_states (run_id, idx) VALUES ($1, $2)",
                [(run.run_id, i) for i in range(first, len(run.steps))],
            )
            if run.state not in ("running", "queued"):
                await self._move(con, run, "running", cause)
            await self._queue_ready(con, run)
            return
        assert isinstance(decision, Complete)  # noqa: S101
        await con.execute(
            "UPDATE flow_exec.runs SET output = $2, notes = $3 WHERE run_id = $1",
            run.run_id,
            decision.output,
            dict(decision.notes) if decision.notes else None,
        )
        if decision.outcome == "succeeded":
            if run.state not in ("running", "needs_review"):
                await self._move(con, run, "running", cause)
            await self._move(con, run, "succeeded", cause)
            await self._finish(con, run)
            return
        if run.state != "running":
            await self._move(con, run, "running", cause)
        out = decision.output if isinstance(decision.output, dict) else {}
        step_id = out.get("step")
        await self._failure(
            con,
            run,
            str(step_id) if step_id else None,
            out.get("error") or {"class": "ended_failed" if "outcome" in out else "failed"},
        )
        await self._end(con, run, "failed", cause)

    async def _step_done(
        self, con: asyncpg.Connection, run: _Run, cause: str, status: str = "succeeded"
    ) -> None:
        await self._step_set(con, run, f"status = '{status}'")
        run.position += 1
        await con.execute(
            "UPDATE flow_exec.runs SET position = $2 WHERE run_id = $1", run.run_id, run.position
        )
        last = run.position == len(run.steps)
        if last and run.planned:
            await self._advance(con, run, cause)
            return
        if run.state != "running":
            if last and run.state == "needs_review":
                await self._move(con, run, "succeeded", cause)
                await self._finish(con, run)
                return
            await self._move(con, run, "running", cause)
        if last:
            await self._move(con, run, "succeeded", cause)
            await self._finish(con, run)
            return
        await self._queue_ready(con, run)

    async def _unclear(
        self, con: asyncpg.Connection, run: _Run, cause: str, output: Any = None
    ) -> None:
        """The outcome of a call is unknown: the target may have acted.

        An ``at_most_once`` step goes to review; a repeatable one is sent
        again while it has attempts. After the last one a declared error path
        runs for a ``safe`` step only, which changes nothing at its target.
        An ``idempotent`` step is held even then: its error path would treat
        a write as failed that may have happened (ADR 0157).
        """
        if run.step.repeatability == "at_most_once":
            await self._step_set(con, run, "status = 'unclear', reviewed = true")
            await self._move(con, run, "needs_review", cause)
            await self._queue_hold(con, run)
            return
        attempts: int = await con.fetchval(
            "SELECT attempts FROM flow_exec.step_states WHERE run_id = $1 AND idx = $2",
            run.run_id,
            run.position,
        )
        if attempts < run.step.max_attempts:
            await self._step_set(con, run, "status = 'pending'")
            await self._queue_ready(con, run)
            return
        error: dict[str, Any] = {"class": Outcome.UNKNOWN_OUTCOME.value}
        if run.planned and run.step.on_failure == "continue" and run.step.repeatability == "safe":
            # try/catch or on_error: continue; the planner decides (FLO-31-A4).
            await self._step_set(con, run, "error = $3", error | {"detail": output})
            await self._step_done(con, run, cause, status="failed")
            return
        # The idempotency key keeps a repeat harmless, but the attempts of the
        # step are used: a person continues (FL-41).
        await self._hold(con, run, error)

    async def _not_sent(self, con: asyncpg.Connection, run: _Run, output: Any) -> None:
        """The call never reached the target: the attempt does not count.

        It is sent again after a growing pause. After ``NOT_SENT_MAX`` of them
        a declared error path runs, for a write as well, as long as no call of
        the step was sent before (ADR 0157, addendum 2). Without an error path
        the step goes on trying, so a run survives the restart of a service.
        """
        await self._step_set(
            con, run, "status = 'pending', not_sent = not_sent + 1, attempts = attempts - 1"
        )
        state = await con.fetchrow(
            "SELECT s.attempts, s.not_sent, r.holds FROM flow_exec.step_states s"
            " JOIN flow_exec.runs r USING (run_id) WHERE s.run_id = $1 AND s.idx = $2",
            run.run_id,
            run.position,
        )
        assert state is not None  # noqa: S101 - the step was just updated
        # An earlier call may have acted: one of this step, one before the run
        # was held, or one of the run this one continues with the same key.
        untouched = (
            state["attempts"] == 0 and state["holds"] == 0 and run.origin_run in (None, run.run_id)
        )
        if (
            state["not_sent"] >= NOT_SENT_MAX
            and run.planned
            and run.step.on_failure == "continue"
            and (untouched or run.step.repeatability == "safe")
        ):
            await self._step_set(
                con, run, "error = $3", {"class": Outcome.NOT_SENT.value, "detail": output}
            )
            await self._step_done(con, run, "report", status="failed")
            return
        await self._queue_ready(con, run, not_sent_pause(state["not_sent"], self._rng))

    async def _hold(self, con: asyncpg.Connection, run: _Run, error: dict[str, Any]) -> None:
        """Held after the retries of its step (FL-41, FLO-31-A1; ADR 0157).

        The step stays pending with its error; the run pauses with
        ``held_reason`` and no lease and tells the responsible person once.
        It is no failure: no failure handler starts and nothing compensates.
        """
        step = run.step
        code = MODEL_UNREACHABLE if step.model else TARGET_UNREACHABLE
        await self._step_set(con, run, "status = 'pending', error = $3", error)
        await self._move(con, run, "paused", HELD_REASON)
        row = await con.fetchrow(
            "UPDATE flow_exec.runs SET held_reason = $2, holds = holds + 1, failed_step = $3,"
            " error_class = $4, error_code = $5 WHERE run_id = $1"
            " RETURNING holds, deployment_digest, started_by",
            run.run_id,
            HELD_REASON,
            step.id,
            str(error.get("class") or "failed")[:_ERROR_CLASS_MAX],
            code,
        )
        await self._queue_hold(con, run)
        if self.on_hold is not None:
            held = HeldRun(
                run_id=run.run_id,
                hold=row["holds"],
                workflow=run.workflow,
                folder=run.folder,
                deployment_digest=row["deployment_digest"],
                step=step.id,
                started_by=row["started_by"],
                origin_run=run.origin_run,
            )
            await self.on_hold(con, held)

    async def _end(self, con: asyncpg.Connection, run: _Run, target: str, cause: str) -> None:
        """failed or cancelled, then compensation in reverse order (AR-17)."""
        rows = await con.fetch(
            "SELECT idx FROM flow_exec.step_states WHERE run_id = $1 AND status = 'succeeded'"
            " ORDER BY idx",
            run.run_id,
        )
        done = {r["idx"] for r in rows}
        await self._move(con, run, target, cause)
        run.compensation_pending = [
            s.id for i, s in enumerate(run.steps) if s.compensation and i in done
        ]
        if not run.compensation_pending:
            await self._finish(con, run)
            return
        await self._move(con, run, "compensating", cause)
        await con.execute(
            "UPDATE flow_exec.runs SET compensation_pending = $2 WHERE run_id = $1",
            run.run_id,
            run.compensation_pending,
        )
        await con.execute(
            "UPDATE flow_exec.queue SET state = 'held', lease_until = NULL, fence = NULL,"
            " worker = NULL, marked = false WHERE run_id = $1",
            run.run_id,
        )

    async def _leased_row(self, con: asyncpg.Connection, claim: Claim) -> asyncpg.Record:
        row = await con.fetchrow(
            "SELECT *, lease_until > clock_timestamp() AS valid FROM flow_exec.queue"
            " WHERE run_id = $1 FOR UPDATE",
            claim.run_id,
        )
        if (
            row is None
            or row["state"] != "leased"
            or row["fence"] != claim.fence
            or not row["valid"]
        ):
            raise FencedError(f"claim {claim.run_id}/{claim.fence} is no longer valid")
        return row

    # -- runs -------------------------------------------------------------------

    async def enqueue(self, plan: RunPlan) -> int:
        async with self._tx() as con:
            await con.execute("SELECT set_config('flow_exec.cause', 'created', true)")
            run_id: int = await con.fetchval(
                "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps, deadline)"
                " VALUES ($1, $2, $3, $4, CASE WHEN $5::float8 IS NULL THEN NULL"
                "  ELSE clock_timestamp() + make_interval(secs => $5::float8) END)"
                " RETURNING run_id",
                plan.workflow,
                plan.folder,
                plan.deployment_digest,
                [s.to_json() for s in plan.steps],
                plan.run_timeout_s,
            )
            await con.executemany(
                "INSERT INTO flow_exec.step_states (run_id, idx) VALUES ($1, $2)",
                [(run_id, i) for i in range(len(plan.steps))],
            )
            first = plan.steps[0]
            await con.execute(
                "INSERT INTO flow_exec.queue (run_id, idx, folder, workflow, provider, capability,"
                " pool, limit_keys, state, due_at)"
                " VALUES ($1, 0, $2, $3, $4, $5, $6, $7, 'ready', clock_timestamp())",
                run_id,
                plan.folder,
                plan.workflow,
                first.provider,
                first.capability,
                first.pool,
                list(first.limit_keys()),
            )
            return run_id

    async def start(self, start: RunStart) -> int:
        """Start a planned run; the planner gives its first steps (ADR 0029).

        Concurrency of the workflow (FA-04): with ``reject`` a full key raises
        :class:`ConcurrencyLimitError`; ``cancel_oldest`` cancels the oldest
        running run of the key; ``queue`` keeps the run unadmitted until a
        run of the key ends.

        A start without a named identity creates no run (FL-14, D-06): it
        raises :class:`RunIdentityError` before the database is touched.
        """
        if start.identity is None:
            raise RunIdentityError(MISSING, "no run identity")
        if self._planner is None:
            raise InvalidTransitionError("planned runs need a planner")
        async with self._tx() as con:
            if start.trigger_event is not None:
                await con.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('flow_exec.trigger_event:'"
                    " || $1::bigint::text, 0))",
                    start.trigger_event,
                )
                existing: int | None = await con.fetchval(
                    "SELECT run_id FROM flow_exec.runs WHERE trigger_event = $1",
                    start.trigger_event,
                )
                if existing is not None:
                    return existing
            if start.start_key is not None:
                await con.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('flow_exec.start_key:'"
                    " || $1, 0))",
                    start.start_key,
                )
                known: int | None = await con.fetchval(
                    "SELECT run_id FROM flow_exec.runs WHERE start_key = $1", start.start_key
                )
                if known is not None:
                    return known
            if start.live_key is not None:
                await con.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('flow_exec.live_key:'"
                    " || $1, 0))",
                    start.live_key,
                )
                alive: int | None = await con.fetchval(
                    "SELECT run_id FROM flow_exec.runs WHERE live_key = $1 AND finished_at IS NULL",
                    start.live_key,
                )
                if alive is not None:
                    return alive
            if start.correlation_id is None and self.new_correlation is not None:
                start = dataclasses.replace(start, correlation_id=self.new_correlation())
            run_id, admitted = await self._create(con, start)
            await self._start_row(con, run_id, start)
            if self.start_forward is not None:
                # A new run is a write of the person or service that starts
                # it (FLO-52-A1): one row, in the transaction of the start.
                await self.start_forward(con, run_id, start)
            if admitted:
                await self._advance(con, await self._load(con, run_id), "start")
            return run_id

    async def _create(
        self, con: asyncpg.Connection, start: RunStart, seed: _Seed | None = None
    ) -> tuple[int, bool]:
        """Insert a planned run and its queue row; returns the run id and
        whether the concurrency of its key admits it now (FA-04)."""
        identity = start.identity
        if identity is None:
            raise RunIdentityError(MISSING, "no run identity")
        admitted = True
        key = start.concurrency_key
        if key is not None:
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('flow_exec.concurrency:' || $1, 0))",
                key,
            )
            active = await self._active(con, key)
            waiting = await con.fetchval(
                "SELECT count(*) FROM flow_exec.runs WHERE concurrency_key = $1"
                " AND finished_at IS NULL AND NOT admitted",
                key,
            )
            if active >= start.concurrency_max or waiting:
                if start.on_conflict == "reject":
                    raise ConcurrencyLimitError(f"concurrency key {key!r} is full")
                if start.on_conflict == "cancel_oldest":
                    oldest = await con.fetchval(
                        "SELECT run_id FROM flow_exec.runs WHERE concurrency_key = $1"
                        " AND finished_at IS NULL AND admitted"
                        " AND state = ANY($2::text[]) ORDER BY run_id LIMIT 1",
                        key,
                        list(_CANCELLABLE),
                    )
                    if oldest is not None:
                        await self._end(
                            con, await self._load(con, oldest), "cancelled", "concurrency"
                        )
                else:
                    admitted = False
        traced = self.own_traces is not None and await self.own_traces.starts(con, start)
        await con.execute("SELECT set_config('flow_exec.cause', 'created', true)")
        run_id: int = await con.fetchval(
            "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps, deadline,"
            " planned, input, concurrency_key, concurrency_max, admitted, trigger_event,"
            " started_by, run_mode, start_key, traceparent, live_key, retry_of, origin_run,"
            " plan_time, position, trigger_kind, identity_kind, subject, initiator_azp,"
            " initiator_sub, correlation_id, own_trace, above_run, told_at)"
            " VALUES ($1, $2, $3, $14::jsonb, CASE WHEN $4::float8 IS NULL THEN NULL"
            "  ELSE clock_timestamp() + make_interval(secs => $4::float8) END,"
            " true, $5, $6, $7, $8, $9, $10, $11, $12, $13, $15, $16, $17, $18, $19,"
            " $20, $21, $22, $23, $24, $25, $26, $27, "
            " CASE WHEN $29::bigint IS NULL THEN $28 ELSE flow_exec.told_of_line($29) END)"
            " RETURNING run_id",
            start.workflow,
            start.folder,
            start.deployment_digest,
            start.run_timeout_s,
            start.input,
            key,
            start.concurrency_max,
            admitted,
            start.trigger_event,
            start.started_by,
            start.run_mode,
            start.start_key,
            start.traceparent,
            seed.plans if seed else [],
            start.live_key,
            seed.retry_of if seed else None,
            seed.origin_run if seed else None,
            seed.plan_time if seed else None,
            len(seed.plans) if seed else 0,
            identity.trigger,
            identity.identity_kind,
            identity.subject,
            identity.initiator_azp,
            identity.initiator_sub,
            start.correlation_id,
            _new_trace() if traced else None,
            start.above_run,
            # Without an OTLP endpoint nothing can leave, and nothing is kept.
            *((start.told_at, start.data_of) if self.own_traces is not None else (None, None)),
        )
        if seed is not None:
            # The records of the earlier attempt: succeeded, with the
            # recorded output and no attempt of this run.
            await con.executemany(
                "INSERT INTO flow_exec.step_states (run_id, idx, status, output)"
                " VALUES ($1, $2, 'succeeded', $3)",
                [(run_id, i, output) for i, output in enumerate(seed.outputs)],
            )
        await con.execute(
            "INSERT INTO flow_exec.queue (run_id, idx, folder, workflow, state)"
            " VALUES ($1, 0, $2, $3, 'held')",
            run_id,
            start.folder,
            start.workflow,
        )
        return run_id, admitted

    async def resume(
        self, run_id: int, *, started_by: str = "", traceparent: str | None = None
    ) -> int:
        """Continue a finished run at its first failed step (AR-30, ADR 0116).

        A new run of the same deployment starts with every step record of
        ``run_id`` that succeeded; the planner replays them by step path and
        plans what did not succeed again. Nothing that succeeded is called a
        second time, and the steps that run keep the idempotency key of the
        first attempt. A second call returns the run started by the first.
        Raises :class:`ResumeRefusedError` where this would not be sound.
        """
        if self._planner is None:
            raise InvalidTransitionError("planned runs need a planner")
        planned: list[int] = []
        try:
            return await self._resume(run_id, planned, started_by, traceparent)
        except Exception:
            # The new run is rolled back; what the planner kept for it
            # outside the transaction would stay behind.
            forget = getattr(self._planner, "forget", None)
            if forget is not None:
                for gone in planned:
                    await forget(gone)
            raise

    async def _resume(
        self, run_id: int, planned: list[int], started_by: str, traceparent: str | None
    ) -> int:
        assert self._planner is not None  # noqa: S101 - checked by resume
        key = f"resume:{run_id}"
        async with self._tx() as con:
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('flow_exec.start_key:' || $1, 0))",
                key,
            )
            known: int | None = await con.fetchval(
                "SELECT run_id FROM flow_exec.runs WHERE start_key = $1", key
            )
            if known is not None:
                return known
            row = await con.fetchrow(
                "SELECT *, extract(epoch FROM deadline - created_at)::float8 AS timeout_s"
                " FROM flow_exec.runs WHERE run_id = $1 FOR SHARE",
                run_id,
            )
            if row is None:
                raise RunNotFoundError(str(run_id))
            states = await con.fetch(
                "SELECT idx, status, output FROM flow_exec.step_states WHERE run_id = $1"
                " ORDER BY idx",
                run_id,
            )
            seed = _seed(row, states)
            live_key = row["live_key"]
            if live_key is not None:
                # The continued run holds the key of its first attempt, so a
                # trigger that signals or starts finds it before it reaches
                # its wait. A run started for the key in the meantime stands
                # for the correlation: two unfinished runs of it would be
                # what the key forbids.
                await con.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended('flow_exec.live_key:'"
                    " || $1, 0))",
                    live_key,
                )
                alive: int | None = await con.fetchval(
                    "SELECT run_id FROM flow_exec.runs WHERE live_key = $1 AND finished_at IS NULL",
                    live_key,
                )
                if alive is not None:
                    raise ResumeRefusedError("live_run", str(alive))
            continued = RunStart(
                workflow=row["workflow"],
                folder=row["folder"],
                deployment_digest=row["deployment_digest"],
                input=row["input"],
                run_timeout_s=row["timeout_s"],
                concurrency_key=row["concurrency_key"],
                concurrency_max=row["concurrency_max"],
                started_by=started_by,
                run_mode=row["run_mode"],
                start_key=key,
                traceparent=traceparent,
                live_key=live_key,
                identity=_continued_identity(row, started_by),
                above_run=row["above_run"],
                data_of=run_id,
            )
            new_id, admitted = await self._create(con, continued, seed)
            await self._start_row(con, new_id, continued, RETRY_WAY)
            run = await self._load(con, new_id)
            planned.append(new_id)
            decision = await self._planner.next(await self._context(con, run))
            if isinstance(decision, Complete):
                # Raising rolls the new run back.
                raise ResumeRefusedError(
                    "nothing_to_run", f"the kept steps end the run {decision.outcome} again"
                )
            if admitted:
                await self._advance(con, run, "start", decision)
            return new_id

    async def claim(
        self,
        worker: str,
        slots: int,
        workflow_limit: int = WORKFLOW_CONCURRENCY,
        *,
        pool: str = DEFAULT_POOL,
        limits: dict[str, int] | None = None,
        worker_limit: int = WORKER_CONCURRENCY,
    ) -> list[Claim]:
        """Assign ready steps of ``pool`` fairly between folders (AR-18), at most ``slots``.

        A waiting step is entered here without a lease: waiting runs hold no
        worker slot (AR-16). Rows another assigner holds are skipped
        (``SKIP LOCKED``, OP-08); the next round looks further down the queue.
        A worker of one pool never receives a step of another pool (OP-13).
        Concurrency is limited per worker, workflow, connection, model and
        provider (GW-19); ``limits`` overrides the defaults per kind.
        """
        if slots < 1:
            return []
        caps = {"workflow": workflow_limit, "worker": worker_limit}
        caps.update(CONCURRENCY_LIMITS)
        caps.update(limits or {})
        async with self._tx() as con:
            claims: list[Claim] = []
            seen: list[int] = []
            busy: dict[str, int] = {}
            for _ in range(_CLAIM_ROUNDS):
                candidates = await self._candidates(con, slots * 2, seen, pool)
                if not candidates:
                    break
                for candidate in candidates:
                    if len(claims) >= slots:
                        return claims
                    run_id = candidate["run_id"]
                    seen.append(run_id)
                    # Lock one row at a time: rows not reached stay free for others.
                    if await con.fetchval(
                        "SELECT true FROM flow_exec.queue WHERE run_id = $1 AND state = 'ready'"
                        " FOR UPDATE SKIP LOCKED",
                        run_id,
                    ):
                        claim = await self._enter(con, run_id, worker, busy, caps)
                        if claim is not None:
                            claims.append(claim)
            return claims

    @staticmethod
    async def _candidates(
        con: asyncpg.Connection, limit: int, seen: list[int], pool: str
    ) -> list[asyncpg.Record]:
        # One candidate per folder before any folder gets a second one.
        rows: list[asyncpg.Record] = await con.fetch(
            "SELECT run_id FROM ("
            " SELECT q.run_id, q.due_at,"
            "  row_number() OVER (PARTITION BY q.folder ORDER BY q.due_at, q.run_id) AS rn"
            " FROM flow_exec.queue q"
            " WHERE q.state = 'ready' AND q.due_at <= clock_timestamp()"
            "  AND q.run_id <> ALL($2::bigint[]) AND q.pool = $3"
            "  AND NOT flow_exec.is_killed(q.folder, q.workflow, q.provider, q.capability)"
            "  AND NOT EXISTS (SELECT 1 FROM flow_exec.runs r WHERE r.run_id = q.run_id"
            "   AND r.identity_revoked_at IS NOT NULL)"
            ") c WHERE rn <= $1 ORDER BY rn, due_at, run_id LIMIT $1",
            limit,
            seen,
            pool,
        )
        return rows

    async def _enter(
        self,
        con: asyncpg.Connection,
        run_id: int,
        worker: str,
        busy: dict[str, int],
        caps: dict[str, int],
    ) -> Claim | None:
        run = await self._load(con, run_id)
        step = run.step
        keys = [f"worker:{worker}", f"workflow:{run.workflow}", *step.limit_keys()]
        if step.wait is None:
            for key in keys:
                if not await self._slot(con, key, busy, caps[key.split(":", 1)[0]]):
                    return None
        if run.state == "queued":
            await self._move(con, run, "running", "claim")
        if step.wait is not None:
            await self._step_set(con, run, "status = 'waiting'")
            await self._move(con, run, "waiting", "claim", wait_reason=step.wait)
            await self._queue_wait(con, run, step.wait_seconds)
            return None
        for key in keys:
            busy[key] += 1
        return await self._lease(con, run, worker)

    _SLOT_COUNT: ClassVar[dict[str, str]] = {
        "worker": "SELECT count(*) FROM flow_exec.queue WHERE state = 'leased' AND worker = $1",
        "workflow": "SELECT count(*) FROM flow_exec.queue WHERE state = 'leased' AND workflow = $1",
        "limit": "SELECT count(*) FROM flow_exec.queue WHERE state = 'leased'"
        " AND limit_keys @> ARRAY[$1::text]",
    }

    @classmethod
    async def _slot(
        cls, con: asyncpg.Connection, key: str, busy: dict[str, int], limit: int
    ) -> bool:
        """Concurrency per worker, workflow, connection, model, provider (GW-19).

        The count is taken under a transaction lock of the key; a key another
        assigner is counting is skipped, not waited for, so two assigners
        never deadlock.
        """
        if key not in busy:
            if not await con.fetchval(
                "SELECT pg_try_advisory_xact_lock(hashtextextended('flow_exec.' || $1, 0))",
                key,
            ):
                return False
            kind, name = key.split(":", 1)
            if kind in ("worker", "workflow"):
                busy[key] = await con.fetchval(cls._SLOT_COUNT[kind], name)
            else:
                busy[key] = await con.fetchval(cls._SLOT_COUNT["limit"], key)
        return busy[key] < limit

    async def _lease(self, con: asyncpg.Connection, run: _Run, worker: str) -> Claim:
        step = run.step
        await self._own_trace(con, run)
        row = await con.fetchrow(
            "WITH s AS (UPDATE flow_exec.step_states SET status = 'claimed',"
            "  attempts = attempts + 1 WHERE run_id = $1 AND idx = $2 RETURNING attempts)"
            " UPDATE flow_exec.queue SET state = 'leased', fence = nextval('flow_exec.fence_seq'),"
            "  worker = $3, marked = false,"
            "  lease_until = clock_timestamp() + $4::interval,"
            "  deadline = clock_timestamp() + make_interval(secs => $5::float8)"
            " WHERE run_id = $1 RETURNING fence, lease_until, deadline, (SELECT attempts FROM s)",
            run.run_id,
            run.position,
            worker,
            self._lease_span,
            step.timeout_s,
        )
        assert row is not None  # noqa: S101 - the row is locked by this transaction
        return Claim(
            run_id=run.run_id,
            idx=run.position,
            step_id=step.id,
            fence=row["fence"],
            attempt=row["attempts"],
            repeatability=step.repeatability,
            worker=worker,
            lease_until=row["lease_until"],
            deadline=row["deadline"],
            plan=step,
            traceparent=run.traceparent,
            own_trace=run.own_trace,
            origin_run=run.origin_run,
        )

    async def mark(self, claim: Claim) -> None:
        """Attempt mark, directly before the call (AR-13, ADR 0006).

        Raises :class:`FencedError` when the lease is gone; the worker must not call.
        Raises :class:`DeferredError` while the run is paused by a kill switch.
        """
        async with self._tx() as con:
            row = await self._leased_row(con, claim)
            state = await con.fetchval(
                "SELECT state FROM flow_exec.runs WHERE run_id = $1 FOR UPDATE", claim.run_id
            )
            if state == "paused":
                raise DeferredError(f"run {claim.run_id} is paused by a kill switch (P-10)")
            if state not in ("running", "needs_reauth"):
                raise FencedError(f"run {claim.run_id} is {state}")
            await con.execute(
                "UPDATE flow_exec.queue SET marked = true WHERE run_id = $1", claim.run_id
            )
            await con.execute(
                "UPDATE flow_exec.step_states SET status = 'marked' WHERE run_id = $1 AND idx = $2",
                claim.run_id,
                row["idx"],
            )
            await con.execute(
                "INSERT INTO flow_exec.attempt_marks (run_id, idx, attempt, fence, worker)"
                " VALUES ($1, $2, $3, $4, $5)",
                claim.run_id,
                row["idx"],
                claim.attempt,
                claim.fence,
                claim.worker,
            )

    async def heartbeat(self, claim: Claim) -> HeartbeatStatus:
        async with self._tx() as con:
            row = await self._leased_row(con, claim)
            await con.execute(
                "UPDATE flow_exec.queue SET lease_until = clock_timestamp() + $2::interval"
                " WHERE run_id = $1",
                claim.run_id,
                self._lease_span,
            )
            state = await con.fetchval(
                "SELECT state FROM flow_exec.runs WHERE run_id = $1", claim.run_id
            )
            now = await self._clock(con)
            if state == "paused" or (row["deadline"] is not None and now >= row["deadline"]):
                return HeartbeatStatus.ABORT
            return HeartbeatStatus.CONTINUE

    async def report(
        self,
        claim: Claim,
        outcome: Outcome,
        output: Any = None,
        retry_after: float | None = None,
    ) -> None:
        async with self._tx() as con:
            row = await self._leased_row(con, claim)
            if not row["marked"]:
                raise InvalidTransitionError("a result needs the attempt mark of the call (AR-13)")
            run = await self._load(con, claim.run_id)
            if run.state == "paused":
                await self._report_paused(con, run, outcome)
                return
            if run.state == "needs_reauth":
                raise DeferredError(f"run {run.run_id} is {run.state}; report again later")
            if run.state != "running":
                raise FencedError(f"run {run.run_id} is {run.state}")
            attempts: int = await con.fetchval(
                "SELECT attempts FROM flow_exec.step_states WHERE run_id = $1 AND idx = $2",
                run.run_id,
                run.position,
            )
            step = run.step
            action = decide(outcome, step.repeatability, attempts, step.max_attempts)
            if action is Action.ADVANCE:
                # Outputs are stored before the run moves on (AR-14).
                await self._step_set(con, run, "output = $3", output)
                await self._step_done(con, run, "report")
            elif action is Action.RESEND:
                await self._not_sent(con, run, output)
            elif outcome is Outcome.UNKNOWN_OUTCOME:
                # Review, repeat or hold, as for a lease lost after the mark.
                await self._unclear(con, run, "report", output)
            elif action is Action.HOLD and not (run.planned and step.on_failure == "continue"):
                # A declared error path (try, on_error: continue) runs instead (FLO-31-A4).
                await self._hold(con, run, {"class": outcome.value, "detail": output})
            elif action is Action.BACKOFF:
                await self._step_set(con, run, "status = 'pending'")
                await self._move(con, run, "waiting", "backoff", wait_reason="backoff")
                delay = backoff_seconds(
                    attempts,
                    retry_after if outcome is Outcome.RATE_LIMITED else None,
                    self._rng,
                    mode=step.backoff,
                    initial_s=step.backoff_initial_s,
                    max_s=step.backoff_max_s,
                )
                await self._queue_wait(con, run, delay)
            else:
                await self._step_set(
                    con, run, "error = $3", {"class": outcome.value, "detail": output}
                )
                if run.planned and step.on_failure == "continue":
                    # try/catch or on_error: continue; the planner decides (ADR 0029).
                    await self._step_done(con, run, "report", status="failed")
                    return
                await self._step_set(con, run, "status = 'failed'")
                await self._failure(con, run, step.id, {"class": outcome.value, "detail": output})
                await self._end(con, run, "failed", "report")

    async def _report_paused(self, con: asyncpg.Connection, run: _Run, outcome: Outcome) -> None:
        """P-10: a call ran to its end although the kill switch was on (ADR 0028).

        Nothing sent: the attempt does not count. A step with possible
        external effect goes to review; a repeatable step is repeated once
        the switch is released. The run keeps no lease.
        """
        if outcome is Outcome.NOT_SENT:
            await self._step_set(
                con, run, "status = 'pending', not_sent = not_sent + 1, attempts = attempts - 1"
            )
        elif run.step.repeatability == "at_most_once":
            await self._step_set(con, run, "status = 'unclear', reviewed = true")
            await self._move(con, run, "needs_review", "kill_switch")
        else:
            await self._step_set(con, run, "status = 'pending'")
        await self._queue_hold(con, run)

    # -- loops of the leader ------------------------------------------------------

    async def reap(self, gap_s: float = 0.0) -> int:
        """Expire leases of running runs (AR-14); extend leases of held runs.

        ``gap_s`` is the time ``flow-control`` itself stood still (OP-92); it
        is added to every lease first.
        """
        async with self._tx() as con:
            if gap_s > 0:
                await con.execute(
                    "UPDATE flow_exec.queue SET lease_until = lease_until"
                    " + make_interval(secs => $1::float8) WHERE state = 'leased'",
                    gap_s,
                )
            await con.execute(
                "UPDATE flow_exec.queue q SET lease_until = clock_timestamp() + $1::interval"
                " FROM flow_exec.runs r WHERE q.state = 'leased' AND r.run_id = q.run_id"
                " AND r.state IN ('paused', 'needs_reauth')",
                self._lease_span,
            )
            expired = await con.fetch(
                "SELECT q.run_id, q.marked FROM flow_exec.queue q JOIN flow_exec.runs r"
                " USING (run_id) WHERE q.state = 'leased' AND q.lease_until <= clock_timestamp()"
                " AND r.state = 'running' ORDER BY q.lease_until FOR UPDATE OF q SKIP LOCKED"
            )
            for row in expired:
                run = await self._load(con, row["run_id"])
                if row["marked"]:
                    await self._unclear(con, run, "lease_expiry")
                else:
                    await self._step_set(con, run, "status = 'pending'")
                    await self._queue_ready(con, run)
            # A compensation lease that ran out frees the run for the next
            # claim; a mark without outcome stays and is reported to it.
            freed = await con.execute(
                "UPDATE flow_exec.runs SET comp_fence = NULL, comp_worker = NULL,"
                " comp_lease_until = NULL, comp_marked = false"
                " WHERE state = 'compensating' AND comp_lease_until <= clock_timestamp()"
            )
            return len(expired) + int(freed.split()[-1])

    async def wake_due(self) -> int:
        """Wake timers and backoffs, time out waits and runs (AR-16, GW-22 to GW-24)."""
        async with self._tx() as con:
            due = await con.fetch(
                "SELECT q.run_id FROM flow_exec.queue q JOIN flow_exec.runs r USING (run_id)"
                " WHERE q.state = 'waiting' AND q.due_at <= clock_timestamp()"
                " AND r.state = 'waiting' ORDER BY q.due_at FOR UPDATE OF q SKIP LOCKED"
            )
            for row in due:
                run = await self._load(con, row["run_id"])
                if run.wait_reason == "backoff":
                    await self._move(con, run, "running", "timer")
                    await self._queue_ready(con, run)
                elif run.wait_reason == "timer":
                    await self._step_done(con, run, "timer")
                else:
                    await self._wait_expired(con, run)
            late = await con.fetch(
                "SELECT run_id FROM flow_exec.runs WHERE finished_at IS NULL"
                " AND deadline <= clock_timestamp() AND state IN ('running', 'waiting')"
                " FOR UPDATE SKIP LOCKED"
            )
            for row in late:
                run = await self._load(con, row["run_id"])
                await self._failure(con, run, run.step_id, {"class": "run_timeout"})
                await self._move(con, run, "timed_out", "run_timeout")
                await self._finish(con, run)
            return len(due) + len(late)

    async def _wait_expired(self, con: asyncpg.Connection, run: _Run) -> None:
        """The deadline of an approval or a signal fails the step with class
        ``timeout`` (spec change 36, ADR 0107): ``try``, ``on_error`` and
        compensation apply as to any failed step. ``timed_out`` stays the end
        of a run whose own deadline passed."""
        error = {"class": "timeout", "detail": f"no {run.wait_reason} before the deadline"}
        await self._step_set(con, run, "error = $3", error)
        if run.planned and run.step.on_failure == "continue":
            await self._step_done(con, run, "wait_timeout", status="failed")
            return
        await self._step_set(con, run, "status = 'failed'")
        await self._failure(con, run, run.step.id, error)
        await self._end(con, run, "failed", "wait_timeout")

    # -- operations on a run -----------------------------------------------------

    async def entered(self, run_id: int, told_at: dt.datetime | None) -> None:
        """Somebody is about to enter something into ``run_id``, told of every
        release of debug up to ``told_at``; None: not told. It counts for the
        runs above too, which get the result. Call it before the input is taken."""
        async with self._tx() as con:
            await self._entered(con, run_id, told_at)

    @staticmethod
    async def _entered(con: asyncpg.Connection, run_id: int, told_at: dt.datetime | None) -> None:
        if told_at == NOBODY_ENTERED:
            return
        await con.execute(
            "WITH RECURSIVE line AS ("
            " SELECT run_id, above_run FROM flow_exec.runs WHERE run_id = $1"
            " UNION ALL SELECT above.run_id, above.above_run FROM line"
            "  JOIN flow_exec.runs above ON above.run_id = line.above_run"
            "   AND above.run_id < line.run_id)"
            " UPDATE flow_exec.runs r"
            " SET told_at = CASE WHEN $2::timestamptz IS NOT NULL THEN least(r.told_at, $2) END"
            # A run above that has ended gets nothing from it any more.
            " FROM line WHERE r.run_id = line.run_id AND r.told_at IS NOT NULL"
            " AND r.finished_at IS NULL",
            run_id,
            told_at,
        )

    async def signal(
        self,
        run_id: int,
        kind: str,
        output: Any = None,
        position: int | None = None,
        *,
        told_at: dt.datetime | None = None,
    ) -> None:
        """Finish the wait; with ``position`` only the wait at that step (a
        late decision never answers a later approval of the run, ADR 0077).
        ``told_at``: as in :meth:`entered`; nothing given means not told."""
        async with self._tx() as con:
            run = await self._load(con, run_id)
            waits = run.state == "waiting" and run.wait_reason == kind
            waits = waits and (position is None or run.position == position)
            if not waits or kind not in ("approval", "signal"):
                raise InvalidTransitionError(f"run {run_id} does not wait for {kind}")
            await self._entered(con, run_id, told_at)
            await self._step_set(con, run, "output = $3", output)
            await self._step_done(con, run, "approve" if kind == "approval" else "signal")

    async def signal_target(
        self, run_id: int, name: str, correlation: str, *, workflow: str, person: str
    ) -> SignalTarget | None:
        """The run a signal of ``person`` for the run ``run_id`` may still
        reach (ADR 0238); changes nothing. A run continued at its failed step
        has a new id, so the last run that continues ``run_id`` stands for it.

        None for every reason alike: no such run, a run of another person or
        workflow, a run that ended, one whose person was revoked, and one
        whose wait with this correlation was answered."""
        if not person:
            return None
        row = await self._pool.fetchrow(
            "WITH RECURSIVE chain AS ("  # noqa: S608 - fixed fragments
            "  SELECT run_id FROM flow_exec.runs r WHERE run_id = $1"
            f"   AND {_RUN_OF_PERSON}"
            "  UNION ALL SELECT n.run_id FROM chain"
            "   JOIN flow_exec.runs n ON n.retry_of = chain.run_id AND n.run_id > chain.run_id)"
            " SELECT r.run_id, r.folder,"
            f"  coalesce(r.state = 'waiting' AND {_WAITS_FOR}, false) AS waiting"
            " FROM flow_exec.runs r WHERE r.run_id = (SELECT max(run_id) FROM chain)"
            f" AND {_RUN_OF_PERSON} AND r.finished_at IS NULL AND r.identity_revoked_at IS NULL"
            " AND r.state NOT IN ('failed', 'cancelled', 'compensating')"
            " AND NOT EXISTS (SELECT 1 FROM flow_exec.step_states s"
            "  WHERE s.run_id = r.run_id AND s.status = 'succeeded' AND s.idx <> r.position"
            "  AND r.steps -> s.idx ->> 'wait' = 'signal'"
            "  AND r.steps -> s.idx -> 'config' ->> 'correlation' = $3"
            "  AND (r.steps -> s.idx -> 'config' ->> 'signal' = $2"
            "   OR r.steps -> s.idx -> 'config' -> 'signals' ? $2))",
            run_id,
            name,
            correlation,
            workflow,
            person,
        )
        return None if row is None else SignalTarget(row["run_id"], row["folder"], row["waiting"])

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
    ) -> list[int]:
        """Wake exactly the runs waiting for ``name`` with this correlation
        (FA-35). With ``workflow`` only runs of that workflow: a signal from
        outside never wakes a run of another workflow (ADR 0095). With
        ``run_id`` and ``person`` only that run, and only if it is a run of
        the person (ADR 0238). ``told_at``: as in :meth:`entered`; a signal
        nobody vouches for counts as entered without having been told."""
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id FROM flow_exec.queue q JOIN flow_exec.runs r USING (run_id)"
                " WHERE q.state = 'waiting' AND r.state = 'waiting' AND r.wait_reason = 'signal'"
                # One signal, or the first of several (deferred choice, ADR 0116).
                " AND (r.steps -> r.position -> 'config' ->> 'signal' = $1"
                "  OR (jsonb_typeof(r.steps -> r.position -> 'config' -> 'signals') = 'array'"
                "   AND r.steps -> r.position -> 'config' -> 'signals' ? $1))"
                " AND r.steps -> r.position -> 'config' ->> 'correlation' = $2"
                " AND ($3::text IS NULL OR r.workflow = $3)"
                " AND ($4::bigint IS NULL OR (r.run_id = $4 AND r.started_by = $5"
                "  AND (r.identity_kind IS DISTINCT FROM 'person' OR r.subject = $5)))"
                " ORDER BY r.run_id FOR UPDATE OF q",
                name,
                correlation,
                workflow,
                run_id,
                person,
            )
            woken = []
            for row in rows:
                run = await self._load(con, row["run_id"])
                await self._entered(con, run.run_id, told_at)
                config = run.step.config
                chosen = isinstance(config, dict) and isinstance(config.get("signals"), list)
                # A choice names the signal that won; the step is done, so
                # the others are no longer awaited.
                output = {"signal": name, "payload": payload} if chosen else payload
                await self._step_set(con, run, "output = $3", output)
                await self._step_done(con, run, "signal")
                woken.append(run.run_id)
            return woken

    async def _start_row(
        self, con: asyncpg.Connection, run_id: int, start: RunStart, way: str | None = None
    ) -> None:
        """The row ``run.started`` of a new run in the run audit (FLO-52-A1,
        ADR 0046), in the transaction of the start and in every mode. The
        actor is the person who started the run, else the service account a
        run nobody started acts as; the reason is the way of the start, a
        fixed word. It is not handed to ``audit_forward``: in the stack the
        one platform row of the start is the one of ``start_forward``."""
        identity = start.identity
        if identity is None:
            raise RunIdentityError(MISSING, "no run identity")
        await con.execute(
            "INSERT INTO flow_exec.audit (run_id, scope, action, actor, reason, detail, epoch)"
            " VALUES ($1, NULL, $2, $3, $4, $5, $6)",
            run_id,
            START_ACTION,
            start.started_by or identity.subject,
            way or identity.trigger,
            {"deployment_digest": start.deployment_digest, "identity_kind": identity.identity_kind},
            self.epoch,
        )

    async def _audit(
        self,
        con: asyncpg.Connection,
        action: str,
        actor: str | None,
        reason: str | None,
        *,
        run_id: int | None = None,
        scope: str | None = None,
        detail: Any = None,
    ) -> None:
        if not actor or not reason:
            raise ValueError(f"{action} needs an actor and a reason (AR-48)")
        await con.execute(
            "INSERT INTO flow_exec.audit (run_id, scope, action, actor, reason, detail, epoch)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7)",
            run_id,
            scope,
            action,
            actor,
            reason,
            detail,
            self.epoch,
        )
        if self.audit_forward is not None:
            await self.audit_forward(con, action, actor, run_id, scope)

    async def cancel(
        self, run_id: int, actor: str | None = None, reason: str | None = None
    ) -> None:
        """Abort a run; with an actor, the operator action is audited."""
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state not in _CANCELLABLE:
                raise InvalidTransitionError(
                    f"run {run_id} in state {run.state} cannot be cancelled"
                )
            if actor is not None or reason is not None:
                await self._audit(
                    con, "cancel", actor, reason, run_id=run_id, detail={"state": run.state}
                )
            await self._end(con, run, "cancelled", "cancel")

    async def kill_switches(self) -> list[str]:
        """The scopes whose kill switch is on."""
        rows = await self._pool.fetch("SELECT scope FROM flow_exec.kill_switches ORDER BY scope")
        return [r["scope"] for r in rows]

    async def set_kill_switch(
        self, scope: str, on: bool, reason: str | None = None, actor: str | None = None
    ) -> int:
        """Block new steps in a scope and pause its runs (AR-22, P-10)."""
        check_scope(scope)
        async with self._tx() as con:
            if actor is not None:
                await self._audit(con, "kill_on" if on else "kill_off", actor, reason, scope=scope)
            if on:
                await con.execute(
                    "INSERT INTO flow_exec.kill_switches (scope, reason) VALUES ($1, $2)"
                    " ON CONFLICT (scope) DO NOTHING",
                    scope,
                    reason,
                )
                rows = await con.fetch(
                    "SELECT r.run_id FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                    " WHERE r.state IN ('running', 'waiting')"
                    " AND flow_exec.is_killed(q.folder, q.workflow, q.provider, q.capability)"
                    " ORDER BY r.run_id FOR UPDATE OF q"
                )
                for row in rows:
                    run = await self._load(con, row["run_id"])
                    await self._move(con, run, "paused", "kill_switch")
                    await self._queue_hold(con, run, keep_lease=True)
                return len(rows)
            await con.execute("DELETE FROM flow_exec.kill_switches WHERE scope = $1", scope)
            rows = await con.fetch(
                "SELECT r.run_id FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.state = 'paused' AND NOT r.restricted AND r.identity_revoked_at IS NULL"
                " AND r.held_reason IS NULL"
                " AND NOT flow_exec.is_killed(q.folder, q.workflow, q.provider, q.capability)"
                " ORDER BY r.run_id FOR UPDATE OF q"
            )
            for row in rows:
                run = await self._load(con, row["run_id"])
                await self._move(con, run, "running", "kill_switch")
                await self._release_hold(con, run)
            return len(rows)

    async def _release_hold(self, con: asyncpg.Connection, run: _Run) -> None:
        state = await con.fetchval(
            "SELECT state FROM flow_exec.queue WHERE run_id = $1", run.run_id
        )
        if state == "held":
            await self._queue_ready(con, run)

    async def token_expired(self, run_id: int, keep_lease: bool = True) -> None:
        """The run's ``caller`` section ended (SE-08). ``keep_lease=False``
        withdraws a lease whose call has not been marked yet: the broker
        refused to hand the step out, so no call happened."""
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "running":
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            await self._move(con, run, "needs_reauth", "token_expired")
            marked = await con.fetchval(
                "SELECT marked FROM flow_exec.queue WHERE run_id = $1", run_id
            )
            if not keep_lease and not marked:
                # The claim was never handed out: it does not count as an attempt.
                await con.execute(
                    "UPDATE flow_exec.step_states SET status = 'pending', attempts = attempts - 1"
                    " WHERE run_id = $1 AND idx = $2 AND status = 'claimed'",
                    run_id,
                    run.position,
                )
            await self._queue_hold(con, run, keep_lease=keep_lease or bool(marked))

    async def hold_unapproved(self, run_id: int) -> None:
        """The capability of the claimed step has no approval for the run's
        release (SE-11, T-40): the run pauses before the step with cause
        ``unapproved``. The claim was never handed out, so it does not count
        as an attempt."""
        await self._hold_before_step(run_id, "unapproved")

    async def hold_withdrawn(self, run_id: int) -> None:
        """The connection of the claimed step is no longer shared with the
        identity of the run (FL-17, FLO-33-A2, ADR 0158): the run pauses
        before the step with cause ``connection_withdrawn``; the claim does
        not count as an attempt."""
        await self._hold_before_step(run_id, "connection_withdrawn")

    async def release_withdrawn(self, after_s: float) -> int:
        """Runs paused with cause ``connection_withdrawn`` for at least
        ``after_s`` go back to the queue; the next claim asks again whether
        the connection is shared, and halts the run again if not."""
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.state = 'paused' AND q.state = 'held' AND NOT r.restricted"
                " AND r.identity_revoked_at IS NULL AND r.held_reason IS NULL"
                " AND NOT flow_exec.is_killed(q.folder, q.workflow, q.provider, q.capability)"
                " AND (SELECT j.cause = 'connection_withdrawn'"
                "      AND j.at <= clock_timestamp() - make_interval(secs => $1::float8)"
                "      FROM flow_exec.journal j WHERE j.run_id = r.run_id"
                "      ORDER BY j.id DESC LIMIT 1)"
                " ORDER BY r.run_id FOR UPDATE OF q",
                float(after_s),
            )
            for row in rows:
                run = await self._load(con, row["run_id"])
                await self._move(con, run, "running", "connection_shared")
                await self._queue_ready(con, run)
            return len(rows)

    async def _hold_before_step(self, run_id: int, cause: str) -> None:
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "running":
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            if await con.fetchval("SELECT marked FROM flow_exec.queue WHERE run_id = $1", run_id):
                raise InvalidTransitionError(f"run {run_id} has a marked call")
            await self._move(con, run, "paused", cause)
            await con.execute(
                "UPDATE flow_exec.step_states SET status = 'pending', attempts = attempts - 1"
                " WHERE run_id = $1 AND idx = $2 AND status = 'claimed'",
                run_id,
                run.position,
            )
            await self._queue_hold(con, run)

    async def release_unapproved(self) -> int:
        """Runs paused with cause ``unapproved`` go back to the queue; the
        next claim checks the approval again (after a provider decision)."""
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.state = 'paused' AND q.state = 'held' AND NOT r.restricted"
                " AND r.identity_revoked_at IS NULL"
                " AND NOT flow_exec.is_killed(q.folder, q.workflow, q.provider, q.capability)"
                " AND (SELECT j.cause FROM flow_exec.journal j WHERE j.run_id = r.run_id"
                "      ORDER BY j.id DESC LIMIT 1) = 'unapproved'"
                " ORDER BY r.run_id FOR UPDATE OF q"
            )
            for row in rows:
                run = await self._load(con, row["run_id"])
                await self._move(con, run, "running", "approval")
                await self._queue_ready(con, run)
            return len(rows)

    # -- revoked identity of a person run (FL-15, FL-17, D-09) ----------------------

    async def _revoke(self, con: asyncpg.Connection, run: _Run, hold: str | None = None) -> None:
        """Halt one run whose person was revoked: a running or waiting run
        pauses, a queued one or one waiting for a person ends; nothing
        releases it again (``identity_revoked_at``) unless ``hold`` is
        ``'restore'``: then a new grant by the person releases it (Ä-22)."""
        await con.execute(
            "UPDATE flow_exec.runs SET identity_revoked_at = clock_timestamp(),"
            " error_class = 'identity_revoked', identity_hold = $2 WHERE run_id = $1",
            run.run_id,
            hold,
        )
        if run.state in ("running", "waiting"):
            await self._move(con, run, "paused", "identity_revoked")
            await self._queue_hold(con, run, keep_lease=True)
        elif run.state in ("queued", "needs_reauth", "needs_review"):
            await self._end(con, run, "cancelled", "identity_revoked")

    @staticmethod
    async def _revoked(con: asyncpg.Connection, run_id: int) -> bool:
        return bool(
            await con.fetchval(
                "SELECT identity_revoked_at IS NOT NULL FROM flow_exec.runs WHERE run_id = $1",
                run_id,
            )
        )

    async def revoke_identity(self, subject: str) -> list[int]:
        """Every unfinished run acting as the person ``subject`` halts with
        error class ``identity_revoked`` (PLT-17-A2, PLT-58-A4/A5,
        FLO-29-A4). Returns the runs halted now; a run halted before is not
        counted again."""
        if not 0 < len(subject) <= _SUBJECT_MAX:
            raise ValueError("a person to revoke needs a subject")
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.identity_kind = 'person' AND r.subject = $1"
                " AND r.finished_at IS NULL"
                " AND (r.identity_revoked_at IS NULL OR r.identity_hold = 'restore')"
                " ORDER BY r.run_id FOR UPDATE OF q",
                subject,
            )
            for row in rows:
                await self._revoke(con, await self._load(con, row["run_id"]))
            return [int(r["run_id"]) for r in rows]

    async def forget_told(self) -> None:
        """After a restore: no run from before it leaves content any more, for it
        is not known what somebody entered since the backup without having been
        told of debug (ADR 0246). Nothing happens where no run has a state."""
        async with self._tx() as con:
            await con.execute(
                "INSERT INTO flow_exec.told_restores (at) SELECT clock_timestamp()"
                " WHERE EXISTS (SELECT 1 FROM flow_exec.runs WHERE told_at IS NOT NULL)"
                " ON CONFLICT (id) DO UPDATE SET at = EXCLUDED.at"
            )

    async def hold_after_restore(self) -> dict[str, list[int]]:
        """Delegations from a restore point are invalid (FL-43, Ä-22): every
        unfinished person run halts with error class ``identity_revoked`` and
        the mark ``identity_hold = 'restore'``. A running or waiting run
        pauses; a queued run or one waiting for a sign-in keeps its state
        and is not assigned. A run waiting for a review keeps its question.
        Returns the halted runs per person; a second call halts none."""
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id, r.subject FROM flow_exec.runs r JOIN flow_exec.queue q"
                " USING (run_id) WHERE r.identity_kind = 'person' AND r.finished_at IS NULL"
                " AND r.identity_revoked_at IS NULL AND r.state <> 'needs_review'"
                " ORDER BY r.run_id FOR UPDATE OF q"
            )
            halted: dict[str, list[int]] = {}
            for row in rows:
                run = await self._load(con, row["run_id"])
                await con.execute(
                    "UPDATE flow_exec.runs SET identity_revoked_at = clock_timestamp(),"
                    " error_class = 'identity_revoked', identity_hold = 'restore'"
                    " WHERE run_id = $1",
                    run.run_id,
                )
                if run.state in ("running", "waiting"):
                    await self._move(con, run, "paused", "identity_revoked")
                    await self._queue_hold(con, run, keep_lease=True)
                halted.setdefault(row["subject"], []).append(int(row["run_id"]))
            return halted

    async def release_after_restore(self, subject: str) -> list[int]:
        """The person granted a new delegation: their runs halted by the
        restore (and by nothing else since) continue. A paused one runs
        again unless restricted or under a kill switch; it then waits for
        the switch like any paused run."""
        if not 0 < len(subject) <= _SUBJECT_MAX:
            raise ValueError("a person to release needs a subject")
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.identity_kind = 'person' AND r.subject = $1"
                " AND r.finished_at IS NULL AND r.identity_hold = 'restore'"
                " ORDER BY r.run_id FOR UPDATE OF q",
                subject,
            )
            for row in rows:
                run = await self._load(con, row["run_id"])
                await con.execute(
                    "UPDATE flow_exec.runs SET identity_revoked_at = NULL, error_class = NULL,"
                    " identity_hold = NULL WHERE run_id = $1",
                    run.run_id,
                )
                if run.state == "paused" and not await con.fetchval(
                    "SELECT r.restricted OR flow_exec.is_killed(q.folder, q.workflow,"
                    " q.provider, q.capability) FROM flow_exec.runs r JOIN flow_exec.queue q"
                    " USING (run_id) WHERE r.run_id = $1",
                    run.run_id,
                ):
                    await self._move(con, run, "running", "delegation_granted")
                    await self._release_hold(con, run)
            return [int(r["run_id"]) for r in rows]

    async def restore_held_subjects(self) -> list[str]:
        """The persons with unfinished runs that carry the restore mark."""
        rows = await self._pool.fetch(
            "SELECT DISTINCT subject FROM flow_exec.runs WHERE identity_kind = 'person'"
            " AND identity_hold = 'restore' AND finished_at IS NULL ORDER BY subject"
        )
        return [str(r["subject"]) for r in rows]

    async def hold_revoked(self, run_id: int, *, restore: bool = False) -> None:
        """The claimed step of a person run found the delegation revoked, or
        that of a service run its account no longer accepted by the IdP
        (FLO-28-A5): the run halts before the call; the claim was never handed out and does
        not count as an attempt. ``restore``: the delegation was ended by a
        restore and by nothing since (a run that waited for a review at the
        restore point, Ä-22); the run carries the restore mark, so a new
        grant by the person releases it."""
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "running":
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            if await con.fetchval("SELECT marked FROM flow_exec.queue WHERE run_id = $1", run_id):
                raise InvalidTransitionError(f"run {run_id} has a marked call")
            await con.execute(
                "UPDATE flow_exec.step_states SET status = 'pending', attempts = attempts - 1"
                " WHERE run_id = $1 AND idx = $2 AND status = 'claimed'",
                run_id,
                run.position,
            )
            await self._revoke(con, run, "restore" if restore else None)
            await self._queue_hold(con, run)

    async def identity_revoked(self, run_id: int) -> bool:
        revoked = await self._pool.fetchval(
            "SELECT identity_revoked_at IS NOT NULL FROM flow_exec.runs WHERE run_id = $1",
            run_id,
        )
        if revoked is None:
            raise RunNotFoundError(str(run_id))
        return bool(revoked)

    async def run_identity(self, run_id: int) -> tuple[str | None, str | None, bool]:
        """``identity_kind``, ``subject`` and whether the identity was revoked."""
        row = await self._pool.fetchrow(
            "SELECT identity_kind, subject, identity_revoked_at IS NOT NULL AS revoked"
            " FROM flow_exec.runs WHERE run_id = $1",
            run_id,
        )
        if row is None:
            raise RunNotFoundError(str(run_id))
        return row["identity_kind"], row["subject"], bool(row["revoked"])

    async def reauthenticated(self, run_id: int) -> None:
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "needs_reauth":
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            if await self._revoked(con, run_id):
                raise InvalidTransitionError(f"run {run_id} acts as a revoked person")
            await self._move(con, run, "running", "reauth")
            await self._release_hold(con, run)

    async def resolve_review(
        self,
        run_id: int,
        decision: ReviewDecision,
        actor: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Operator decision on an unclear step, audited with actor and reason (AR-48)."""
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "needs_review":
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            await self._audit(
                con,
                f"review_{decision.value}",
                actor,
                reason,
                run_id=run_id,
                detail={"step": run.step.id, "position": run.position},
            )
            if decision is not ReviewDecision.CANCEL and await self._revoked(con, run_id):
                # FL-17: a review settles the unclear call, it never releases a
                # run of a revoked person; the run ends with its compensation.
                if decision is ReviewDecision.OCCURRED:
                    await self._step_set(con, run, "status = 'succeeded'")
                    run.position += 1
                    await con.execute(
                        "UPDATE flow_exec.runs SET position = $2 WHERE run_id = $1",
                        run_id,
                        run.position,
                    )
                else:
                    await self._step_set(con, run, "status = 'pending'")
                await self._end(con, run, "cancelled", "identity_revoked")
            elif decision is ReviewDecision.OCCURRED:
                await self._step_done(con, run, "review_occurred")
            elif decision is ReviewDecision.NOT_OCCURRED:
                await self._step_set(con, run, "status = 'pending'")
                await self._move(con, run, "running", "review_not_occurred")
                await self._queue_ready(con, run)
            else:
                await self._end(con, run, "cancelled", "review_cancel")

    @staticmethod
    async def _held(con: asyncpg.Connection, run_id: int) -> bool:
        return bool(
            await con.fetchval(
                "SELECT held_reason IS NOT NULL FROM flow_exec.runs WHERE run_id = $1", run_id
            )
        )

    async def continue_held(self, run_id: int, actor: str, reason: str) -> None:
        """Continue a held run ("Fortsetzen") (FL-41, FLO-31-A2; ADR 0157), audited
        with actor and reason (AR-48).

        The step gets its attempts again and is sent with the idempotency key
        it had, so a target that already took the write keeps one entry. A
        run of a revoked person, or one whose processing is restricted, stays
        where it is. Under a kill switch the run waits for the switch.
        """
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "paused" or not await self._held(con, run_id):
                raise InvalidTransitionError(f"run {run_id} in state {run.state} is not held")
            if await self._revoked(con, run_id):
                raise InvalidTransitionError(f"run {run_id} acts as a revoked person")
            if await con.fetchval(
                "SELECT restricted FROM flow_exec.runs WHERE run_id = $1", run_id
            ):
                raise InvalidTransitionError(f"run {run_id} is restricted (Art. 18)")
            await self._audit(
                con,
                "continue",
                actor,
                reason,
                run_id=run_id,
                detail={"step": run.step.id, "position": run.position},
            )
            await self._step_set(con, run, "attempts = 0, not_sent = 0")
            await con.execute(
                "UPDATE flow_exec.runs SET failed_step = NULL, error_class = NULL,"
                " error_code = NULL WHERE run_id = $1",
                run_id,
            )
            await self._move(con, run, "running", "continue")
            await self._queue_ready(con, run)

    async def time_out(self, run_id: int) -> None:
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state not in ("running", "waiting"):
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            await self._failure(con, run, run.step_id, {"class": "run_timeout"})
            await self._move(con, run, "timed_out", "run_timeout")
            await self._finish(con, run)

    async def compensation_result(self, run_id: int, ok: bool) -> None:
        """Result of the next compensation without a lease (in-process use)."""
        async with self._tx() as con:
            run = await self._load(con, run_id)
            if run.state != "compensating" or not run.compensation_pending:
                raise InvalidTransitionError(f"run {run_id} is {run.state}")
            await self._compensation_done(con, run, ok)

    # -- compensation calls with lease and mark (AR-17, ADR 0033) -------------

    async def claim_compensation(
        self, worker: str, pool: str = DEFAULT_POOL, scan: int = 50
    ) -> CompensationClaim | None:
        """Lease the next compensation call of one compensating run.

        One holder per run at a time; the lease has the length of a step
        lease and is extended by :meth:`heartbeat_compensation`. Runs in a
        killed scope are skipped (P-10).
        """
        async with self._tx() as con:
            rows = await con.fetch(
                "SELECT r.run_id, q.folder, q.workflow FROM flow_exec.runs r"
                " JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.state = 'compensating' AND r.finished_at IS NULL"
                " AND (r.comp_lease_until IS NULL OR r.comp_lease_until <= clock_timestamp())"
                " ORDER BY r.run_id LIMIT $1 FOR UPDATE OF r SKIP LOCKED",
                scan,
            )
            for row in rows:
                run = await self._load(con, row["run_id"])
                if not run.compensation_pending:
                    continue
                path = run.compensation_pending[-1]
                plan = next((s for s in reversed(run.steps) if s.id == path), None)
                if (plan.pool if plan else DEFAULT_POOL) != pool:
                    continue
                if await con.fetchval(
                    "SELECT flow_exec.is_killed($1, $2, $3, $4)",
                    row["folder"],
                    row["workflow"],
                    plan.provider if plan else None,
                    plan.capability if plan else None,
                ):
                    continue
                marks = await con.fetchrow(
                    "SELECT count(*) AS n, count(*) FILTER (WHERE outcome IS NULL) AS open"
                    " FROM flow_exec.compensation_marks WHERE run_id = $1 AND path = $2",
                    run.run_id,
                    path,
                )
                lease = await con.fetchrow(
                    "UPDATE flow_exec.runs SET comp_fence = nextval('flow_exec.fence_seq'),"
                    " comp_worker = $2, comp_marked = false,"
                    " comp_lease_until = clock_timestamp() + $3::interval"
                    " WHERE run_id = $1 RETURNING comp_fence, comp_lease_until",
                    run.run_id,
                    worker,
                    self._lease_span,
                )
                assert lease is not None  # noqa: S101 - the row is locked by this transaction
                await self._own_trace(con, run)
                return CompensationClaim(
                    run_id=run.run_id,
                    path=path,
                    fence=lease["comp_fence"],
                    attempt=marks["n"] + 1,
                    unfinished=marks["open"],
                    worker=worker,
                    lease_until=lease["comp_lease_until"],
                    plan=plan,
                )
            return None

    async def _compensation_row(
        self, con: asyncpg.Connection, claim: CompensationClaim
    ) -> asyncpg.Record:
        row = await con.fetchrow(
            "SELECT r.state, r.comp_fence, r.comp_marked, q.folder, q.workflow,"
            " r.comp_lease_until > clock_timestamp() AS valid"
            " FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
            " WHERE r.run_id = $1 FOR UPDATE OF r",
            claim.run_id,
        )
        if (
            row is None
            or row["state"] != "compensating"
            or row["comp_fence"] != claim.fence
            or not row["valid"]
        ):
            raise FencedError(f"compensation {claim.run_id}/{claim.fence} is no longer valid")
        return row

    async def _compensation_killed(
        self, con: asyncpg.Connection, row: asyncpg.Record, claim: CompensationClaim
    ) -> bool:
        plan = claim.plan
        killed: bool = await con.fetchval(
            "SELECT flow_exec.is_killed($1, $2, $3, $4)",
            row["folder"],
            row["workflow"],
            plan.provider if plan else None,
            plan.capability if plan else None,
        )
        return killed

    async def mark_compensation(self, claim: CompensationClaim) -> None:
        """Attempt mark of a compensation call, directly before the call."""
        async with self._tx() as con:
            row = await self._compensation_row(con, claim)
            if await self._compensation_killed(con, row, claim):
                raise DeferredError(f"run {claim.run_id} is in a killed scope (P-10)")
            await con.execute(
                "UPDATE flow_exec.runs SET comp_marked = true WHERE run_id = $1", claim.run_id
            )
            await con.execute(
                "INSERT INTO flow_exec.compensation_marks (run_id, path, attempt, fence, worker)"
                " VALUES ($1, $2, $3, $4, $5)",
                claim.run_id,
                claim.path,
                claim.attempt,
                claim.fence,
                claim.worker,
            )

    async def heartbeat_compensation(self, claim: CompensationClaim) -> HeartbeatStatus:
        async with self._tx() as con:
            row = await self._compensation_row(con, claim)
            await con.execute(
                "UPDATE flow_exec.runs SET comp_lease_until = clock_timestamp() + $2::interval"
                " WHERE run_id = $1",
                claim.run_id,
                self._lease_span,
            )
            if await self._compensation_killed(con, row, claim):
                return HeartbeatStatus.ABORT
            return HeartbeatStatus.CONTINUE

    async def report_compensation(self, claim: CompensationClaim, ok: bool) -> None:
        async with self._tx() as con:
            row = await self._compensation_row(con, claim)
            if not row["comp_marked"]:
                raise InvalidTransitionError("a result needs the attempt mark of the call (AR-13)")
            await con.execute(
                "UPDATE flow_exec.compensation_marks SET outcome = $3"
                " WHERE run_id = $1 AND fence = $2",
                claim.run_id,
                claim.fence,
                "ok" if ok else "failed",
            )
            await con.execute(
                "UPDATE flow_exec.runs SET comp_fence = NULL, comp_worker = NULL,"
                " comp_lease_until = NULL, comp_marked = false WHERE run_id = $1",
                claim.run_id,
            )
            await self._compensation_done(con, await self._load(con, claim.run_id), ok)

    async def _compensation_done(self, con: asyncpg.Connection, run: _Run, ok: bool) -> None:
        if not ok:
            await self._move(con, run, "compensation_failed", "compensate")
            await self._finish(con, run)
            return
        run.compensated.append(run.compensation_pending.pop())
        if run.compensation_pending:
            await con.execute(
                "UPDATE flow_exec.runs SET compensation_pending = $2, compensated = $3"
                " WHERE run_id = $1",
                run.run_id,
                run.compensation_pending,
                run.compensated,
            )
            return
        await self._move(con, run, "compensated", "compensate")
        await self._finish(con, run)

    # -- reading ------------------------------------------------------------------

    async def run(self, run_id: int) -> RunView:
        # One snapshot for run and steps: the planner may append steps between
        # two separate reads.
        async with (
            self._pool.acquire() as con,
            con.transaction(isolation="repeatable_read", readonly=True),
        ):
            row = await con.fetchrow(
                "SELECT r.*, q.state AS queue_state,"
                " CASE WHEN r.state = 'paused' THEN (SELECT j.cause FROM flow_exec.journal j"
                "  WHERE j.run_id = r.run_id ORDER BY j.id DESC LIMIT 1) END AS hold_cause"
                " FROM flow_exec.runs r LEFT JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.run_id = $1",
                run_id,
            )
            if row is None:
                raise RunNotFoundError(str(run_id))
            steps = await con.fetch(
                "SELECT idx, status, attempts, not_sent, output, error, started_at, finished_at"
                " FROM flow_exec.step_states WHERE run_id = $1 ORDER BY idx",
                run_id,
            )
        plans = [StepPlan.from_json(s) for s in row["steps"]]
        return RunView(
            run_id=row["run_id"],
            workflow=row["workflow"],
            folder=row["folder"],
            deployment_digest=row["deployment_digest"],
            state_format=row["state_format"],
            state=row["state"],
            position=row["position"],
            wait_reason=row["wait_reason"],
            finished=row["finished_at"] is not None,
            steps=tuple(
                StepView(
                    plans[s["idx"]].id,
                    s["status"],
                    s["attempts"],
                    s["not_sent"],
                    s["output"],
                    s["error"],
                    started_at=s["started_at"],
                    finished_at=s["finished_at"],
                    type=plans[s["idx"]].type,
                    provider=plans[s["idx"]].provider,
                    capability=plans[s["idx"]].capability,
                )
                for s in steps
            ),
            compensation_pending=tuple(row["compensation_pending"]),
            compensated=tuple(row["compensated"]),
            leased=row["queue_state"] == "leased",
            queue_state=row["queue_state"],
            input=row["input"],
            started_at=row["created_at"],
            output=row["output"],
            notes=row["notes"],
            started_by=row["started_by"],
            run_mode=row["run_mode"],
            erased_at=row["erased_at"],
            restricted=row["restricted"],
            traceparent=row["traceparent"],
            own_trace=row["own_trace"],
            retry_of=row["retry_of"],
            origin_run=row["origin_run"],
            failed_step=row["failed_step"],
            error_class=row["error_class"],
            error_code=row["error_code"],
            stuck_reason=row["stuck_reason"],
            identity=_identity_record(row),
            correlation_id=row["correlation_id"],
            hold_cause=row["hold_cause"],
            held=row["held_reason"] is not None,
            trigger_event=row["trigger_event"],
            start_key=row["start_key"],
        )

    async def ending(self, run_id: int) -> RunEnding | None:
        """How run ``run_id`` ended; None for one that goes on or is gone."""
        row = await self._pool.fetchrow(
            "SELECT r.workflow, r.folder, r.state, r.own_trace, r.created_at AS started_at,"
            " r.finished_at, r.error_class, r.error_code,"
            # A hold leaves an error at a run that did not fail, so the
            # journal decides.
            " EXISTS (SELECT 1 FROM flow_exec.journal j WHERE j.run_id = r.run_id"
            "  AND j.target = 'failed') AS failed,"
            " (SELECT s.error #>> '{detail,class}' FROM flow_exec.step_states s"
            "  WHERE s.run_id = r.run_id AND s.status = 'failed'"
            "  AND r.steps -> s.idx ->> 'id' = r.failed_step"
            "  ORDER BY s.idx DESC LIMIT 1) AS step_class,"
            " coalesce(r.error_class = 'tools_limit'"
            "  AND r.output #> '{error,detail,max_total_tokens}' IS NOT NULL, false) AS budget"
            " FROM flow_exec.runs r WHERE r.run_id = $1 AND r.finished_at IS NOT NULL",
            run_id,
        )
        return None if row is None else RunEnding(**dict(row))

    async def figures(self, workflow: str, since: dt.datetime) -> list[ops.StateFigures]:
        """Runs of a workflow since a point in time by state (#63)."""
        async with self._pool.acquire() as con:
            return await ops.workflow_figures(con, workflow, since)

    async def step_figures(self, workflow: str, since: dt.datetime) -> list[ops.StepFigures]:
        """Ended steps of a workflow since a point in time by step id (#66)."""
        async with self._pool.acquire() as con:
            return await ops.step_figures(con, workflow, since)

    async def digest_figures(self, workflow: str, since: dt.datetime) -> list[ops.DigestFigures]:
        """Runs of a workflow since a point in time by deployment and state (#66)."""
        async with self._pool.acquire() as con:
            return await ops.digest_figures(con, workflow, since)

    async def week_figures(self, workflow: str, since: dt.datetime) -> list[ops.WeekFigures]:
        """Runs of a workflow since a point in time by week and state (#66)."""
        async with self._pool.acquire() as con:
            return await ops.week_figures(con, workflow, since)

    async def check_runs_among(self, run_ids: list[int]) -> set[int]:
        """The runs of ``run_ids`` in the check folder (#66)."""
        async with self._pool.acquire() as con:
            return await ops.check_runs_among(con, run_ids)

    async def runs(  # noqa: PLR0913 - one argument per filter of the search
        self,
        *,
        workflow: str | None = None,
        state: str | None = None,
        before: int | None = None,
        limit: int = 50,
        key: str | None = None,
        error_class: str | None = None,
        digest: str | None = None,
        folder: str | None = None,
        since: dt.datetime | None = None,
        until: dt.datetime | None = None,
        stuck: bool | None = None,
        retry_of: int | None = None,
        note: tuple[str, str] | None = None,
    ) -> list[RunSummary]:
        """Newest runs first; ``before`` pages by run id (FA-19).

        The search of ADR 0116: ``key`` is a start key, the key of a
        signal-or-start run, the concurrency key (with or without the
        workflow name in front) or the correlation an unfinished run waits
        for; ``folder`` includes the folders below; ``since`` and ``until``
        bound the start time; ``stuck`` reads the watchdog flag; ``note``
        is a name and the start of the text of a note (ADR 0187), case
        ignored. Who may see a found run is the caller's to check.
        """
        conds: list[str] = []
        args: list[Any] = []

        def add(sql: str, value: Any) -> None:
            args.append(value)
            conds.append(sql.replace("?", f"${len(args)}"))

        if workflow is not None:
            add("workflow = ?", workflow)
        if state is not None:
            add("state = ?", state)
        if before is not None:
            add("run_id < ?::bigint", before)
        if error_class is not None:
            add("error_class = ?", error_class)
        if digest is not None:
            add("deployment_digest = ?", digest)
        if folder is not None:
            add("(folder = ?::text OR starts_with(folder, ?::text || '/'))", folder.strip("/"))
        if since is not None:
            add("created_at >= ?::timestamptz", since)
        if until is not None:
            add("created_at <= ?::timestamptz", until)
        if retry_of is not None:
            add("retry_of = ?::bigint", retry_of)
        if stuck is not None:
            conds.append(f"stuck_reason IS {'NOT ' if stuck else ''}NULL")
        if note is not None:
            args.append(note[0])
            add(f"starts_with(lower(notes ->> ${len(args)}::text), lower(?::text))", note[1])
        if key is not None:
            add(
                "(start_key = ?::text OR live_key = ?::text"
                " OR right(live_key, length(?::text) + 1) = ':' || ?::text"
                " OR concurrency_key = ?::text OR concurrency_key = workflow || ':' || ?::text"
                " OR (finished_at IS NULL AND state = 'waiting'"
                "  AND steps -> position -> 'config' ->> 'correlation' = ?::text))",
                key,
            )
        args.append(max(1, min(limit, 500)))
        where = " AND ".join(conds) or "true"
        query = (
            "SELECT run_id, workflow, folder, deployment_digest, state, wait_reason,"  # noqa: S608 - fixed fragments, values as parameters
            " created_at, finished_at, started_by, run_mode, restricted, retry_of,"
            " failed_step, error_class, stuck_reason, trigger_kind, identity_kind, subject,"
            " initiator_azp, initiator_sub,"
            # The step a run waits or holds at, for the run list (#66).
            " CASE WHEN state IN ('waiting', 'paused', 'needs_review', 'needs_reauth')"
            "  THEN steps -> position ->> 'id' END AS at_step"
            " FROM flow_exec.runs"
            f" WHERE {where} ORDER BY run_id DESC LIMIT ${len(args)}"
        )
        rows = await self._pool.fetch(query, *args)
        return [_summary(r) for r in rows]

    # -- failure handler round and watchdog (ADR 0116) -----------------------------

    async def failures(self, limit: int = 100, *, after: int = 0) -> list[FailedRun]:
        """Runs that ended failed or timed out and that the handler round has
        not looked at yet, oldest first, by run id after ``after``. Metadata
        only."""
        rows = await self._pool.fetch(
            "SELECT r.run_id, r.workflow, r.folder, r.deployment_digest, r.state,"
            " r.failed_step, r.error_class, r.error_code, r.started_by, r.start_key,"
            " CASE WHEN jsonb_typeof(r.input) = 'object' THEN r.input ->> 'source' END AS source"
            " FROM flow_exec.failure_notices n JOIN flow_exec.runs r USING (run_id)"
            " WHERE n.outcome = 'pending' AND r.finished_at IS NOT NULL AND r.run_id > $2"
            " ORDER BY r.run_id LIMIT $1",
            max(1, min(limit, 1000)),
            after,
        )
        return [
            FailedRun(
                r["run_id"],
                r["workflow"],
                r["folder"],
                r["deployment_digest"],
                r["state"],
                r["failed_step"],
                r["error_class"] or "failed",
                r["error_code"],
                r["started_by"],
                r["source"],
                r["start_key"],
            )
            for r in rows
        ]

    async def notice_failure(
        self,
        run_id: int,
        outcome: str,
        *,
        handler: str | None = None,
        handler_run: int | None = None,
    ) -> bool:
        """Record what the handler round did with a failure; False when it
        was recorded before."""
        if not outcome or outcome == "pending":
            raise ValueError("a notice needs its outcome")
        async with self._tx() as con:
            done: str = await con.execute(
                "UPDATE flow_exec.failure_notices SET outcome = $2, handler = $3,"
                " handler_run = $4, at = clock_timestamp()"
                " WHERE run_id = $1 AND outcome = 'pending'",
                run_id,
                outcome,
                handler,
                handler_run,
            )
            return done.rsplit(maxsplit=1)[-1] == "1"

    async def handler_starts(self, workflow: str, window_s: float) -> int:
        """Handler runs started for failures of ``workflow`` within the last
        ``window_s`` seconds; a run that stands for several failures counts
        once."""
        count: int = await self._pool.fetchval(
            "SELECT count(DISTINCT n.handler_run) FROM flow_exec.failure_notices n"
            " JOIN flow_exec.runs r USING (run_id) WHERE r.workflow = $1"
            " AND n.handler_run IS NOT NULL"
            " AND n.at > clock_timestamp() - make_interval(secs => $2::float8)",
            workflow,
            window_s,
        )
        return count

    async def failure_notice(self, run_id: int) -> dict[str, Any] | None:
        row = await self._pool.fetchrow(
            "SELECT outcome, handler, handler_run FROM flow_exec.failure_notices WHERE run_id = $1",
            run_id,
        )
        return None if row is None else dict(row)

    async def flag_stuck(
        self, *, overdue_s: float, long_wait_s: Mapping[str, float], queue_age_s: float
    ) -> list[StuckRun]:
        """Set the watchdog flag of unfinished runs and clear the flags that
        no longer hold; returns the runs flagged in this call.

        ``wait_overdue``: the due time of a wait passed more than
        ``overdue_s`` ago and the run still waits. ``wait_long``: a wait
        without a due time is older than the limit of its reason
        (``long_wait_s``: approval, signal). ``queue_age``: a step has been
        ready for longer than ``queue_age_s`` and no worker took it.
        """
        reasons = list(long_wait_s)
        async with self._tx() as con:
            rows = await con.fetch(
                "WITH cand AS (SELECT r.run_id, CASE"
                " WHEN q.state = 'waiting' AND r.state = 'waiting' AND q.due_at IS NOT NULL"
                "  AND q.due_at < clock_timestamp() - make_interval(secs => $1::float8)"
                "  THEN 'wait_overdue'"
                " WHEN q.state = 'waiting' AND r.state = 'waiting' AND q.due_at IS NULL"
                "  AND (SELECT max(j.at) FROM flow_exec.journal j WHERE j.run_id = r.run_id"
                "   AND j.target = 'waiting') < clock_timestamp() - make_interval(secs => ("
                "   SELECT t.s FROM unnest($2::text[], $3::float8[]) AS t(k, s)"
                "   WHERE t.k = r.wait_reason))"
                "  THEN 'wait_long'"
                " WHEN q.state = 'ready'"
                "  AND q.due_at < clock_timestamp() - make_interval(secs => $4::float8)"
                "  THEN 'queue_age' END AS reason"
                " FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
                " WHERE r.finished_at IS NULL),"
                " cleared AS (UPDATE flow_exec.runs r SET stuck_reason = NULL, stuck_since = NULL"
                "  FROM cand c WHERE c.run_id = r.run_id AND c.reason IS NULL"
                "  AND r.stuck_reason IS NOT NULL RETURNING 1)"
                " UPDATE flow_exec.runs r SET stuck_reason = c.reason,"
                "  stuck_since = clock_timestamp() FROM cand c WHERE c.run_id = r.run_id"
                "  AND c.reason IS NOT NULL AND r.stuck_reason IS DISTINCT FROM c.reason"
                " RETURNING r.run_id, r.workflow, r.folder, r.stuck_reason, r.stuck_since",
                overdue_s,
                reasons,
                [float(long_wait_s[k]) for k in reasons],
                queue_age_s,
            )
        flags = [
            StuckRun(r["run_id"], r["workflow"], r["folder"], r["stuck_reason"], r["stuck_since"])
            for r in rows
        ]
        return sorted(flags, key=lambda f: f.run_id)

    async def stuck_counts(self) -> dict[str, int]:
        """Flagged runs per reason (metric of the watchdog)."""
        rows = await self._pool.fetch(
            "SELECT stuck_reason, count(*) AS n FROM flow_exec.runs"
            " WHERE stuck_reason IS NOT NULL GROUP BY 1 ORDER BY 1"
        )
        return {r["stuck_reason"]: int(r["n"]) for r in rows}

    async def waits(self, reason: str, limit: int = 500) -> list[WaitView]:
        """Runs waiting for ``reason``, oldest wait first (ADR 0077)."""
        rows = await self._pool.fetch(
            "SELECT r.run_id, r.position, r.workflow, r.folder, r.deployment_digest,"
            " r.started_by, q.due_at, r.steps -> r.position AS step,"
            " (SELECT max(j.at) FROM flow_exec.journal j WHERE j.run_id = r.run_id"
            "  AND j.target = 'waiting') AS since"
            " FROM flow_exec.runs r JOIN flow_exec.queue q USING (run_id)"
            " WHERE r.state = 'waiting' AND r.wait_reason = $1 AND q.state = 'waiting'"
            " ORDER BY since, r.run_id LIMIT $2",
            reason,
            max(1, min(limit, 5000)),
        )
        out = []
        for r in rows:
            step = r["step"] if isinstance(r["step"], dict) else {}
            out.append(
                WaitView(
                    r["run_id"],
                    r["position"],
                    str(step.get("id", "")),
                    step.get("config"),
                    r["workflow"],
                    r["folder"],
                    r["deployment_digest"],
                    r["started_by"],
                    r["since"],
                    r["due_at"],
                )
            )
        return out

    async def set_wait_due(self, run_id: int, position: int, due_at: dt.datetime) -> bool:
        """Set the due time of the wait at ``position``; False when the run no
        longer waits there (ADR 0077: working time is computed outside)."""
        async with self._tx() as con:
            done: str = await con.execute(
                "UPDATE flow_exec.queue q SET due_at = $3 FROM flow_exec.runs r"
                " WHERE q.run_id = $1 AND r.run_id = q.run_id AND q.state = 'waiting'"
                " AND r.state = 'waiting' AND r.position = $2 AND q.idx = $2",
                run_id,
                position,
                due_at,
            )
            return done.rsplit(maxsplit=1)[-1] == "1"

    async def journal(self, run_id: int) -> list[JournalRow]:
        async with self._pool.acquire() as con:
            rows = await con.fetch(
                "SELECT source, target, cause, epoch FROM flow_exec.journal"
                " WHERE run_id = $1 ORDER BY id",
                run_id,
            )
        return [JournalRow(r["source"], r["target"], r["cause"], r["epoch"]) for r in rows]

    async def metrics(self) -> Metrics:
        """Queue depth and the age of the oldest snapshot (OP-10, spec change 4)."""
        async with self._pool.acquire() as con:
            depth = {
                r["state"]: r["n"]
                for r in await con.fetch(
                    "SELECT state, count(*) AS n FROM flow_exec.queue GROUP BY state"
                )
            }
            ready_age: float = await con.fetchval(
                "SELECT coalesce(extract(epoch FROM clock_timestamp() - min(due_at)), 0)::float8"
                " FROM flow_exec.queue WHERE state = 'ready' AND due_at <= clock_timestamp()"
            )
            xmin_age: int = await con.fetchval(
                "SELECT greatest("
                " (SELECT coalesce(max(age(backend_xmin)), 0) FROM pg_stat_activity"
                "  WHERE backend_xmin IS NOT NULL AND pid <> pg_backend_pid()),"
                " (SELECT coalesce(max(age(xmin)), 0) FROM pg_replication_slots"
                "  WHERE xmin IS NOT NULL),"
                " (SELECT coalesce(max(age(transaction)), 0) FROM pg_prepared_xacts))"
            )
            review_rows = await con.fetch(
                "SELECT r.workflow, count(*) AS runs,"
                " count(*) FILTER (WHERE EXISTS (SELECT 1 FROM flow_exec.journal j"
                "  WHERE j.run_id = r.run_id AND j.target = 'needs_review')) AS reviews"
                " FROM flow_exec.runs r WHERE r.created_at > clock_timestamp() - $1::interval"
                " GROUP BY r.workflow ORDER BY r.workflow",
                REVIEW_RATE_WINDOW,
            )
            provider_rows = await con.fetch(
                "SELECT s.step->>'provider' AS provider, count(DISTINCT r.run_id) AS runs,"
                " count(DISTINCT r.run_id) FILTER (WHERE st.reviewed) AS reviews"
                " FROM flow_exec.runs r"
                " CROSS JOIN LATERAL jsonb_array_elements(r.steps) WITH ORDINALITY AS s(step, n)"
                " JOIN flow_exec.step_states st ON st.run_id = r.run_id AND st.idx = s.n - 1"
                " WHERE r.created_at > clock_timestamp() - $1::interval"
                " AND s.step->>'provider' IS NOT NULL AND (st.attempts > 0 OR st.reviewed)"
                " GROUP BY 1 ORDER BY 1",
                REVIEW_RATE_WINDOW,
            )
            txn_age: float = await con.fetchval(
                "SELECT coalesce(max(extract(epoch FROM clock_timestamp() - xact_start)), 0)"
                "::float8 FROM pg_stat_activity"
                " WHERE xact_start IS NOT NULL AND pid <> pg_backend_pid()"
            )
        alerts = []
        if xmin_age > self._xmin_age_alert:
            alerts.append("oldest_xmin_age")
        if txn_age > self._transaction_age_alert_s:
            alerts.append("oldest_transaction")
        rates = tuple(ReviewRate(r["workflow"], r["runs"], r["reviews"]) for r in review_rows)
        alerts.extend(
            f"review_rate:{r.workflow}"
            for r in rates
            if r.reviews >= REVIEW_RATE_MIN_CASES and r.rate > REVIEW_RATE_ALERT
        )
        provider_rates = tuple(
            ProviderReviewRate(r["provider"], r["runs"], r["reviews"]) for r in provider_rows
        )
        alerts.extend(
            f"review_rate_provider:{r.provider}"
            for r in provider_rates
            if r.reviews >= REVIEW_RATE_MIN_CASES and r.rate > REVIEW_RATE_ALERT
        )
        return Metrics(
            queue={s: depth.get(s, 0) for s in ("ready", "leased", "waiting", "held")},
            oldest_ready_age_s=float(ready_age),
            oldest_xmin_age=int(xmin_age),
            oldest_transaction_s=float(txn_age),
            alerts=tuple(alerts),
            review_rates=rates,
            provider_review_rates=provider_rates,
        )

    async def audit(
        self,
        run_id: int | None = None,
        *,
        limit: int | None = None,
        action: str | None = None,
        actors: Collection[str] | None = None,
        since: dt.datetime | None = None,
        until: dt.datetime | None = None,
    ) -> list[AuditRow]:
        """The run audit, of one run with ``run_id``, oldest first. With
        ``limit`` only the newest ``limit`` rows; ``action``, ``actors`` and
        the period ``since`` to ``until`` (both included) filter in the
        database before the limit, so a page never reads the whole audit,
        which grows by one row per start."""
        if limit is not None and limit < 1:
            raise ValueError("limit is at least 1")
        names = None if actors is None else sorted(set(actors))
        async with self._pool.acquire() as con:
            rows = await con.fetch(
                "SELECT action, actor, reason, run_id, scope, detail, at FROM flow_exec.audit"
                " WHERE ($1::bigint IS NULL OR run_id = $1)"
                " AND ($2::text IS NULL OR action = $2)"
                " AND ($3::text[] IS NULL OR actor = ANY($3::text[]))"
                " AND ($5::timestamptz IS NULL OR at >= $5)"
                " AND ($6::timestamptz IS NULL OR at <= $6)"
                " ORDER BY id DESC LIMIT $4",
                run_id,
                action,
                names,
                limit,
                since,
                until,
            )
        return [
            AuditRow(
                r["action"], r["actor"], r["reason"], r["run_id"], r["scope"], r["detail"], r["at"]
            )
            for r in reversed(rows)
        ]

    async def compensating(self, limit: int = 100) -> list[int]:
        """Runs whose compensations are due, oldest first (AR-17)."""
        async with self._pool.acquire() as con:
            rows = await con.fetch(
                "SELECT run_id FROM flow_exec.runs WHERE state = 'compensating'"
                " AND finished_at IS NULL ORDER BY run_id LIMIT $1",
                limit,
            )
        return [r["run_id"] for r in rows]

    # -- data-subject rights and retention (DS-09, DS-02; ADR 0087, 0088) ----------

    async def find_runs(
        self,
        *,
        started_by: str | None = None,
        values: tuple[str, ...] = (),
        limit: int = 500,
        before: int | None = None,
    ) -> list[FoundRun]:
        """Runs started by ``started_by`` or whose payload (input, output, step
        outputs and errors) holds one of ``values`` as a whole string at any
        depth, or whose notes (ADR 0187) contain one, since a note is text
        built around values; newest first, with ``before`` only older ones.
        Erased runs hold no payload and no starter."""
        wanted = [v for v in values if v]
        if not started_by and not wanted:
            return []
        rows = await self._pool.fetch(
            "SELECT r.run_id, r.workflow, r.folder, r.deployment_digest, r.state,"  # noqa: S608
            " r.wait_reason, r.created_at, r.finished_at, r.started_by, r.run_mode,"
            " r.restricted,"
            f" {_BY_ITSELF} AS by_itself"
            " FROM flow_exec.runs r"
            " WHERE ($4::bigint IS NULL OR r.run_id < $4)"
            " AND (($1::text <> '' AND r.started_by = $1)"
            " OR (cardinality($2::text[]) > 0 AND r.erased_at IS NULL AND EXISTS ("
            "  SELECT 1 FROM unnest($2::text[]) AS v(value),"
            "  LATERAL (SELECT jsonb_build_object('v', v.value) AS vars) AS x"
            "  WHERE jsonb_path_exists(r.input, '$.** ? (@ == $v)', x.vars)"
            "  OR jsonb_path_exists(r.output, '$.** ? (@ == $v)', x.vars)"
            "  OR EXISTS (SELECT 1 FROM jsonb_each_text(coalesce(r.notes, '{}'::jsonb)) n"
            "   WHERE strpos(n.value, v.value) > 0)"
            "  OR EXISTS (SELECT 1 FROM flow_exec.step_states s WHERE s.run_id = r.run_id"
            "   AND (jsonb_path_exists(s.output, '$.** ? (@ == $v)', x.vars)"
            "   OR jsonb_path_exists(s.error, '$.** ? (@ == $v)', x.vars))))))"
            " ORDER BY r.run_id DESC LIMIT $3",
            started_by or "",
            wanted,
            max(1, min(limit, 500)),
            before,
        )
        return [FoundRun(**vars(_summary(r)), by_itself=r["by_itself"]) for r in rows]

    async def erase_run(self, run_id: int, *, actor: str, reason: str) -> bool:
        """Erase the payload of a finished run: input, output, step outputs,
        the rendered step configurations, error details (class and code
        stay) and the person who started it. Returns False when it was
        erased before. The erasure is audited (AR-48)."""
        if not actor or not reason:
            raise ValueError("erase needs an actor and a reason (AR-48)")
        async with self._tx() as con:
            row = await con.fetchrow(
                "SELECT state, finished_at, erased_at FROM flow_exec.runs"
                " WHERE run_id = $1 FOR UPDATE",
                run_id,
            )
            if row is None:
                raise RunNotFoundError(str(run_id))
            if row["finished_at"] is None:
                raise InvalidTransitionError(f"run {run_id} is not finished ({row['state']})")
            if row["erased_at"] is not None:
                return False
            await self._audit(
                con, "erase", actor, reason, run_id=run_id, detail={"state": row["state"]}
            )
            await con.execute("SELECT set_config('flow_exec.erase', $1, true)", str(run_id))
            await con.execute(
                "UPDATE flow_exec.runs SET input = NULL, output = NULL, notes = NULL,"
                " started_by = '',"
                " erased_at = clock_timestamp(), steps = (SELECT coalesce(jsonb_agg("
                "  e || jsonb_build_object('config', NULL, 'idempotency_key', NULL)"
                "  ORDER BY i), '[]'::jsonb)"
                "  FROM jsonb_array_elements(steps) WITH ORDINALITY AS t(e, i))"
                " WHERE run_id = $1",
                run_id,
            )
            await con.execute(
                "UPDATE flow_exec.step_states SET output = NULL, error = CASE"
                " WHEN jsonb_typeof(error) = 'object' THEN nullif(jsonb_strip_nulls("
                "  jsonb_build_object('class', error->'class', 'code', error->'code')),"
                "  '{}'::jsonb) END WHERE run_id = $1",
                run_id,
            )
            return True

    async def restricted_among(self, run_ids: Iterable[int]) -> frozenset[int]:
        """The runs of ``run_ids`` whose processing is restricted (Art. 18)."""
        return await restricted_runs(self._pool, run_ids)

    async def restrict_run(self, run_id: int, on: bool, *, actor: str, reason: str) -> None:
        """Restrict processing (Art. 18) or lift the restriction. A running or
        waiting run pauses (cause ``restricted``) and no kill switch releases
        it; lifting resumes it unless a kill switch holds it. A finished run
        only carries the flag. Other states are refused: a queued run has not
        been processed yet, a run in review or re-authentication waits for a
        person."""
        action = "restrict_on" if on else "restrict_off"
        if not actor or not reason:
            raise ValueError(f"{action} needs an actor and a reason (AR-48)")
        async with self._tx() as con:
            finished = await con.fetchval(
                "SELECT finished_at IS NOT NULL FROM flow_exec.runs WHERE run_id = $1", run_id
            )
            if finished is None:
                raise RunNotFoundError(str(run_id))
            if finished:
                await self._audit(con, action, actor, reason, run_id=run_id)
                await con.execute("SELECT set_config('flow_exec.restrict', $1, true)", str(run_id))
                await con.execute(
                    "UPDATE flow_exec.runs SET restricted = $2 WHERE run_id = $1", run_id, on
                )
                return
            run = await self._load(con, run_id)
            if on and run.state not in ("running", "waiting", "paused"):
                raise InvalidTransitionError(f"run {run_id} in state {run.state} is not processed")
            await self._audit(
                con, action, actor, reason, run_id=run_id, detail={"state": run.state}
            )
            await con.execute(
                "UPDATE flow_exec.runs SET restricted = $2 WHERE run_id = $1", run_id, on
            )
            if on and run.state in ("running", "waiting"):
                await self._move(con, run, "paused", "restricted")
                await self._queue_hold(con, run, keep_lease=True)
            elif (
                not on
                and run.state == "paused"
                and not await self._revoked(con, run_id)
                and not await self._held(con, run_id)
            ):
                killed = await con.fetchval(
                    "SELECT flow_exec.is_killed(folder, workflow, provider, capability)"
                    " FROM flow_exec.queue WHERE run_id = $1",
                    run_id,
                )
                if not killed:
                    await self._move(con, run, "running", "restriction_lifted")
                    await self._release_hold(con, run)

    async def expired_runs(
        self, finished_before: dt.datetime, *, after: int = 0, limit: int = 500
    ) -> list[FinishedRun]:
        """Finished runs that ended before ``finished_before`` and whose payload
        is still kept, by run id after ``after``."""
        rows = await self._pool.fetch(
            "SELECT run_id, workflow, folder, deployment_digest, state, finished_at, restricted"
            " FROM flow_exec.runs WHERE finished_at IS NOT NULL AND erased_at IS NULL"
            " AND finished_at < $1 AND run_id > $2 ORDER BY run_id LIMIT $3",
            finished_before,
            after,
            max(1, min(limit, 5000)),
        )
        return [
            FinishedRun(
                r["run_id"],
                r["workflow"],
                r["folder"],
                r["deployment_digest"],
                r["state"],
                r["finished_at"],
                r["restricted"],
            )
            for r in rows
        ]

    async def drop_runs(self, finished_before: dt.datetime, limit: int = 1000) -> list[int]:
        """Drop erased runs that ended before ``finished_before`` with their
        steps, marks and journal; they stay as counts per day, workflow and
        state (GW-32). The operator audit is append-only and stays."""
        async with self._tx() as con:
            rows = await con.fetch(
                "WITH gone AS (DELETE FROM flow_exec.runs WHERE run_id IN ("
                "  SELECT run_id FROM flow_exec.runs WHERE erased_at IS NOT NULL"
                "  AND finished_at < $1 ORDER BY run_id LIMIT $2)"
                "  RETURNING run_id, workflow, state, finished_at),"
                " agg AS (SELECT (finished_at AT TIME ZONE 'UTC')::date AS day, workflow, state,"
                "  count(*) AS runs FROM gone GROUP BY 1, 2, 3),"
                " ins AS (INSERT INTO flow_exec.run_daily AS d SELECT * FROM agg"
                "  ON CONFLICT (day, workflow, state) DO UPDATE SET runs = d.runs + EXCLUDED.runs"
                "  RETURNING 1)"
                " SELECT run_id FROM gone ORDER BY run_id",
                finished_before,
                max(1, min(limit, 10000)),
            )
            ids = [int(r["run_id"]) for r in rows]
            if ids:
                for table in (
                    "step_states",
                    "attempt_marks",
                    "compensation_marks",
                    "journal",
                    "failure_notices",
                ):
                    await con.execute(
                        f"DELETE FROM flow_exec.{table} WHERE run_id = ANY($1::bigint[])",  # noqa: S608 - fixed names
                        ids,
                    )
            return ids


def _summary(r: asyncpg.Record) -> RunSummary:
    return RunSummary(
        r["run_id"],
        r["workflow"],
        r["folder"],
        r["deployment_digest"],
        r["state"],
        r["wait_reason"],
        r["created_at"],
        r["finished_at"] is not None,
        r["started_by"],
        r["run_mode"],
        r["restricted"],
        r.get("retry_of"),
        r.get("failed_step"),
        r.get("error_class"),
        r.get("stuck_reason"),
        _identity_record(r),
        r["finished_at"],
        r.get("at_step"),
    )


def _identity_record(r: asyncpg.Record) -> dict[str, Any] | None:
    """The identity of a run as D-06 shows it; None for a run started
    before runs carried one."""
    if r.get("identity_kind") is None:
        return None
    return {
        "trigger": r["trigger_kind"],
        "identity_kind": r["identity_kind"],
        "subject": r["subject"],
        "initiator": {"module_azp": r["initiator_azp"], "sub": r["initiator_sub"]},
    }


def _continued_identity(row: asyncpg.Record, started_by: str) -> RunIdentity:
    """The identity of a run that continues ``row`` at its failed step
    (ADR 0116): a person run acts as the person who continues it, a service
    run keeps its account and names that person as initiator. A run without
    an identity is not continued under a guessed one."""
    if row.get("identity_kind") is None:
        raise ResumeRefusedError("no_identity", RunIdentityError(MISSING, "no identity").text_en)
    try:
        return for_run(
            "manual",
            str(row["run_mode"]),
            service_account=row["subject"],
            person=started_by,
            initiator_sub=started_by,
        )
    except RunIdentityError as exc:
        raise ResumeRefusedError("no_identity", exc.text_en) from exc


def _seed(row: asyncpg.Record, states: list[asyncpg.Record]) -> _Seed:
    """The records of a finished run a continued run starts with, or the
    refusal (ADR 0116). Steps that succeeded are kept with their output;
    everything else is planned again by the planner."""
    run_id = row["run_id"]
    if not row["planned"]:
        raise ResumeRefusedError("not_planned")
    if row["finished_at"] is None:
        raise ResumeRefusedError("state", row["state"])
    if row["state"] in ("compensated", "compensation_failed"):
        raise ResumeRefusedError("compensated", row["state"])
    if row["state"] not in _RESUMABLE:
        raise ResumeRefusedError("state", row["state"])
    if row["erased_at"] is not None:
        raise ResumeRefusedError("erased")
    if row["restricted"]:
        raise ResumeRefusedError("restricted")
    documents = list(row["steps"])
    plans: list[Any] = []
    outputs: list[Any] = []
    for state in states:
        document = documents[state["idx"]]
        if state["status"] == "succeeded":
            plans.append(document)
            outputs.append(state["output"])
            continue
        plan = StepPlan.from_json(document)
        if state["status"] in ("marked", "unclear") and plan.repeatability == "at_most_once":
            raise ResumeRefusedError("unclear_call", plan.id)
        if (plan.type or "").split("@", 1)[0] in _RUNS_OF_RUNS:
            raise ResumeRefusedError("run_of_runs", plan.id)
    return _Seed(
        retry_of=run_id,
        origin_run=row["origin_run"] or run_id,
        plan_time=row["plan_time"] or row["created_at"],
        plans=plans,
        outputs=outputs,
    )
