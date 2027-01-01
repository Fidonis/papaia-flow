"""One run per accepted event (AR-53, OP-105).

The consumer takes accepted events in order of acceptance and starts a run of
the bound workflow for each. The start carries the sequence number of the
event; a second start after a crash returns the first run (engine migration
0004). The overlap rule of the subscription maps to the concurrency key of the
run (AR-19 "Überlappungsschutz"):

* ``allow``: no limit;
* ``queue``: one run per subscription at a time, the next waits;
* ``skip``: one run per subscription at a time, an event arriving while a run
  is active starts no run; this is audited.

With ``admit`` the trigger's filter ``when`` decides first: an event it does
not admit starts no run, and this is audited as ``skipped_filter``.

With ``signal`` an event of a signalling trigger wakes the waiting runs of
its workflow with the matching correlation instead of starting one (FA-35,
ADR 0095). This is audited as ``signalled`` with the woken runs, as
``signal_unmatched`` when none waits, or as ``signal_failed`` when the
correlation cannot be computed. The woken runs are recorded with the event
(``flow_providers.signals``): their step output holds its envelope, so the
event keeps its payload and its artifacts until each of them is erased
(:mod:`papaia_flow_contract.artifact_holds`).

Every run acts under a named identity (FL-14, D-06): ``identify`` names the
declared service account of the trigger's workflow. An event of a workflow
without one starts no run; this is audited as ``refused_identity`` with the
code, so refused events are counted and logged (FLO-28-A3). Without
``identify`` no event starts a run. The event itself never names the
identity: a document owner in it is data (FLO-28-A6).

A signalling trigger with ``or_start`` (ADR 0116) starts a run when no run
waits for the correlation. The start carries a key that admits one unfinished
run per workflow, signal and correlation: a second event that arrives before
the started run reaches its wait finds that run instead of starting another.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

import asyncpg

from papaia_flow_contract import tracing
from papaia_flow_engine.interface import NOBODY_ENTERED, ConcurrencyLimitError, RunStart
from papaia_flow_engine.run_identity import (
    OWNER_DELEGATION_MISSING,
    RunIdentity,
    RunIdentityError,
    missing_code,
)


class Starter(Protocol):
    async def start(self, start: RunStart) -> int: ...

    async def deliver_signal(
        self,
        name: str,
        correlation: str,
        payload: Any = None,
        workflow: str | None = None,
        *,
        told_at: dt.datetime | None = None,
    ) -> list[int]: ...


# (subscription, deployment digest, event envelope) -> whether a run starts.
Admit = Callable[[str, str, Any], Awaitable[bool]]
# (subscription, deployment digest, event envelope) -> None to start a run, or
# (signal name, correlation; None when it cannot be computed) to wake one; a
# third element True starts a run when none waits (signal-or-start).
Signal = Callable[
    [str, str, Any],
    Awaitable[tuple[str, str | None] | tuple[str, str | None, bool] | None],
]
# (subscription, deployment digest) -> the identity of the run the trigger
# starts; raises RunIdentityError when the workflow declares none.
Identify = Callable[[str, str], Awaitable[RunIdentity]]
# (person, workflow) -> whether the owner of a workflow in mode 'owner' is
# active and holds an active delegation (ADR 0214); also tells the owner and
# the deputy when not.
OwnerReady = Callable[[str, str], Awaitable[bool]]
LIVE_KEY_MAX = 200


def live_key(workflow: str, signal: str, correlation: str) -> str:
    """Key of the one unfinished run a signal-or-start trigger may start per
    correlation; a correlation too long for the key enters it as its hash."""
    key = f"signal:{workflow}:{signal}:{correlation}"
    if len(key.encode()) <= LIVE_KEY_MAX:
        return key
    return f"signal:{workflow}:{signal}:sha256:{hashlib.sha256(correlation.encode()).hexdigest()}"


@dataclass
class Consumer:
    pool: asyncpg.Pool
    starter: Starter
    run_timeout_s: float | None = None
    admit: Admit | None = None
    signal: Signal | None = None
    identify: Identify | None = None
    owner_ready: OwnerReady | None = None

    async def run_once(self, limit: int = 100) -> int:
        """Start runs for up to ``limit`` accepted events; return how many
        events were handled."""
        handled = 0
        async with self.pool.acquire() as con, con.transaction():
            rows = await con.fetch(
                "SELECT e.seq, e.envelope, s.id AS subscription, s.workflow, s.folder,"
                " s.deployment_digest, s.overlap, s.active, s.provider FROM flow_providers.events e"
                " JOIN flow_providers.subscriptions s ON s.id = e.subscription"
                " WHERE NOT e.consumed ORDER BY e.seq LIMIT $1 FOR UPDATE OF e SKIP LOCKED",
                limit,
            )
            for row in rows:
                action, run_id, detail = await self._handle(row)
                await con.execute(
                    "UPDATE flow_providers.events SET consumed = true, run_id = $2 WHERE seq = $1",
                    row["seq"],
                    run_id,
                )
                if action == "signalled":
                    await con.execute(
                        "INSERT INTO flow_providers.signals (seq, run_id)"
                        " SELECT $1, unnest($2::bigint[]) ON CONFLICT DO NOTHING",
                        row["seq"],
                        [int(r) for r in detail["runs"]],
                    )
                if run_id is None:
                    await con.execute(
                        "INSERT INTO flow_providers.audit (subscription, action, detail)"
                        " VALUES ($1, $2, $3)",
                        row["subscription"],
                        action,
                        {"sequence": row["seq"], **detail},
                    )
                handled += 1
        return handled

    async def _handle(self, row: asyncpg.Record) -> tuple[str, int | None, dict[str, Any]]:
        """What the event does: start a run, wake one (a signalling trigger),
        or nothing; with the audit action when no run starts."""
        # A deactivated subscription (its trigger left the workflow, or the
        # workflow was retired) starts no run; the event stays readable.
        if not row["active"]:
            return "skipped_inactive", None, {}
        if not await self._admitted(row):
            return "skipped_filter", None, {}
        route = None
        if self.signal is not None:
            route = await self.signal(
                row["subscription"], row["deployment_digest"], row["envelope"]
            )
        if route is None:
            return await self._started(row, {})
        name, correlation = route[0], route[1]
        or_start = len(route) > 2 and route[2] is True  # noqa: PLR2004
        if correlation is None:
            return "signal_failed", None, {"signal": name}
        woken = await self.starter.deliver_signal(
            name,
            correlation,
            row["envelope"],
            workflow=row["workflow"],
            **_vouched(row),
        )
        if not woken and or_start:
            # No run waits: start one, or find the one started for this
            # correlation that has not ended (ADR 0116).
            key = live_key(row["workflow"], name, correlation)
            return await self._started(row, {"signal": name}, live_key=key)
        action = "signalled" if woken else "signal_unmatched"
        return action, None, {"signal": name, "runs": woken}

    async def _started(
        self, row: asyncpg.Record, detail: dict[str, Any], live_key: str | None = None
    ) -> tuple[str, int | None, dict[str, Any]]:
        """Start the run of an event; without a named identity none starts and
        the refusal is audited with its code (FL-14, FLO-28-A3)."""
        try:
            return "skipped_overlap", await self._start(row, live_key=live_key), detail
        except RunIdentityError as exc:
            return "refused_identity", None, {**detail, "code": exc.code}

    async def _admitted(self, row: asyncpg.Record) -> bool:
        if self.admit is None:
            return True
        return await self.admit(row["subscription"], row["deployment_digest"], row["envelope"])

    async def _identity(self, row: asyncpg.Record) -> RunIdentity:
        if self.identify is None:
            raise RunIdentityError(missing_code("event"), "no identity source")
        return await self.identify(row["subscription"], row["deployment_digest"])

    async def _start(self, row: asyncpg.Record, live_key: str | None = None) -> int | None:
        identity = await self._identity(row)
        # A person acts in an event run only as the owner (ADR 0214), and
        # only while active with a delegation: otherwise no run starts.
        owner = identity.identity_kind == "person"
        ready = self.owner_ready
        if owner and (ready is None or not await ready(identity.subject, row["workflow"])):
            raise RunIdentityError(OWNER_DELEGATION_MISSING, "the owner holds no delegation")
        overlap = row["overlap"]
        kw: dict[str, object] = {}
        if overlap != "allow":
            kw = {
                "concurrency_key": "subscription:" + row["subscription"],
                "concurrency_max": 1,
                "on_conflict": "reject" if overlap == "skip" else "queue",
            }
        start = RunStart(
            workflow=row["workflow"],
            folder=row["folder"],
            deployment_digest=row["deployment_digest"],
            # The run input is the trigger event itself (the interpreter reads
            # it as `trigger`).
            input=row["envelope"],
            run_timeout_s=self.run_timeout_s,
            trigger_event=row["seq"],
            # OP-29: a trigger run continues the trace of its event (the
            # CloudEvents attribute `traceparent`), else it starts one.
            traceparent=tracing.TraceContext.continue_or_start(
                _traceparent(row["envelope"])
            ).header,
            live_key=live_key,
            run_mode="owner" if owner else "service",
            started_by=identity.subject if owner else "",
            identity=identity,
            told_at=_told_at(row),
            **kw,  # type: ignore[arg-type]
        )
        try:
            return await self.starter.start(start)
        except ConcurrencyLimitError:
            return None


def _vouched(row: asyncpg.Record) -> dict[str, Any]:
    told_at = _told_at(row)
    return {} if told_at is None else {"told_at": told_at}


def _told_at(row: asyncpg.Record) -> dt.datetime | None:
    """Nobody enters anything into the event of a schedule. Who is behind any
    other event is never told of debug by Flow (ADR 0246)."""
    return NOBODY_ENTERED if row.get("provider") == "schedule" else None


def _traceparent(envelope: object) -> str | None:
    if isinstance(envelope, dict):
        value = envelope.get(tracing.HEADER)
        return value if isinstance(value, str) else None
    return None
