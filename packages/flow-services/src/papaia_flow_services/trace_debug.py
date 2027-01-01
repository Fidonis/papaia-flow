"""Debug of the traces of one named workflow (ADR 0241): a release for a
limited time on top of the mode ``quality``.

The person responsible for the workflow asks with a reason, or an
administrator. An administrator or the data protection officer of the
installation releases it, by the one four-eyes setting of the platform
(:mod:`papaia_flow_services.four_eyes`): a second person while it is on, always
under ``kritis``, and while it cannot be read. While it is off one
administrator does both, and the audit flags it. What one person released
alone ends once a second one is needed.

A release ends by hand, after 7 days, when the traces of the workflow are
switched off, or with a restore of the database; its end is set once. It is for
the workflow and goes on with a new version of it. A request nobody decides on
lapses after 7 days. Why it ended is kept; the reason is forgotten 90 days after
the end. Only runs created after the release belong to it, and the runs of its
subflows do not.

**Not in use yet**: see :data:`NOTICE_SHOWN`. Spans carry the release, but no
content.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_engine.run_lines import RunOrigin
from papaia_flow_services import four_eyes, governance
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi
    from papaia_flow_services.notifications import Notifications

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

# Line breaks and tabs are allowed; other control characters are not.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

ALONE = "FLOW-TRACE-DEBUG-ALONE"
APPOINTED = "FLOW-TRACE-DEBUG-APPOINTED"
CLOSED = "FLOW-TRACE-DEBUG-CLOSED"
DESIGNATION = "FLOW-TRACE-DEBUG-DESIGNATION"
PENDING = "FLOW-TRACE-DEBUG-PENDING"
SAME_PERSON = "FLOW-TRACE-DEBUG-SAME-PERSON"
TRACES_OFF = "FLOW-TRACE-DEBUG-OFF"

# Every change of a mode, a request or a release, one at a time.
LOCK = "SELECT pg_advisory_xact_lock(hashtext('flow-trace-modes'))"


def in_use() -> bool:
    return NOTICE_SHOWN


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


async def end_open(
    con: asyncpg.Connection, why: str, workflow: str | None = None, *, alone: bool = False
) -> int:
    """End what is open for ``workflow``, or for all, in the transaction that
    gives the reason. ``alone``: only what one person released alone."""
    rows = await con.fetch(
        "UPDATE flow_api.trace_debug SET ended = $1, ended_at = clock_timestamp()"
        " WHERE ended_at IS NULL AND ($2::text IS NULL OR workflow = $2)"
        " AND (self_approved OR NOT $3) RETURNING workflow, approved_at",
        why,
        workflow,
        alone,
    )
    for row in rows:
        await _ended_by_itself(con, row["workflow"], why, released=row["approved_at"] is not None)
    return len(rows)


async def second_person_needed(con: asyncpg.Connection) -> None:
    """Four eyes were switched on, told in the transaction that records it: it
    counts also if they are off again before the next round."""
    await con.execute(LOCK)
    await end_open(con, "four_eyes", alone=True)


async def active_version(con: asyncpg.Connection | asyncpg.Pool, workflow: str) -> str | None:
    found: str | None = await con.fetchval(
        "SELECT version_major || '.' || version_minor FROM flow_api.deployments"
        " WHERE workflow = $1 AND state = 'active'",
        workflow,
    )
    return found


async def goes_on(con: asyncpg.Connection, workflow: str, version: str, actor: str) -> None:
    """A new version goes live while debug is on: the release is for the
    workflow and goes on, and the chain says so, in the same transaction."""
    row = await con.fetchrow(
        "SELECT approved_version FROM flow_api.trace_debug WHERE workflow = $1"
        " AND ended_at IS NULL AND expires_at > clock_timestamp()",
        workflow,
    )
    if row is not None:
        await governance.append(
            con,
            "trace_debug.continued",
            object_kind="workflow",
            object_id=workflow,
            actor=actor,
            detail={"version": version, "released_with": row["approved_version"] or "none"},
        )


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
    # A reason seen since the last :meth:`settle`. It counts also if it is gone
    # again before that.
    _seen: str = field(default="", init=False)
    _times: int = field(default=0, init=False)

    def _against(self) -> str:
        found = self.against_one()
        if found:
            self._seen, self._times = found, self._times + 1
        return found

    def _dealt_with(self, times: int) -> None:
        """Forget what was seen up to ``times``, not what was seen meanwhile."""
        if self._times == times:
            self._seen = ""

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
            not (self._against() or self._seen),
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
        against = self._against() or self._seen
        times = self._times
        if not await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.trace_debug WHERE ended_at IS NULL)"
        ):
            self._dealt_with(times)
            return 0
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            moved = await self._settle(con, against)
        self._dealt_with(times)
        return moved

    async def _settle(self, con: asyncpg.Connection, against: str) -> int:
        moment, moved = self.clock(), 0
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

    async def request(
        self, workflow: str, reason: str, person: str, *, deputy: bool = False
    ) -> dict[str, Any]:
        """``deputy``: ``person`` asks as deputy of the workflow only."""
        await self.settle()
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            await _need_traces(con, workflow)
            if await self._open(con, workflow) is not None:
                raise ApiError(PENDING, workflow)
            appointed_by = await appointer(con, workflow, person) if deputy else None
            if deputy and appointed_by is None:
                raise ApiError("FLOW-API-FORBIDDEN", "no deputy named by somebody else")
            number = await con.fetchval(
                "INSERT INTO flow_api.trace_debug (workflow, reason, requested_by, requested_at,"
                " appointed_by) VALUES ($1, $2, $3, $4, $5) RETURNING id",
                workflow,
                reason,
                person,
                self.clock(),
                appointed_by,
            )
        return {"id": number, "workflow": workflow}

    async def tell(self, number: int, notifications: Notifications) -> None:
        """Tell who can release the request ``number``. It stands also when nobody
        is reached: whoever opens the page of the workflow sees it."""
        try:
            async with self.pool.acquire() as con, con.transaction():
                row = await con.fetchrow("SELECT * FROM flow_api.trace_debug WHERE id = $1", number)
                folder = await con.fetchval(
                    "SELECT folder FROM flow_api.deployments WHERE workflow = $1"
                    " ORDER BY state = 'active' DESC, id DESC LIMIT 1",
                    row["workflow"],
                )
                persons = await approvers(
                    con, row, folder, notifications.environment, second=bool(self._against())
                )
                if persons:
                    await notifications.trace_debug_waits(
                        con,
                        request=number,
                        workflow=row["workflow"],
                        folder=folder,
                        persons=persons,
                    )
                else:
                    log.warning("request for debug %s: nobody to tell is known", number)
        except Exception as exc:  # noqa: BLE001 - see above
            log.warning("request for debug %s: not told (%s)", number, type(exc).__name__)

    async def approve(
        self, workflow: str, number: int, person: str, *, admin: bool
    ) -> dict[str, Any]:
        """``admin``: ``person`` decides as administrator of the folder; else as
        data protection officer."""
        await self.settle()
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(LOCK)
            await _need_traces(con, workflow)
            row = await self._open(con, workflow, number)
            # Without the person who asked nobody can tell a second one.
            if row is None or row["approved_at"] is not None or row["requested_by"] is None:
                raise ApiError(CLOSED, workflow)
            second = bool(self._against())
            rule = four_eyes.person_rule(second, earlier=[row["requested_by"]], approver=person)
            if not rule.allowed:
                raise ApiError(SAME_PERSON, "the person who asked cannot release it")
            if rule.self_approval and not admin:
                raise ApiError(ALONE, "only an administrator releases alone")
            if second and row["appointed_by"] == person:
                raise ApiError(APPOINTED, "the person who asked is the deputy you named")
            if second and not admin and not await _independent(con, row, person):
                raise ApiError(DESIGNATION, "designated by or after the request")
            await con.execute(
                "UPDATE flow_api.trace_debug SET approved_by = $2, self_approved = $3,"
                " approved_at = clock_timestamp(), expires_at = $4, approved_version = $5"
                " WHERE id = $1",
                number,
                person,
                rule.self_approval,
                self.clock() + LASTS - RESERVE,
                await active_version(con, workflow),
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


async def appointer(
    con: asyncpg.Connection | asyncpg.Pool, workflow: str, person: str
) -> str | None:
    """Who made ``person`` the deputy of ``workflow``; None when they are not, or
    when they named themselves, which makes nobody responsible."""
    found: str | None = await con.fetchval(
        "SELECT set_by FROM flow_api.workflow_deputies"
        " WHERE workflow = $1 AND deputy = $2 AND set_by <> $2",
        workflow,
        person,
    )
    return found


async def approvers(
    con: asyncpg.Connection, row: asyncpg.Record, folder: str, environment: str, *, second: bool
) -> set[str]:
    """Who can release the request ``row`` by the rules of :meth:`TraceDebug.approve`,
    as far as the directory knows: an administrator whose roles it does not record is
    missing. Never the person who asked."""
    place = "/" + folder.strip("/")
    owners = await con.fetch(
        "SELECT DISTINCT p.person_id FROM flow_directory.persons p JOIN flow_access.bindings b"
        " ON b.revoked_at IS NULL AND b.role = 'owner' AND ($1 = '' OR b.environment = $1)"
        " AND (b.folder = '/' OR b.folder = $2 OR left($2, length(b.folder) + 1) = b.folder || '/')"
        " AND (b.kind = 'person' AND b.subject = p.person_id OR b.kind = 'group' AND EXISTS ("
        "  SELECT 1 FROM flow_directory.memberships m WHERE m.person_id = p.person_id"
        "  AND m.group_name = b.subject))"
        " WHERE p.active AND coalesce(p.roles, '{}') && ARRAY['flow-admin']",
        environment,
        place,
    )
    officers = await con.fetch(
        "SELECT DISTINCT p.person_id FROM flow_directory.persons p"
        " JOIN flow_access.designations d ON d.person = p.person_id AND d.kind = 'dpo'"
        " AND d.revoked_at IS NULL WHERE p.active"
    )
    found = {r["person_id"] for r in owners}
    if not second and row["requested_by"] in found:
        return set()  # releases it alone
    for officer in (r["person_id"] for r in officers):
        if not second or await _independent(con, row, officer):
            found.add(officer)
    return found - {row["requested_by"]} - ({row["appointed_by"]} if second else set())


async def _independent(con: asyncpg.Connection, row: asyncpg.Record, person: str) -> bool:
    """Whether ``person`` was data protection officer before the request and was
    not made one by the person who asked. Else one person could name the second."""
    found: bool = await con.fetchval(
        "SELECT EXISTS (SELECT 1 FROM flow_access.designations WHERE kind = 'dpo'"
        " AND person = $1 AND revoked_at IS NULL AND created_at < $2 AND created_by <> $3)",
        person,
        row["created_at"],
        row["requested_by"],
    )
    return found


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
        " approved_at, ended_by = $1 AS ended_it, appointed_by = $1 AS named_the_deputy,"
        " ended_at, ended FROM flow_api.trace_debug"
        " WHERE $1 IN (requested_by, approved_by, ended_by, appointed_by) ORDER BY id LIMIT $2",
        person,
        limit,
    )
    return [
        {k: v.isoformat() if isinstance(v, dt.datetime) else v for k, v in dict(r).items()}
        for r in rows
    ]


async def erase_person(con: asyncpg.Connection, person: str) -> None:
    """Erasure (Art. 17) in the caller's transaction: the person and the reason
    they wrote go. A request of theirs that waits is withdrawn, which the chain
    says without naming them; a release goes on until its end."""
    await con.execute(LOCK)
    withdrawn = await con.fetch(
        "UPDATE flow_api.trace_debug SET ended = 'declined', ended_at = clock_timestamp()"
        " WHERE requested_by = $1 AND ended_at IS NULL AND approved_at IS NULL"
        " RETURNING workflow",
        person,
    )
    for row in withdrawn:
        await _ended_by_itself(con, row["workflow"], "person_erased", released=False)
    await con.execute(
        "UPDATE flow_api.trace_debug SET"
        " reason = CASE WHEN requested_by = $1 THEN NULL ELSE reason END,"
        " requested_by = nullif(requested_by, $1), approved_by = nullif(approved_by, $1),"
        " ended_by = nullif(ended_by, $1), appointed_by = nullif(appointed_by, $1)"
        " WHERE $1 IN (requested_by, approved_by, ended_by, appointed_by)",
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
    notifications: Callable[[], Notifications | None] = lambda: None,
) -> dict[str, Callable[[dict[str, Any]], Awaitable[Any]]]:
    """``refuse_stopped`` refuses while the platform or Flow is halted;
    ``settled`` waits until no answer to a sender is in use any more;
    ``notifications`` brings a request to who can release it."""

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
        deputy = args.get("deputy") is True
        made = await debug.request(
            str(args["workflow"]), str(args["reason"]), person, deputy=deputy
        )
        outbox = notifications()
        if outbox is not None:
            await debug.tell(made["id"], outbox)
        return made

    async def approve(args: dict[str, Any]) -> dict[str, Any]:
        person = person_of(args)
        await refuse_stopped()
        admin = args.get("admin") is True
        return await debug.approve(str(args["workflow"]), int(args["id"]), person, admin=admin)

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
    """What a person may do here; ``admin``: as administrator of the folder,
    ``deputy``: they ask as deputy of the workflow only."""

    request: bool
    approve: bool
    admin: bool
    deputy: bool


async def _rights(api: FlowApi, call: Call) -> Rights:
    """The person responsible for the workflow asks, an administrator as owner
    of its folder does both, the data protection officer of the installation
    releases, also without a role in the folder. Nobody else learns whether
    there is debug."""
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
    # The owner saved the first version; that is never handed to somebody else.
    owner = person == str(history[-1]["created_by"])
    deputy = await appointer(api.access.pool, name, person) is not None
    admin = call.guard.allows(Action.MANAGE_BINDINGS, target)
    # An owner or deputy without any right in the folder is neither any more.
    asks = admin or ((owner or deputy) and call.guard.allows(Action.VIEW_WORKFLOW, target))
    if call.principal.service or not person or not (asks or dpo):
        raise ApiError("FLOW-API-FORBIDDEN", "owner, deputy, administrator or data protection")
    return Rights(
        request=asks,
        approve=admin or dpo,
        admin=admin,
        deputy=deputy and not owner and not admin,
    )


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
            "approved_version": row["approved_version"],
            **{
                k: row[k].isoformat() if row[k] is not None else None
                for k in ("requested_at", "approved_at", "expires_at", "ended_at")
            },
            "ended": row["ended"],
        }
    person = call.principal.person_id
    own = row is not None and row["requested_by"] == person
    named = row is not None and row["appointed_by"] == person
    return {
        "workflow": name,
        # The traces are off: it can be neither asked for nor released.
        "available": not off,
        "four_eyes": second,
        "may_request": rights.request,
        "may_approve": rights.approve
        and not (own and (second or not rights.admin))
        and not (named and second),
        "version": await active_version(pool, name),
        "latest": latest,
    }


async def _changed(api: FlowApi, call: Call) -> dict[str, Any]:
    """The answer to a change. It is kept for a day under its idempotency key,
    so it holds neither the reason nor a person; the page reads them anew."""
    row = await api.access.pool.fetchrow(
        "SELECT id, approved_at, ended FROM flow_api.trace_debug WHERE workflow = $1"
        " ORDER BY id DESC LIMIT 1",
        call.params["name"],
    )
    return {"workflow": call.params["name"], "id": row["id"], "state": _state(row)}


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


def _plain(text: str) -> bool:
    """Text the database can keep: no control character, no half character."""
    if not 1 <= len(text) <= REASON_MAX or _CONTROL.search(text):
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


async def get_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    return 200, await _shown(api, call, await _rights(api, call))


async def request_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    rights = await _rights(api, call)
    if not rights.request:
        raise ApiError("FLOW-API-FORBIDDEN", "owner, deputy or administrator")
    reason = call.body.get("reason")
    text = reason.strip() if isinstance(reason, str) else ""
    if not _plain(text) or set(call.body) != {"reason"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", f"reason has 1 to {REASON_MAX} characters")
    await _send(api, call, "request_trace_debug", reason=text, deputy=rights.deputy)
    return 201, await _changed(api, call)


async def approve_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    rights = await _rights(api, call)
    if not rights.approve:
        raise ApiError("FLOW-API-FORBIDDEN", "administrator or data protection officer")
    await _send(api, call, "approve_trace_debug", id=_number(call), admin=rights.admin)
    return 200, await _changed(api, call)


async def end_trace_debug(api: FlowApi, call: Call) -> tuple[int, Any]:
    await _rights(api, call)
    released = call.body.get("released")
    if not isinstance(released, bool) or set(call.body) != {"released"}:
        raise ApiError("FLOW-API-INVALID-REQUEST", "released is true or false")
    await _send(api, call, "end_trace_debug", id=_number(call), released=released)
    return 200, await _changed(api, call)


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {
    "get_trace_debug": get_trace_debug,
    "request_trace_debug": request_trace_debug,
    "approve_trace_debug": approve_trace_debug,
    "end_trace_debug": end_trace_debug,
}
