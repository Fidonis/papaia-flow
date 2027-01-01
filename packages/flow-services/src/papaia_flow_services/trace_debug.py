"""Debug of the traces of one named workflow (ADR 0241): a release for a
limited time on top of the mode ``quality``.

The person responsible for the workflow asks with a reason, or an
administrator. An administrator or the data protection officer of the folder
releases it, by the one four-eyes setting of the platform
(:mod:`papaia_flow_services.four_eyes`): a second person while it is on, always
under ``kritis``, and while it cannot be read. While it is off one
administrator does both, and the audit flags it. What one person released
alone ends once a second one is needed.

A release ends by hand, after 7 days, or when the traces of the workflow are
switched off; its end is set once. A request nobody decides on lapses after 7
days. Why it ended is kept; the reason is forgotten 90 days after the end.
Only runs created after the release belong to it, and the runs of its subflows
do not.

**Not in use yet**: see :data:`NOTICE_SHOWN`. Spans carry the release, but no
content.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_engine.run_lines import RunOrigin
from papaia_flow_services import four_eyes, governance
from papaia_flow_services.problems import ApiError
from papaia_flow_services.responsibility import Deputies

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi

log = logging.getLogger("papaia.flow.traces")

# Flow does not yet tell the people who use a workflow that debug is on, and
# without that it must not run: no operation, no page and no effect, also where
# the database holds a release. Not a setting, so that no installation switches
# it on by itself; the change that adds the notice sets it to True.
NOTICE_SHOWN: Final[bool] = False

LASTS = dt.timedelta(days=7)
# Room for a collector whose clock is behind: it takes no end beyond 7 days.
RESERVE = dt.timedelta(seconds=60)
OPEN = dt.timedelta(days=7)
REASON_KEPT = dt.timedelta(days=90)
REASON_MAX = 500

CLOSED = "FLOW-TRACE-DEBUG-CLOSED"
PENDING = "FLOW-TRACE-DEBUG-PENDING"
SAME_PERSON = "FLOW-TRACE-DEBUG-SAME-PERSON"
TRACES_OFF = "FLOW-TRACE-DEBUG-OFF"

# Every change of a mode, a request or a release, one at a time.
LOCK = "SELECT pg_advisory_xact_lock(hashtext('flow-trace-modes'))"


def in_use() -> bool:
    return NOTICE_SHOWN


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def end_for_off(con: asyncpg.Connection, workflow: str | None) -> None:
    """``off`` goes first: ends what is open for ``workflow``, or for all. In the
    transaction that changes the mode."""
    rows = await con.fetch(
        "UPDATE flow_api.trace_debug SET ended = 'off', ended_at = clock_timestamp()"
        " WHERE ended_at IS NULL AND ($1::text IS NULL OR workflow = $1)"
        " RETURNING workflow, approved_at",
        workflow,
    )
    for row in rows:
        await _ended_by_itself(con, row["workflow"], "off", released=row["approved_at"] is not None)


async def _ended_by_itself(
    con: asyncpg.Connection, workflow: str, why: str, *, released: bool
) -> None:
    await governance.append(
        con,
        "trace_debug.ended" if released else "trace_debug.lapsed",
        object_kind="workflow",
        object_id=workflow,
        actor="flow-control",
        detail={"why": why},
    )


@dataclass
class TraceDebug:
    """Requests and releases as flow-control decides about them."""

    pool: asyncpg.Pool
    # Why one person is not enough; empty while it is (``Setting.against_one``).
    against_one: Callable[[], str]
    clock: Callable[[], dt.datetime] = now

    async def standing(self, runs: Mapping[int, RunOrigin]) -> dict[int, int]:
        """The end, in Unix seconds, of the release each of ``runs`` belongs to.
        Right at the moment: it does not wait for :meth:`settle`."""
        if not in_use() or not runs:
            return {}
        rows = await self.pool.fetch(
            "SELECT workflow, approved_at, expires_at FROM flow_api.trace_debug"
            " WHERE workflow = ANY($1::text[]) AND ended_at IS NULL AND expires_at > $2"
            " AND (NOT self_approved OR $3)",
            sorted({run.workflow for run in runs.values()}),
            self.clock(),
            not self.against_one(),
        )
        releases = {r["workflow"]: r for r in rows}
        out = {}
        for number, run in runs.items():
            release = releases.get(run.workflow)
            if release is not None and run.created_at >= release["approved_at"]:
                out[number] = int(release["expires_at"].timestamp())
        return out

    async def settle(self) -> int:
        """Write down what has ended by itself, so that it stays ended whatever
        the clock or the setting says later."""
        if not await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.trace_debug WHERE ended_at IS NULL)"
        ):
            return 0
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            return await self._settle(con)

    async def _settle(self, con: asyncpg.Connection) -> int:
        against, moment, moved = self.against_one(), self.clock(), 0
        for row in await con.fetch("SELECT * FROM flow_api.trace_debug WHERE ended_at IS NULL"):
            released = row["approved_at"] is not None
            why = ""
            if not released:
                why = "lapsed" if row["requested_at"] + OPEN <= moment else ""
            elif row["expires_at"] <= moment:
                why = "expired"
            elif row["self_approved"]:
                why = against
            if why:
                await self._end(con, row["id"], why)
                await _ended_by_itself(con, row["workflow"], why, released=released)
                moved += 1
        return moved

    async def _end(self, con: asyncpg.Connection, number: int, why: str, by: str = "") -> None:
        await con.execute(
            "UPDATE flow_api.trace_debug SET ended = $2, ended_at = $3, ended_by = $4"
            " WHERE id = $1",
            number,
            why,
            self.clock(),
            by or None,
        )

    async def forget(self) -> int:
        """The reasons of what ended long ago. The row stays: who released it."""
        gone: int = await self.pool.fetchval(
            "WITH f AS (UPDATE flow_api.trace_debug SET reason = NULL"
            " WHERE reason IS NOT NULL AND ended_at <= $1 RETURNING 1) SELECT count(*) FROM f",
            self.clock() - REASON_KEPT,
        )
        return gone

    async def _open(
        self, con: asyncpg.Connection, workflow: str, number: int | None = None
    ) -> asyncpg.Record | None:
        return await con.fetchrow(
            "SELECT * FROM flow_api.trace_debug WHERE workflow = $1 AND ended_at IS NULL"
            " AND ($2::bigint IS NULL OR id = $2)",
            workflow,
            number,
        )

    async def request(self, workflow: str, reason: str, person: str) -> dict[str, Any]:
        await self.settle()
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            await _need_traces(con, workflow)
            if await self._open(con, workflow) is not None:
                raise ApiError(PENDING, workflow)
            number = await con.fetchval(
                "INSERT INTO flow_api.trace_debug (workflow, reason, requested_by, requested_at)"
                " VALUES ($1, $2, $3, $4) RETURNING id",
                workflow,
                reason,
                person,
                self.clock(),
            )
        return {"id": number, "workflow": workflow}

    async def approve(self, workflow: str, number: int, person: str) -> dict[str, Any]:
        await self.settle()
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            await _need_traces(con, workflow)
            row = await self._open(con, workflow, number)
            # Without the person who asked nobody can tell a second one.
            if row is None or row["approved_at"] is not None or row["requested_by"] is None:
                raise ApiError(CLOSED, workflow)
            rule = four_eyes.person_rule(
                bool(self.against_one()), earlier=[row["requested_by"]], approver=person
            )
            if not rule.allowed:
                raise ApiError(SAME_PERSON, "the person who asked cannot release it")
            await con.execute(
                "UPDATE flow_api.trace_debug SET approved_by = $2, self_approved = $3,"
                " approved_at = clock_timestamp(), expires_at = $4 WHERE id = $1",
                number,
                person,
                rule.self_approval,
                self.clock() + LASTS - RESERVE,
            )
        return {"id": number, "workflow": workflow, **rule.detail()}

    async def end(self, workflow: str, number: int, person: str, *, released: bool) -> None:
        """End a release, or turn down a request. ``released``: which of the
        two the person saw, so nobody ends what was decided meanwhile."""
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            row = await self._open(con, workflow, number)
            if row is None or (row["approved_at"] is not None) != released:
                raise ApiError(CLOSED, workflow)
            await self._end(con, number, "hand" if released else "declined", person)


async def _need_traces(con: asyncpg.Connection, workflow: str) -> None:
    off = await con.fetchval(
        "SELECT EXISTS (SELECT 1 FROM flow_api.trace_modes"
        " WHERE mode = 'off' AND scope IN ('installation', 'workflow:' || $1))",
        workflow,
    )
    if off:
        raise ApiError(TRACES_OFF, workflow)


# -- data of a person ----------------------------------------------------------------------


async def of_person(pool: asyncpg.Pool, person: str, limit: int) -> list[dict[str, Any]]:
    """The part ``trace_debug`` of the person's export (Art. 15)."""
    rows = await pool.fetch(
        "SELECT id, workflow, CASE WHEN requested_by = $1 THEN reason END AS reason,"
        " requested_by = $1 AS requested, requested_at, approved_by = $1 AS approved,"
        " approved_at, ended_by = $1 AS ended_it, ended_at, ended FROM flow_api.trace_debug"
        " WHERE $1 IN (requested_by, approved_by, ended_by) ORDER BY id LIMIT $2",
        person,
        limit,
    )
    return [
        {k: v.isoformat() if isinstance(v, dt.datetime) else v for k, v in dict(r).items()}
        for r in rows
    ]


