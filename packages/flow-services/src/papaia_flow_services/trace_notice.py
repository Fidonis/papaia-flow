"""Who was told of debug before they entered something (ADR 0246).

While debug of a workflow is on, its spans can hold content. What a person
enters may become part of it only if the page had told them before. So every run
keeps up to which moment that is true (``runs.told_at`` of the engine):

* A start in the console names the notices that were visible, and flow-control
  compares them with the releases that stand (:meth:`Notices.told_at`).
* A later input, such as a decision of a task, is compared the same way before
  it is taken. One without the notice ends the content of the run, and of the
  runs above it, for good.
* Nobody enters anything into a run of a schedule.
* Anything else counts as not told: the API, events, mail, webhooks, chat, the
  apps of other modules. These people see no notice of Flow.

A run started again with the input of an earlier one takes over its state.
What is not known counts as not told.

This says nothing about what a workflow reads by itself, such as a mail or a
file. Who wrote that is never told; the notice says that texts can name people.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import asyncpg

from papaia_flow_access.matrix import Action
from papaia_flow_contract.tracing import DEBUG_MAX_CLASS
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.run_lines import lines
from papaia_flow_interpreter.planner import base_type
from papaia_flow_services import names, trace_debug
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.problems import ApiError

if TYPE_CHECKING:
    from papaia_flow_services.api import Call, FlowApi
    from papaia_flow_services.notifications import Notifications

log = logging.getLogger("papaia.flow.traces")

_STANDING = (
    "SELECT id, workflow, approved_at, expires_at FROM flow_api.trace_debug"
    " WHERE workflow = ANY($1::text[]) AND approved_at IS NOT NULL AND ended_at IS NULL"
)


async def told(con: asyncpg.Connection | asyncpg.Pool, runs: Collection[int]) -> frozenset[int]:
    """Those of ``runs`` whose content may be recorded now as far as the people
    are concerned: everybody who entered something into the run, or into one
    above it, had been told of the release of its workflow before. Whether the
    release holds at this moment is not checked here
    (:meth:`trace_debug.TraceDebug.standing`). Ask right before each sending:
    the answer only ever changes from yes to no. Unknown, gone or an error: no."""
    try:
        found = await lines(con, runs)
        names = sorted({line.own.workflow for line in found.values()})
        released = {r["workflow"]: r["approved_at"] for r in await con.fetch(_STANDING, names)}
    except Exception as exc:  # noqa: BLE001 - not known means no content
        log.warning("state of the notice not read: %s", type(exc).__name__)
        return frozenset()
    return frozenset(
        run
        for run, line in found.items()
        if line.told_at is not None
        and line.own.workflow in released
        and line.told_at >= released[line.own.workflow]
    )


async def reach(deployments: Deployments, digest: str) -> frozenset[str]:
    """The workflow of a deployment and every workflow it runs as a subflow, at
    any depth, by the versions it pins: an input can end up in each of them."""
    names: set[str] = set()
    seen: set[str] = set()
    todo = [digest]
    while todo:
        current = todo.pop()
        if current in seen:
            continue
        seen.add(current)
        dep = await deployments.by_digest(current)
        if dep is None:
            continue
        names.add(str(dep["workflow"]))
        pinned = (dep.get("lock") or {}).get("subflows") or {}
        for ref in iter_steps(load(dep["definition"]).data):
            if base_type(ref.type) == "subflow":
                target = ref.step.get("digest") or pinned.get(ref.pointer)
                if isinstance(target, str):
                    todo.append(target)
    return frozenset(names)


@dataclass
class Notices:
    """The notices as flow-control checks them."""

    pool: asyncpg.Pool
    deployments: Deployments

    async def told_at(self, digest: str, shown: Collection[int]) -> dt.datetime | None:
        """Up to which moment somebody knew of every release an input for
        ``digest`` can reach, if the notices ``shown`` were on their page; None:
        not told of one, or none stands."""
        if not shown or not trace_debug.in_use():
            return None
        names = sorted(await reach(self.deployments, digest))
        async with self.pool.acquire() as con, con.transaction():
            # No release is given meanwhile: a later one is after the moment.
            await con.execute(trace_debug.LOCK)
            moment: dt.datetime = await con.fetchval("SELECT clock_timestamp()")
            standing = {int(r["id"]) for r in await con.fetch(_STANDING, names)}
        return moment if standing and standing <= set(shown) else None

    async def told_for(self, run_id: int, shown: Collection[int]) -> dt.datetime | None:
        """The same for an input into a run: it can reach every workflow of the
        topmost run."""
        line = (await lines(self.pool, [run_id])).get(run_id)
        return None if line is None else await self.told_at(line.top.digest, shown)


# -- the second person ---------------------------------------------------------------------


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
        if not second or await trace_debug.independent(con, row, officer):
            found.add(officer)
    return found - {row["requested_by"]} - ({row["appointed_by"]} if second else set())


async def tell(debug: trace_debug.TraceDebug, notifications: Notifications, number: int) -> None:
    """Tell who can release the request ``number``. It stands also when nobody
    is reached: whoever opens the page of the workflow sees it."""
    try:
        async with debug.pool.acquire() as con, con.transaction():
            row = await con.fetchrow("SELECT * FROM flow_api.trace_debug WHERE id = $1", number)
            folder = await con.fetchval(
                "SELECT folder FROM flow_api.deployments WHERE workflow = $1"
                " ORDER BY state = 'active' DESC, id DESC LIMIT 1",
                row["workflow"],
            )
            persons = await approvers(
                con, row, folder, notifications.environment, second=bool(debug.against())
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



# -- the page -----------------------------------------------------------------------------

# The console names here the notices that were visible when a person sent an
# input: the ids of the releases, separated by commas.
HEADER = "x-flow-debug-notice"
_IDS = re.compile(r"[0-9]{1,18}(?:,[0-9]{1,18}){0,99}")
# What the console may record says what a page has to ask for again: an end by
# hand shows there after this time at the latest.
ASK_AGAIN_S = 30


def shown(call: Call) -> list[int]:
    """The notices of the request; only from the console of Flow, which shows
    them. Anybody else has no page with a notice, whatever they send."""
    text = call.headers.get(HEADER, "")
    if call.principal.azp != names.CONSOLE or not _IDS.fullmatch(text):
        return []
    return [int(number) for number in text.split(",")]


OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/debug-notice",
        "name": "get_debug_notice",
        "resource": "workflows",
        # A workflow the caller sees, a run they see or a task assigned to them;
        # checked by the handler.
        "summary": "Whether debug can record what is entered into a workflow, a run or a task,"
        " until when, and whether a run leaves content (ADR 0246)",
        "query": ("workflow", "run", "task"),
    },
)


async def _digest(api: FlowApi, call: Call) -> tuple[str, int | None]:
    """The deployment an input of the caller goes to, and the run it is for."""
    asked = {k: call.query[k] for k in ("workflow", "run", "task") if call.query.get(k)}
    if len(asked) != 1:
        raise ApiError("FLOW-API-INVALID-REQUEST", "one of workflow, run and task")
    if "workflow" in asked:
        dep = await api.deployments.active(asked["workflow"])
        if dep is None:
            raise ApiError("FLOW-API-NOT-FOUND")
        call.guard.visible(Action.VIEW_WORKFLOW, api._wf(dep["folder"], dep["workflow"]))
        return str(dep["deployment_digest"]), None
    if "task" in asked:
        call.params["task"] = asked["task"]
        run_id = int((await api._task_for(call))["run_id"])
    else:
        call.params["run_id"] = asked["run"]
        run_id = int((await api._visible_run(call)).run_id)
    line = (await lines(api.access.pool, [run_id])).get(run_id)
    return (line.top.digest if line is not None else ""), run_id


async def get_debug_notice(api: FlowApi, call: Call) -> tuple[int, Any]:
    digest, run_id = await _digest(api, call)
    none = {"notice": None, "content": None, "again_s": None}
    if not api.collector or not trace_debug.in_use():
        return 200, none
    pool = api.access.pool
    names_ = sorted(await reach(api.deployments, digest))
    rows = await pool.fetch(_STANDING + " AND expires_at > clock_timestamp() ORDER BY id", names_)
    out: dict[str, Any] = {**none, "again_s": ASK_AGAIN_S}
    if rows:
        until: dt.datetime = max(r["expires_at"] for r in rows)
        left = until - await pool.fetchval("SELECT clock_timestamp()")
        out["notice"] = {
            "ids": [int(r["id"]) for r in rows],
            "until": until.isoformat(),
            # The clock of the browser may be wrong.
            "seconds_left": max(0, int(left.total_seconds())),
            "max_class": DEBUG_MAX_CLASS,
        }
    if run_id is not None:
        out["content"] = await _leaves_content(pool, run_id)
    return 200, out


async def _leaves_content(pool: asyncpg.Pool, run_id: int) -> bool | None:
    """Whether the run is recorded with content; None: no release is for it."""
    line = (await lines(pool, [run_id])).get(run_id)
    if line is None:
        return None
    for row in await pool.fetch(_STANDING, [line.own.workflow]):
        if row["approved_at"] <= line.own.created_at:
            return run_id in await told(pool, [run_id])
    return None


Handler = Callable[["FlowApi", "Call"], Awaitable[tuple[int, Any]]]
HANDLERS: dict[str, Handler] = {"get_debug_notice": get_debug_notice}
