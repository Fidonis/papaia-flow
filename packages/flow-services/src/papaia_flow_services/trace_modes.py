"""What runs may leave at the collector of traces (ADR 0240).

An administrator sets a mode for the installation and for single workflows:
``quality`` (the default) sends measurements, ``off`` sends nothing. ``off``
wins, whichever of the two says it. Without an OTLP endpoint there is nothing
to set: the operations answer 404 and the console shows nothing.

A run leaves something only if neither its own workflow nor that of a run above
it (the parent of a subflow, the run of a batch) is off now or was changed since
the run was created. So ``off`` also counts for runs that are going on or wait,
and switching back counts for new runs only.

:class:`TraceModes` answers for flow-control: when a run is created, when a
step is handed out, and right before spans are sent, by flow-control itself or
by a worker that asks. Spans that wait anywhere are dropped then. The answer
to a worker is good for ``tracing.SEND_S``; :meth:`TraceModes.settled` waits
that long, so once ``off`` is answered nothing leaves any more.

Any doubt means that nothing is sent. What may be sent can belong to a release of
debug (:mod:`papaia_flow_services.trace_debug`), which the same answer names.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_contract.tracing import MODES, OFF, QUALITY, SEND_S, Mode
from papaia_flow_engine.interface import RunStart
from papaia_flow_services import trace_debug
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

log = logging.getLogger("papaia.flow.traces")

INSTALLATION = "installation"
# Events by which Flow itself starts the runs below another one.
_BELOW = frozenset({"subflow", "batch"})

# The runs of $1 that may leave something: no mode of the installation or of a
# workflow in the line up to the topmost run stands against it.
_TRACED = """
WITH RECURSIVE line AS (
    SELECT run_id AS asked, run_id, workflow, created_at
    FROM flow_exec.runs WHERE run_id = ANY($1::bigint[])
  UNION
    SELECT line.asked, above.run_id, above.workflow, above.created_at
    FROM line
    JOIN LATERAL (
        SELECT s.parent_run FROM flow_api.subflows s WHERE s.child_run = line.run_id
        UNION ALL
        SELECT b.run_id FROM flow_api.batch_chunks c
        JOIN flow_api.batches b ON b.id = c.batch_id WHERE c.child_run = line.run_id
    ) up ON true
    JOIN flow_exec.runs above ON above.run_id = up.parent_run
)
SELECT line.asked FROM line
LEFT JOIN flow_api.trace_modes m
    ON m.scope IN ('installation', 'workflow:' || line.workflow)
    AND (m.mode <> 'quality' OR m.changed_at > line.created_at)
