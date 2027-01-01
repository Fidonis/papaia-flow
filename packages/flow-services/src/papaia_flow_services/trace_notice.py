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
from collections.abc import Collection
from dataclasses import dataclass

import asyncpg

from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.walk import iter_steps
from papaia_flow_engine.run_lines import lines
from papaia_flow_interpreter.planner import base_type
from papaia_flow_services import trace_debug
from papaia_flow_services.api_store import Deployments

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
