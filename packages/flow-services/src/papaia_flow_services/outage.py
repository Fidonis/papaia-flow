"""Host command for an IdP outage (SE-27, ADR 0065).

When the IdP is down, nobody signs in and break-glass cannot be activated.
``flow-outage`` runs on the host with the database connection of
flow-control and can do two things, nothing else:

* ``pause``: the global kill switch (every run pauses, no new step starts);
* ``lock <person_id>``: the person is refused on the next request; the lock
  effects of ADR 0061 follow (tokens in custody dropped, delegations to the
  person and break-glass ended, hand-over and rotation tasks).

It cannot resume, unlock, read or export anything. The global switch is
released with break-glass over the API (ADR 0060), a lock by flow-admin over
the API once the IdP is back. Every action is an entry of the governance
chain with the host actor.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

import asyncpg

from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_services import governance, secret_files
from papaia_flow_services.directory import _lock_effects

KINDS = ("pause", "lock")


async def request(
    pool: asyncpg.Pool, kind: str, *, actor: str, reason: str, person: str | None = None
) -> int:
    if kind not in KINDS:
        raise ValueError("pause or lock only")
    if not actor.strip() or not reason.strip():
        raise ValueError("an actor and a reason are required")
    action: int = await pool.fetchval(
        "INSERT INTO flow_directory.host_actions (kind, person_id, actor, reason)"
        " VALUES ($1, $2, $3, $4) RETURNING id",
        kind,
        person if kind == "lock" else None,
        actor.strip(),
        reason.strip(),
    )
    return action


async def host_locked(con: asyncpg.Connection | asyncpg.Pool, person: str) -> bool:
    return bool(
        await con.fetchval(
            "SELECT 1 FROM flow_directory.host_actions"
            " WHERE kind = 'lock' AND person_id = $1 AND lifted_at IS NULL",
            person,
        )
    )


async def apply_pending(pool: asyncpg.Pool, layer: ExecutionLayer) -> int:
    """flow-control: apply every requested action once."""
    if not await pool.fetchval("SELECT to_regclass('flow_directory.host_actions') IS NOT NULL"):
        return 0
    rows = await pool.fetch(
        "SELECT id, kind, person_id, actor, reason FROM flow_directory.host_actions"
        " WHERE applied_at IS NULL ORDER BY id"
    )
    for row in rows:
        actor = "host:" + row["actor"]
        if row["kind"] == "pause":
            await layer.set_kill_switch(
                "global", True, reason="IdP outage: " + row["reason"], actor=actor
            )
        async with pool.acquire() as con, con.transaction():
            detail: dict[str, Any] = {"action": row["id"]}
            if row["kind"] == "lock":
                detail |= await _lock_effects(con, row["person_id"], actor)
            await con.execute(
                "UPDATE flow_directory.host_actions SET applied_at = clock_timestamp()"
                " WHERE id = $1",
                row["id"],
            )
            await governance.append(
                con,
                "outage." + ("paused" if row["kind"] == "pause" else "locked"),
                object_kind="installation" if row["kind"] == "pause" else "person",
                object_id="/" if row["kind"] == "pause" else row["person_id"],
                actor=actor,
                detail=detail,
            )
    return len(rows)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin entry point
    parser = argparse.ArgumentParser(prog="flow-outage", description=__doc__)
    parser.add_argument("--actor", required=True, help="name of the person at the host")
    parser.add_argument("--reason", required=True)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pause", help="global kill switch: pause every run")
    lock = sub.add_parser("lock", help="refuse a person at once")
    lock.add_argument("person_id")
    ns = parser.parse_args(argv)
    secret_files.start("flow-outage")

    async def go() -> int:
        pool = await engine_pool.create_pool(os.environ["FLOW_DSN"], min_size=1, max_size=1)
        try:
            action = await request(
                pool,
                ns.cmd,
                actor=ns.actor,
                reason=ns.reason,
                person=getattr(ns, "person_id", None),
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        finally:
            await pool.close()
        print(json.dumps({"action": action, "kind": ns.cmd, "applied": "next control round"}))
        return 0

    return asyncio.run(go())
