"""Read-only facts of the execution layer for the installation metrics (OP-27; ADR 0081).

The tables of ``flow_exec`` stay private to this package (AR-03); the metrics
of ``flow-control`` read them only through these functions. Nothing here
returns a person, an input or an output: counts, ages, states and the run ids
that serve as a watermark.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import asyncpg

QUEUE_STATES = ("ready", "leased", "waiting", "held")
# The check folder of the smoke (FLO-20-A3; ADR 0176) as ``runs.folder``
# names it; its runs stay out of every figure here.
CHECK_FOLDER = "pruefordner"


@dataclass(frozen=True)
class RunFacts:
    queue: dict[str, int]
    oldest_ready_s: float
    states: dict[str, int]
    created_total: int
    needs_review: int
    needs_review_oldest_s: float
    retries: int


@dataclass(frozen=True)
class EndedRun:
    state: str
    seconds: float
    finished_at: dt.datetime


@dataclass(frozen=True)
class TriggerStart:
    run_id: int
    trigger_event: int
    created_at: dt.datetime


async def run_facts(con: asyncpg.Connection) -> RunFacts:
    depth = {
        r["state"]: r["n"]
        for r in await con.fetch("SELECT state, count(*) AS n FROM flow_exec.queue GROUP BY 1")
    }
    ready_age = await con.fetchval(
        "SELECT coalesce(extract(epoch FROM clock_timestamp() - min(due_at)), 0)::float8"
        " FROM flow_exec.queue WHERE state = 'ready' AND due_at <= clock_timestamp()"
    )
    states = {
        r["state"]: r["n"]
        for r in await con.fetch(
            "SELECT state, count(*) AS n FROM flow_exec.runs"
            " WHERE NOT (folder = 'pruefordner' OR folder LIKE 'pruefordner/%') GROUP BY 1"
        )
    }
    created = await con.fetchval(
        "SELECT CASE WHEN is_called THEN last_value ELSE 0 END"
        " - (SELECT created FROM flow_exec.check_runs) FROM flow_exec.run_seq"
    )
    review = await con.fetchrow(
        "SELECT count(*) AS n, coalesce(extract(epoch FROM clock_timestamp()"
        " - min(t.at)), 0)::float8 AS age FROM flow_exec.runs r"
        " LEFT JOIN LATERAL (SELECT max(j.at) AS at FROM flow_exec.journal j"
        "  WHERE j.run_id = r.run_id AND j.target = 'needs_review') t ON true"
        " WHERE r.state = 'needs_review'"
        " AND NOT (r.folder = 'pruefordner' OR r.folder LIKE 'pruefordner/%')"
    )
    retries = await con.fetchval(
        "SELECT coalesce(sum(greatest(attempts - 1, 0)), 0) FROM flow_exec.step_states"
    )
    return RunFacts(
        {s: int(depth.get(s, 0)) for s in QUEUE_STATES},
        float(ready_age),
        {str(k): int(v) for k, v in states.items()},
        int(created),
        int(review["n"]),
        float(review["age"]),
        int(retries),
    )


async def latest_finished(con: asyncpg.Connection) -> dt.datetime:
    found: dt.datetime = await con.fetchval(
        "SELECT coalesce(max(finished_at), clock_timestamp()) FROM flow_exec.runs"
    )
    return found


async def ended_since(con: asyncpg.Connection, after: dt.datetime, limit: int) -> list[EndedRun]:
    rows = await con.fetch(
        "SELECT state, extract(epoch FROM finished_at - created_at)::float8 AS d, finished_at"
        " FROM flow_exec.runs WHERE finished_at > $1"
        " AND NOT (folder = 'pruefordner' OR folder LIKE 'pruefordner/%')"
        " ORDER BY finished_at LIMIT $2",
        after,
        limit,
    )
    return [EndedRun(r["state"], max(0.0, float(r["d"])), r["finished_at"]) for r in rows]


async def latest_run(con: asyncpg.Connection) -> int:
    found: int = await con.fetchval("SELECT coalesce(max(run_id), 0) FROM flow_exec.runs")
    return found


async def trigger_starts_since(
    con: asyncpg.Connection, after_run: int, limit: int
) -> list[TriggerStart]:
    rows = await con.fetch(
        "SELECT run_id, trigger_event, created_at FROM flow_exec.runs"
        " WHERE run_id > $1 AND trigger_event IS NOT NULL"
        " AND NOT (folder = 'pruefordner' OR folder LIKE 'pruefordner/%')"
        " ORDER BY run_id LIMIT $2",
        after_run,
        limit,
    )
    return [TriggerStart(r["run_id"], r["trigger_event"], r["created_at"]) for r in rows]
