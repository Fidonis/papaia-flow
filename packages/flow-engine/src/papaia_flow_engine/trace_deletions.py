"""Traces that are to be deleted at the collector (ADR 0243).

The database writes them down when it erases or drops a run; ``flow-control``
sends them. The tables of ``flow_exec`` stay private to this package (AR-03).
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass

import asyncpg


@dataclass(frozen=True)
class Batch:
    """Traces that are due for the same time of sending and failed equally often."""

    step: int
    tries: int
    trace_ids: tuple[str, ...]


@dataclass(frozen=True)
class Open:
    """What is not deleted for good yet: how many, the age of the oldest, and
    how many of them failed at least as often as asked."""

    count: int
    age_s: float
    stuck: int


async def due(pool: asyncpg.Pool, now: dt.datetime, size: Callable[[int], int]) -> Batch | None:
    """The next batch, those that failed least first. ``size``: how many go
    together after so many tries."""
    first = await pool.fetchrow(
        "SELECT step, tries FROM flow_exec.trace_deletions WHERE due_at <= $1"
        " ORDER BY tries, due_at LIMIT 1",
        now,
    )
    if first is None:
        return None
    rows = await pool.fetch(
        "SELECT trace_id FROM flow_exec.trace_deletions"
        " WHERE due_at <= $1 AND step = $2 AND tries = $3 ORDER BY due_at, trace_id LIMIT $4",
        now,
        first["step"],
        first["tries"],
        size(first["tries"]),
    )
    return Batch(first["step"], first["tries"], tuple(r["trace_id"] for r in rows))


async def failed(pool: asyncpg.Pool, batch: Batch, again: dt.datetime) -> None:
    """Behind the others; never forgotten."""
    await pool.execute(
        "UPDATE flow_exec.trace_deletions SET tries = tries + 1, due_at = $3"
        " WHERE trace_id = ANY($1::text[]) AND step = $2",
        list(batch.trace_ids),
        batch.step,
        again,
    )


async def taken(pool: asyncpg.Pool, batch: Batch, second: dt.datetime) -> None:
    """Deleted: due once more at ``second``, or for good after the second time.
    Then the runs forget their trace ids."""
    if batch.step == 1:
        await pool.execute(
            "UPDATE flow_exec.trace_deletions SET step = 2, tries = 0, due_at = $2"
            " WHERE trace_id = ANY($1::text[]) AND step = 1",
            list(batch.trace_ids),
            second,
        )
    else:
        for trace_id in batch.trace_ids:
            await pool.execute("SELECT flow_exec.forget_trace($1)", trace_id)


async def count_open(pool: asyncpg.Pool) -> int:
    """How many there are; all that flow-api may read of them."""
    found: int = await pool.fetchval("SELECT count FROM flow_exec.open_trace_deletions")
    return found


async def still_open(pool: asyncpg.Pool, stuck_tries: int = 1) -> Open:
    row = await pool.fetchrow(
        "SELECT count(*) AS count,"
        " coalesce(extract(epoch FROM clock_timestamp() - min(since)), 0)::float8 AS age_s,"
        " count(*) FILTER (WHERE tries >= $1) AS stuck FROM flow_exec.trace_deletions",
        stuck_tries,
    )
    return Open(**dict(row))