async def erase_person(con: asyncpg.Pool | asyncpg.Connection, person: str) -> None:
    """Erasure (Art. 17): the person and the reason they wrote go. A request of
    theirs that waits is withdrawn; a release goes on until its end."""
    await con.execute(
        "UPDATE flow_api.trace_debug SET"
        " ended = CASE WHEN ended IS NULL AND approved_at IS NULL AND requested_by = $1"
        "  THEN 'declined' ELSE ended END,"
        " ended_at = CASE WHEN ended IS NULL AND approved_at IS NULL AND requested_by = $1"
        "  THEN clock_timestamp() ELSE ended_at END,"
        " reason = CASE WHEN requested_by = $1 THEN NULL ELSE reason END,"
        " requested_by = nullif(requested_by, $1), approved_by = nullif(approved_by, $1),"
        " ended_by = nullif(ended_by, $1)"
        " WHERE $1 IN (requested_by, approved_by, ended_by)",
        person,
    )


# -- commands of flow-control --------------------------------------------------------------

# Entries of the governance chain (action, object kind, object); the reason is
# free text and stays out of it.
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {
    "request_trace_debug": ("trace_debug.requested", "workflow", lambda a: a["workflow"]),
    "approve_trace_debug": ("trace_debug.approved", "workflow", lambda a: a["workflow"]),
    "end_trace_debug": ("trace_debug.ended", "workflow", lambda a: a["workflow"]),
}