GROUP BY line.asked HAVING count(m.scope) = 0
"""


def scope_of(workflow: str) -> str:
    return f"workflow:{workflow}"


async def stored(
    con: asyncpg.Connection | asyncpg.Pool, workflow: str | None = None
) -> dict[str, str]:
    """The modes by scope, of the installation and of ``workflow``."""
    scopes = [INSTALLATION] + ([scope_of(workflow)] if workflow is not None else [])
    rows = await con.fetch(
        "SELECT scope, mode FROM flow_api.trace_modes WHERE scope = ANY($1::text[])", scopes
    )
    return {**dict.fromkeys(scopes, QUALITY), **{r["scope"]: r["mode"] for r in rows}}


async def store(pool: asyncpg.Pool, scope: str, mode: str) -> bool:
    """Put ``mode`` in force; False when it is in force already, so that
    saving once more ends no trace."""
    async with pool.acquire() as con, con.transaction():
        await con.execute(trace_debug.LOCK)
        before = await con.fetchval("SELECT mode FROM flow_api.trace_modes WHERE scope = $1", scope)
        if (before or QUALITY) == mode:
            return False
        await con.execute(
            "INSERT INTO flow_api.trace_modes (scope, mode) VALUES ($1, $2)"
            " ON CONFLICT (scope) DO UPDATE SET mode = EXCLUDED.mode,"
            " changed_at = clock_timestamp()",
            scope,
            mode,
        )
        if mode == OFF:
            workflow = None if scope == INSTALLATION else scope.partition(":")[2]
            await trace_debug.end_for_off(con, workflow)
    return True


@dataclass
class TraceModes:
    """The modes as flow-control follows them; only with an OTLP endpoint."""

    pool: asyncpg.Pool
    # Releases on top of ``quality`` (ADR 0241).
    debug: trace_debug.TraceDebug
    clock: Callable[[], float] = time.monotonic
    # When a sender last asked. A process before this one may have answered.
    _asked: float = field(init=False)

    def __post_init__(self) -> None:
        self._asked = self.clock()

    async def of(self, runs: Collection[int]) -> dict[int, Mode]:
        """The mode of each run that may leave something; the others are missing."""
        try:
            rows = await self.pool.fetch(_TRACED, list(runs))
            until = await self.debug.standing([r["asked"] for r in rows])
        except Exception as exc:  # noqa: BLE001 - unknown means nothing is sent
            log.warning("trace modes not read: %s", type(exc).__name__)
            return {}
        return {int(r["asked"]): Mode(until.get(r["asked"])) for r in rows}

    async def now(self, runs: Collection[int]) -> dict[int, Mode]:
        """:meth:`of` for somebody who sends right after."""
        # Before reading: a change that commits meanwhile sees the question.
        self._asked = self.clock()
        return await self.of(runs)

    async def settled(self) -> None:
        """Wait until no answer given before a change can be used any more."""
        await asyncio.sleep(max(0.0, self._asked + SEND_S - self.clock()))

    async def starts(self, con: asyncpg.Connection, start: RunStart) -> bool:
        """Whether a run created now gets a trace of its own."""

        async def ask() -> bool:
            if OFF in (await stored(con, start.workflow)).values():
                return False
            event = start.input if isinstance(start.input, Mapping) else {}
            above = event.get("parent") if event.get("type") in _BELOW else None
            run = above.get("run_id") if isinstance(above, Mapping) else None
            return not isinstance(run, int) or bool(await con.fetch(_TRACED, [run]))

        return await self._asking(con, ask)

    async def goes_on(self, con: asyncpg.Connection, run_id: int) -> bool:
        """Whether a run without a trace gets one with its next step."""

        async def ask() -> bool:
            return bool(await con.fetch(_TRACED, [run_id]))

        return await self._asking(con, ask)

    @staticmethod
    async def _asking(con: asyncpg.Connection, ask: Callable[[], Awaitable[bool]]) -> bool:
        """In a savepoint: an error costs the trace, never the run."""
        try:
            async with con.transaction():
                return await ask()
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("trace modes not read: %s", type(exc).__name__)
            return False


# -- command of flow-control --------------------------------------------------------------

# Entry of the governance chain (action, object kind, object).
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {
    "set_trace_mode": ("trace_mode.set", "scope", lambda a: f"{a['scope']}={a['mode']}"),
}


def commands(
    pool: asyncpg.Pool, modes: Callable[[], TraceModes | None]
) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    """``modes``: those this process follows; None while it sends nothing."""

    async def set_trace_mode(args: dict[str, Any]) -> dict[str, Any]:
        scope, mode = str(args["scope"]), str(args["mode"])
        if mode not in MODES:
            raise ApiError("FLOW-API-INVALID-REQUEST", "mode is off or quality")
        changed = await store(pool, scope, mode)
        followed = modes()
        if followed is not None and mode == OFF:
            await followed.settled()
        return {"scope": scope, "mode": mode, "changed": changed}

    return {"set_trace_mode": set_trace_mode}


# -- operations of the API ----------------------------------------------------------------

_BODY = {
    "type": "object",
    "required": ["mode"],
    "additionalProperties": False,
    "properties": {"mode": {"enum": sorted(MODES)}},
}
_WITHOUT = "; 404 without an OTLP endpoint (ADR 0240)"

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/trace-mode",
        "name": "get_trace_mode",
        "resource": "workflows",
        # flow-admin or an auditor; checked by the handler.
        "summary": "What the runs of this installation send to the collector of traces" + _WITHOUT,
    },
    {
        "method": "POST",
        "path": "/trace-mode",
        "name": "set_trace_mode",
        "resource": "workflows",
        # flow-admin; checked by the handler.
        "summary": "Switch the traces of the installation off or to measurements" + _WITHOUT,
        "writes": True,
        "body": _BODY,
    },
    {
        "method": "GET",
        "path": "/workflows/{name}/trace-mode",
        "name": "get_workflow_trace_mode",
        "resource": "workflows",
        "summary": "What the runs of a workflow send to the collector of traces" + _WITHOUT,
        "action": Action.VIEW_WORKFLOW,
    },
    {
        "method": "POST",
        "path": "/workflows/{name}/trace-mode",
        "name": "set_workflow_trace_mode",
        "resource": "workflows",
        "summary": "Switch the traces of a workflow off or to measurements (flow-admin as owner"
        " of its folder)" + _WITHOUT,
        "action": Action.MANAGE_BINDINGS,
        "writes": True,
        "body": _BODY,
    },
)


def _with_collector(api: FlowApi) -> None:
    if not api.collector:
        raise ApiError("FLOW-API-NOT-FOUND", "no collector of traces")


def _mode(call: Call) -> str:
    mode = call.body.get("mode")
    if not isinstance(mode, str) or mode not in MODES or set(call.body) != {"mode"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "mode is off or quality")
    return mode


async def _shown(api: FlowApi) -> dict[str, Any]:
    return {"mode": (await stored(api.access.pool))[INSTALLATION]}


async def get_trace_mode(api: FlowApi, call: Call) -> tuple[int, Any]:
    if not api._admin(call):
        call.guard.capable(Action.VIEW_APPROVAL_EVIDENCE)  # an auditor
    _with_collector(api)
    return 200, await _shown(api)


async def set_trace_mode(api: FlowApi, call: Call) -> tuple[int, Any]:
    if not api._admin(call):
        raise ApiError("FLOW-API-FORBIDDEN", "flow-admin")
    _with_collector(api)
    await _send(api, call, INSTALLATION)
    return 200, await _shown(api)


async def _send(api: FlowApi, call: Call, scope: str) -> None:
    args = {"scope": scope, "mode": _mode(call), "actor": api._actor(call)}
    await api.control.send("set_trace_mode", args, call.command)


async def _workflow(api: FlowApi, call: Call, *, change: bool) -> tuple[str, bool]:
    """The workflow of the path and whether the caller may change its mode."""
    name = call.params["name"]
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    target = api._wf(history[0]["folder"])
    call.guard.visible(Action.VIEW_WORKFLOW, target)
    if change:
        call.guard.require(Action.MANAGE_BINDINGS, target)
    _with_collector(api)
    return name, call.guard.allows(Action.MANAGE_BINDINGS, target)


async def _workflow_shown(api: FlowApi, name: str, *, may_change: bool) -> dict[str, Any]:
    modes = await stored(api.access.pool, name)
    return {
        "workflow": name,
        "mode": modes[scope_of(name)],
        "installation": modes[INSTALLATION],
        "may_change": may_change,
    }


async def get_workflow_trace_mode(api: FlowApi, call: Call) -> tuple[int, Any]:
    name, may = await _workflow(api, call, change=False)
    return 200, await _workflow_shown(api, name, may_change=may)


async def set_workflow_trace_mode(api: FlowApi, call: Call) -> tuple[int, Any]:
    name, may = await _workflow(api, call, change=True)
    await _send(api, call, scope_of(name))
    return 200, await _workflow_shown(api, name, may_change=may)


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {
    "get_trace_mode": get_trace_mode,
    "set_trace_mode": set_trace_mode,
    "get_workflow_trace_mode": get_workflow_trace_mode,
    "set_workflow_trace_mode": set_workflow_trace_mode,
}
