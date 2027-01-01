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

The workflow of an error path and one started by an event of a run (``emit``)
stand for themselves and have a mode of their own.

Any doubt means that nothing is sent. What may be sent can belong to a release of
debug (:mod:`papaia_flow_services.trace_debug`), which the same answer names.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_contract.trace_content import EXCLUDED, HALTED, NO_RELEASE
from papaia_flow_contract.tracing import MODES, OFF, QUALITY, SEND_S, Mode
from papaia_flow_engine.interface import RunStart
from papaia_flow_engine.run_lines import RunLine, RunOrigin, lines
from papaia_flow_services import governance, trace_debug, trace_deletions, trace_notice
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

log = logging.getLogger("papaia.flow.traces")

INSTALLATION = "installation"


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
            await trace_debug.end_open(con, "off", workflow)
    return True


@dataclass(frozen=True)
class Restored:
    """What a restore did to the traces: whether it switched them off, and how
    many requests and releases of debug it ended."""

    switched_off: bool = False
    debug_ended: int = 0


async def after_restore(pool: asyncpg.Pool, actor: str, *, collector: bool) -> Restored:
    """A restored database does not know what was switched off or ended since the
    backup. So everything is off until an administrator sets the installation
    to ``quality`` again, and what was open of debug ends. Only where traces can
    leave (``collector``) or somebody set a mode or used debug before the
    backup; anywhere else nothing changes."""
    async with pool.acquire() as con, con.transaction():
        await con.execute(trace_debug.LOCK)
        if not collector and not await con.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.trace_modes)"
            " OR EXISTS (SELECT 1 FROM flow_api.trace_debug)"
        ):
            return Restored()
        ended = await trace_debug.end_open(con, "restore")
        await con.execute(
            "INSERT INTO flow_api.trace_modes (scope, mode) VALUES ($1, $2)"
            " ON CONFLICT (scope) DO UPDATE SET mode = EXCLUDED.mode,"
            " changed_at = clock_timestamp()",
            INSTALLATION,
            OFF,
        )
        await governance.append(
            con,
            "trace_mode.set",
            object_kind="scope",
            object_id=f"{INSTALLATION}={OFF}",
            actor=actor,
            detail={"why": "restore"},
        )
    return Restored(switched_off=True, debug_ended=ended)


async def traced(
    con: asyncpg.Connection | asyncpg.Pool, runs: Collection[int]
) -> dict[int, RunLine]:
    """Those of ``runs`` that may leave something, with their lines: no mode of
    the installation or of a workflow in the line stands against it."""
    found = await lines(con, runs)
    names = {origin.workflow for line in found.values() for origin in (line.own, *line.above)}
    # Read after the lines: a change made meanwhile counts.
    rows = await con.fetch(
        "SELECT scope, mode, changed_at FROM flow_api.trace_modes WHERE scope = ANY($1::text[])",
        [INSTALLATION, *(scope_of(name) for name in names)],
    )
    modes = {r["scope"]: r for r in rows}

    def stands(origin: RunOrigin) -> bool:
        against = (modes.get(INSTALLATION), modes.get(scope_of(origin.workflow)))
        return not any(
            m is not None and (m["mode"] != QUALITY or m["changed_at"] > origin.created_at)
            for m in against
        )

    return {run: line for run, line in found.items() if all(map(stands, (line.own, *line.above)))}


def _withheld(line: RunLine, *, halted: bool, told: bool) -> str:
    """Why no content of a run may leave although debug goes on."""
    if any(origin.erased or origin.restricted for origin in (line.own, *line.above)):
        return EXCLUDED
    if halted:
        return HALTED
    return "" if told else NO_RELEASE


@dataclass
class TraceModes:
    """The modes as flow-control follows them; only with an OTLP endpoint."""

    pool: asyncpg.Pool
    # Releases on top of ``quality`` (ADR 0241).
    debug: trace_debug.TraceDebug
    # Whether the platform is halted, read at the moment.
    halted: Callable[[], bool] = lambda: False

    async def of(self, runs: Collection[int]) -> dict[int, Mode]:
        """The mode of each run that may leave something; the others are missing,
        also one that was erased: its trace is being deleted (ADR 0243)."""
        try:
            lines_of = await traced(self.pool, runs)
            found = {run: line for run, line in lines_of.items() if not line.own.erased}
            until = await self.debug.standing({run: line.own for run, line in found.items()})
            # Content also needs that everybody was told (ADR 0242).
            told = await trace_notice.told(self.pool, list(until)) if until else frozenset()
            # Read last: a halt of this moment counts.
            halted = bool(until) and self.halted()
        except Exception as exc:  # noqa: BLE001 - unknown means nothing is sent
            log.warning("trace modes not read: %s", type(exc).__name__)
            return {}
        return {
            run: Mode(until.get(run), _withheld(line, halted=halted, told=run in told))
            if run in until
            else Mode()
            for run, line in found.items()
        }

    @staticmethod
    async def settled() -> None:
        """Wait until no answer given before a change can be used any more, also
        one of another flow-control that led until just now."""
        await asyncio.sleep(SEND_S)

    async def starts(self, con: asyncpg.Connection, start: RunStart) -> bool:
        """Whether a run created now gets a trace of its own."""

        async def ask() -> bool:
            if OFF in (await stored(con, start.workflow)).values():
                return False
            above = start.above_run
            return above is None or bool(await traced(con, [above]))

        return await self._asking(con, ask)

    async def goes_on(self, con: asyncpg.Connection, run_id: int) -> bool:
        """Whether a run without a trace gets one with its next step."""

        async def ask() -> bool:
            return bool(await traced(con, [run_id]))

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
    waiting = await trace_deletions.waiting(api.access.pool)
    return {
        "mode": (await stored(api.access.pool))[INSTALLATION],
        # Traces of erased runs the collector still has (ADR 0243).
        **({"open_deletions": waiting} if waiting else {}),
    }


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