def commands(
    debug: TraceDebug,
    refuse_stopped: Callable[[], Awaitable[None]],
    settled: Callable[[], Awaitable[None]],
) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    """``refuse_stopped`` refuses while the platform or Flow is halted;
    ``settled`` waits until no answer to a sender is in use any more."""

    def person_of(args: dict[str, Any]) -> str:
        if not in_use():
            raise ApiError("FLOW-API-NOT-FOUND", "no debug of traces")
        person = str(args.get("person") or "")
        if not person:
            raise ApiError("FLOW-RELEASE-PERSON-REQUIRED", "a decision needs a person")
        return person

    async def request(args: dict[str, Any]) -> dict[str, Any]:
        person = person_of(args)
        await refuse_stopped()
        return await debug.request(str(args["workflow"]), str(args["reason"]), person)

    async def approve(args: dict[str, Any]) -> dict[str, Any]:
        person = person_of(args)
        await refuse_stopped()
        return await debug.approve(str(args["workflow"]), int(args["id"]), person)

    async def end(args: dict[str, Any]) -> dict[str, Any]:
        # Also while everything is halted: ending is always possible.
        person, workflow, released = person_of(args), str(args["workflow"]), args["released"]
        await debug.end(workflow, int(args["id"]), person, released=released is True)
        await settled()
        return {"workflow": workflow}

    return {
        "request_trace_debug": request,
        "approve_trace_debug": approve,
        "end_trace_debug": end,
    }


# -- operations of the API ----------------------------------------------------------------

_PATH = "/workflows/{name}/trace-debug"
_WITHOUT = "; 404 while the installation cannot have it (ADR 0241)"

# Keyword arguments of the operations (``papaia_flow_services.api.Op``).
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": _PATH,
        "name": "get_trace_debug",
        "resource": "workflows",
        # The persons of `_rights`; checked by the handlers.
        "summary": "Debug of the traces of a workflow: the newest request and what the caller"
        " may do" + _WITHOUT,
    },
    {
        "method": "POST",
        "path": _PATH,
        "name": "request_trace_debug",
        "resource": "workflows",
        "summary": "Ask for debug of the traces of a workflow with a reason (owner, deputy or"
        " administrator)" + _WITHOUT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["reason"],
            "additionalProperties": False,
            "properties": {"reason": {"type": "string", "minLength": 1, "maxLength": REASON_MAX}},
        },
        "status": 201,
    },
    {
        "method": "POST",
        "path": _PATH + "/{id}/approval",
        "name": "approve_trace_debug",
        "resource": "workflows",
        "summary": "Release debug for 7 days (administrator or data protection officer; a second"
        " person by the four-eyes setting)" + _WITHOUT,
        "writes": True,
        "body": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "method": "POST",
        "path": _PATH + "/{id}/end",
        "name": "end_trace_debug",
        "resource": "workflows",
        "summary": "End a release, or turn down or withdraw a request; also while the platform"
        " is halted" + _WITHOUT,
        "writes": True,
        "body": {
            "type": "object",
            "required": ["released"],
            "additionalProperties": False,
            "properties": {
                "released": {"type": "boolean", "description": "a release, not a request"}
            },
        },
    },
)


@dataclass(frozen=True)
class Rights:
    """What a person may do here."""

    request: bool
    approve: bool


