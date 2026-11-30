"""Failure handler of a workflow (ADR 0116).

``spec.on_failure: {workflow, channel?}`` names a workflow that flow-control
starts once when a run ends failed or timed out; ``FLOW_FAILURE_HANDLER``
names one for workflows that declare none. A run a person cancelled starts
no handler (the execution layer writes no failure for it).

The handler gets metadata of the failure and never run data: workflow,
folder, deployment digest, run id, final state, failed step, error class and
code, who started the run, a link and the declared channel.

Rules:

* The handler is the active deployment of its name, runs as a service run
  and has a ``workflow@1`` trigger; otherwise no run starts and the failure
  is recorded with the reason.
* No recursion: a failed handler run starts no handler.
* The run of a chunk of a batch starts none (its batch reports the rows); a
  subflow run starts only the handler it declares itself, never the default
  of the installation (its parent fails with it and reports once).
* The start key ``on-failure:<run id>`` makes the start idempotent.
* One failure never holds up another: a handler that admits no further run
  (``concurrency`` with ``on_conflict: reject``) leaves its failure pending
  for a later round; a start that fails for any other reason is tried in
  :data:`START_ATTEMPTS` rounds and then recorded as ``handler_start_failed``.
* A bound per failed workflow: at most ``burst`` handler runs within
  ``window_s`` seconds. The last run the bound leaves stands for all
  failures of the workflow that are pending then: it is started for the
  newest of them with ``further_failures``, the count of the others, which
  are recorded as ``collapsed`` with that run. Failures beyond the bound
  wait for the next window. So many runs failing at once (a bulk retry, an
  outage of a target system) tell their handler a few times, and no failure
  goes untold.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_engine.interface import ConcurrencyLimitError, FailedRun, NotLeaderError
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.run_identity import RunIdentityError
from papaia_flow_interpreter.planner import BATCH_SOURCE, Interpreter, Workflow
from papaia_flow_services import governance
from papaia_flow_services.api_store import Deployments, load_deployment

log = logging.getLogger(__name__)

FAILURE_SOURCE = "urn:papaia:flow:failure"
SUBFLOW_SOURCE = "urn:papaia:flow:subflow"
START_KEY = "on-failure:"
TRIGGER_TYPE = "workflow@1"
# Rounds in which the start of a handler run is tried before the failure is
# recorded as ``handler_start_failed``. Counted in memory: a restart of
# flow-control tries again from one.
START_ATTEMPTS = 3
# Failures one round looks at.
ROUND_MAX = 1000
# Handler runs per failed workflow and window.
BURST = 10
WINDOW_S = 600.0
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


def default_handler(value: str | None) -> str | None:
    """The handler of the installation from ``FLOW_FAILURE_HANDLER``."""
    name = (value or "").strip()
    if not name:
        return None
    if not _NAME.match(name):
        raise ValueError("FLOW_FAILURE_HANDLER must be the name of a workflow")
    return name


def bound(env: Mapping[str, str]) -> dict[str, Any]:
    """The bound of handler runs per failed workflow from
    ``FLOW_FAILURE_HANDLER_BURST`` (runs) and ``FLOW_FAILURE_HANDLER_WINDOW_S``
    (seconds); the defaults where a variable is not set."""
    burst = int(env.get("FLOW_FAILURE_HANDLER_BURST", "").strip() or BURST)
    window = float(env.get("FLOW_FAILURE_HANDLER_WINDOW_S", "").strip() or WINDOW_S)
    if burst < 1 or not window > 0:
        raise ValueError("FLOW_FAILURE_HANDLER_BURST and _WINDOW_S must be positive")
    return {"burst": burst, "window_s": window}


def failure_event(
    failure: FailedRun, *, channel: str | None, public_url: str = "", further: int = 0
) -> dict[str, Any]:
    """The start event of a handler run: metadata of the failure only.
    ``further`` is the number of other failures of the workflow the run
    stands for (``further_failures``, only when there are some)."""
    data: dict[str, Any] = {
        "workflow": failure.workflow,
        "folder": failure.folder,
        "deployment_digest": failure.deployment_digest,
        "run_id": failure.run_id,
        "state": failure.state,
        "failed_step": failure.failed_step,
        "error_class": failure.error_class,
        "error_code": failure.error_code,
        "started_by": failure.started_by,
        "link": f"{public_url.rstrip('/')}/api/v1/runs/{failure.run_id}",
    }
    if channel:
        data["channel"] = channel
    if further:
        data["further_failures"] = further
    return {
        "id": f"failure-{failure.run_id}",
        "source": FAILURE_SOURCE,
        "type": "run.failed",
        "time": dt.datetime.now(dt.UTC).isoformat(),
        "data": data,
    }


@dataclass
class _Round:
    """What one round knows: the pending failures, the concurrency keys
    found full, the start attempts, the room left per failed workflow and
    the failures a run for several already stands for."""

    pending: list[FailedRun]
    full: set[str] = field(default_factory=set)
    tried: dict[int, int] = field(default_factory=dict)
    room: dict[str, int] = field(default_factory=dict)
    done: set[int] = field(default_factory=set)


@dataclass
class FailureHandlers:
    pool: asyncpg.Pool
    layer: PgExecutionLayer
    deployments: Deployments
    interpreter: Interpreter
    default: str | None = None
    public_url: str = ""

    burst: int = BURST
    window_s: float = WINDOW_S

    _attempts: dict[int, int] = field(default_factory=dict, init=False, repr=False)

    async def round(self, limit: int = 100) -> int:
        """Look at the failures not handled yet; returns the handler runs started."""
        pending: list[FailedRun] = []
        after, complete = 0, False
        while len(pending) < ROUND_MAX and not complete:
            page = await self.layer.failures(limit, after=after)
            pending += page
            complete = len(page) < limit
            after = page[-1].run_id if page else after
        state = _Round(pending)
        started = 0
        for failure in pending:
            if failure.run_id not in state.done:
                started += await self._one(failure, state)
        if not complete:
            # Failures the round did not reach keep their count.
            state.tried.update({k: v for k, v in self._attempts.items() if k > after})
        self._attempts = state.tried
        return started

    async def _one(self, failure: FailedRun, state: _Round) -> int:
        """Handle one failure; 1 when a handler run was started. What goes
        wrong here stays with this failure and never ends the round."""
        handler: str | None = None
        run_id: int | None = None
        members = [failure]
        try:
            named = await self._named(failure)
            if isinstance(named, str):
                outcome = named
            else:
                handler = named[0]
                room = await self._room(failure.workflow, state)
                if room <= 0:
                    return 0  # the bound of this window is reached: a later round
                if room == 1:
                    members, named = await self._burst(failure, named, state)
                outcome, run_id = await self._start(
                    members[-1], *named, state.full, len(members) - 1
                )
        except NotLeaderError:
            raise
        except ConcurrencyLimitError:
            # The handler takes no further run now: the failure stays
            # pending and a later round starts its handler.
            return 0
        except Exception as exc:  # noqa: BLE001 - one failure never blocks the others
            attempts = self._attempts.get(failure.run_id, 0) + 1
            log.warning(
                "handler of run %s did not start (attempt %s): %s",
                failure.run_id,
                attempts,
                type(exc).__name__,
            )
            if attempts < START_ATTEMPTS:
                state.tried[failure.run_id] = attempts
                return 0
            outcome = "handler_start_failed"
        if run_id is None:
            # No run stands for anything: only this failure is recorded.
            members = [failure]
        else:
            state.room[failure.workflow] -= 1
        state.done.update(member.run_id for member in members)
        await self._record(members, outcome, handler, run_id)
        return int(run_id is not None)

    async def _record(
        self, members: list[FailedRun], outcome: str, handler: str | None, run_id: int | None
    ) -> None:
        """Write the notices: ``outcome`` for the last of ``members``, the
        failure the handler was started for, ``collapsed`` for the others."""
        told = members[-1]
        for member in members[:-1]:
            await self.layer.notice_failure(
                member.run_id, "collapsed", handler=handler, handler_run=run_id
            )
        recorded = await self.layer.notice_failure(
            told.run_id, outcome, handler=handler, handler_run=run_id
        )
        if recorded and handler is not None:
            detail = {"handler": handler, "outcome": outcome, "handler_run": run_id}
            if len(members) > 1:
                detail["further_failures"] = len(members) - 1
            await governance.append(
                self.pool,
                "run.failure_handler",
                object_kind="run",
                object_id=str(told.run_id),
                actor="flow-control",
                detail=detail,
            )

    async def _room(self, workflow: str, state: _Round) -> int:
        """Handler runs the bound still allows for failures of ``workflow``."""
        if workflow not in state.room:
            used = await self.layer.handler_starts(workflow, self.window_s)
            state.room[workflow] = self.burst - used
        return state.room[workflow]

    async def _burst(
        self, failure: FailedRun, named: tuple[str, str | None], state: _Round
    ) -> tuple[list[FailedRun], tuple[str, str | None]]:
        """The failures the last handler run of a window stands for:
        ``failure`` and the pending later ones of its workflow with the same
        handler, oldest first, and the handler as the newest names it."""
        members, last = [failure], named
        for other in state.pending:
            if (
                other.workflow != failure.workflow
                or other.run_id <= failure.run_id
                or other.run_id in state.done
            ):
                continue
            try:
                theirs = await self._named(other)
            except Exception:  # noqa: BLE001, S112 - it is handled on its own turn
                continue
            if not isinstance(theirs, str) and theirs[0] == named[0]:
                members.append(other)
                last = theirs
        return members, last

    async def _workflow(self, digest: str) -> Workflow | None:
        try:
            return await self.interpreter.workflow(digest)
        except KeyError:
            dep = await self.deployments.by_digest(digest)
            return None if dep is None else load_deployment(self.interpreter, dep, digest)

    async def _named(self, failure: FailedRun) -> tuple[str, str | None] | str:
        """Name and channel of the handler of a failure, or why it has none."""
        if failure.source == FAILURE_SOURCE or (failure.start_key or "").startswith(START_KEY):
            return "handler_run"
        if failure.source == BATCH_SOURCE:
            return "chunk"
        failed = await self._workflow(failure.deployment_digest)
        declared = failed.spec.get("on_failure") if failed is not None else None
        if isinstance(declared, dict):
            channel = declared.get("channel")
            return str(declared["workflow"]), str(channel) if channel else None
        if self.default is not None and failure.source != SUBFLOW_SOURCE:
            return self.default, None
        return "no_handler"

    async def _startable(self, name: str) -> Workflow | str:
        """The active deployment of the handler, or why it cannot start."""
        dep = await self.deployments.active(name)
        if dep is None or dep.get("legacy"):
            return "handler_not_active"
        digest = str(dep["deployment_digest"])
        if digest not in self.interpreter.workflows:
            load_deployment(self.interpreter, dep, digest)
        handler = self.interpreter.workflows[digest]
        triggers = handler.spec.get("triggers") or []
        if not any(t.get("type") == TRIGGER_TYPE for t in triggers):
            return "handler_no_trigger"
        if handler.spec["run_as"]["mode"] != "service":
            return "handler_mode"
        return handler

    async def _start(
        self, failure: FailedRun, name: str, channel: str | None, full: set[str], further: int = 0
    ) -> tuple[str, int | None]:
        handler = await self._startable(name)
        if isinstance(handler, str):
            return handler, None
        event = failure_event(failure, channel=channel, public_url=self.public_url, further=further)
        try:
            planned = self.interpreter.run_start(handler, event, trigger="event")
        except RunIdentityError:
            return "handler_identity", None
        start = dataclasses.replace(planned, start_key=f"{START_KEY}{failure.run_id}")
        key = start.concurrency_key
        if key is not None and key in full:
            # Refused earlier in this round; asking again would cost a
            # transaction per pending failure.
            raise ConcurrencyLimitError(key)
        try:
            run_id = await self.layer.start(start)
        except ConcurrencyLimitError:
            if key is not None:
                full.add(key)
            raise
        log.info("run %s failed: handler run %s of %s", failure.run_id, run_id, name)
        return "started", run_id