async def _rights(api: FlowApi, call: Call) -> Rights:
    """The person responsible for the workflow asks, an administrator as owner
    of its folder does both, the data protection officer of the folder
    releases. Nobody else learns whether there is debug."""
    name, person = call.params["name"], call.principal.person_id
    history = await api.deployments.history(name)
    if not history:
        raise ApiError("FLOW-API-NOT-FOUND")
    folder = str(history[0]["folder"])
    target = api._wf(folder)
    dpo = await api.access.designated("dpo", person, "/" + folder.strip("/"))
    if not dpo:
        call.guard.visible(Action.VIEW_WORKFLOW, target)
    if not api.collector or not in_use():
        raise ApiError("FLOW-API-NOT-FOUND", "no debug of traces")
    responsible = {str(history[-1]["created_by"]), await Deputies(api.access.pool).of(name)}
    admin = call.guard.allows(Action.MANAGE_BINDINGS, target)
    # An owner or deputy without any right in the folder is neither any more.
    asks = admin or (person in responsible and call.guard.allows(Action.VIEW_WORKFLOW, target))
    if call.principal.service or not person or not (asks or dpo):
        raise ApiError("FLOW-API-FORBIDDEN", "owner, deputy, administrator or data protection")
    return Rights(request=asks, approve=admin or dpo)


def _state(row: asyncpg.Record) -> str:
    if row["ended"] is not None:
        return "declined" if row["ended"] == "declined" else "ended"
    return "active" if row["approved_at"] is not None else "open"


async def _shown(api: FlowApi, call: Call, rights: Rights) -> dict[str, Any]:
    pool, name = api.access.pool, call.params["name"]
    row = await pool.fetchrow(
        "SELECT * FROM flow_api.trace_debug WHERE workflow = $1 ORDER BY id DESC LIMIT 1", name
    )
    off = await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM flow_api.trace_modes"
        " WHERE mode = 'off' AND scope IN ('installation', 'workflow:' || $1))",
        name,
    )
    second = await four_eyes.in_force(pool)
    latest = None
    if row is not None:
        people = {k: str(row[k] or "") for k in ("requested_by", "approved_by")}
        names = await api._display_names(set(people.values()) - {""})
        latest = {
            "id": row["id"],
            "state": _state(row),
            "reason": row["reason"],
            **{k: names.get(v, v) or None for k, v in people.items()},
            "self_approved": row["self_approved"],
            **{
                k: row[k].isoformat() if row[k] is not None else None
                for k in ("requested_at", "approved_at", "expires_at", "ended_at")
            },
            "ended": row["ended"],
        }
    own = row is not None and row["requested_by"] == call.principal.person_id
    return {
        "workflow": name,
        # The traces are off: it can be neither asked for nor released.
        "available": not off,
        "four_eyes": second,
        "may_request": rights.request,
        "may_approve": rights.approve and not (own and second),
        "latest": latest,
    }


async def _send(api: FlowApi, call: Call, command: str, **args: Any) -> None:
    base = {
        "workflow": call.params["name"],
        "person": call.principal.person_id,
        "actor": api._actor(call),
    }
    await api.control.send(command, {**base, **args}, call.command)


def _number(call: Call) -> int:
    text = str(call.params["id"])
    if not text.isdecimal() or len(text) > 18:  # noqa: PLR2004 - a bigint
        raise ApiError("FLOW-API-NOT-FOUND")
    return int(text)


async def get_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    return 200, await _shown(api, call, await _rights(api, call))


async def request_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    rights = await _rights(api, call)
    if not rights.request:
        raise ApiError("FLOW-API-FORBIDDEN", "owner, deputy or administrator")
    reason = call.body.get("reason")
    text = reason.strip() if isinstance(reason, str) else ""
    if not text or len(text) > REASON_MAX or set(call.body) != {"reason"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"reason has 1 to {REASON_MAX} characters")
    await _send(api, call, "request_trace_debug", reason=text)
    return 201, await _shown(api, call, rights)


async def approve_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    rights = await _rights(api, call)
    if not rights.approve:
        raise ApiError("FLOW-API-FORBIDDEN", "administrator or data protection officer")
    await _send(api, call, "approve_trace_debug", id=_number(call))
    return 200, await _shown(api, call, rights)


async def end_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    rights = await _rights(api, call)
    released = call.body.get("released")
    if not isinstance(released, bool) or set(call.body) != {"released"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "released is true or false")
    await _send(api, call, "end_trace_debug", id=_number(call), released=released)
    return 200, await _shown(api, call, rights)


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {
    "get_trace_debug": get_trace_debug,
    "request_trace_debug": request_trace_debug,
    "approve_trace_debug": approve_trace_debug,
    "end_trace_debug": end_trace_debug,
}
