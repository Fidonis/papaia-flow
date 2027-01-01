"""The runs above a run, for the modes of the traces (ADR 0240).

The tables of ``flow_exec`` stay private to this package (AR-03);
``flow-control`` learns of the line of a run only through this function:
names and times, no input and no output.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from dataclasses import dataclass

import asyncpg


@dataclass(frozen=True)
class RunOrigin:
    workflow: str
    created_at: dt.datetime


@dataclass(frozen=True)
class RunLine:
    """A run and every run above it (``runs.above_run``) up to the topmost."""

    own: RunOrigin
    above: tuple[RunOrigin, ...] = ()


async def lines(
    con: asyncpg.Pool | asyncpg.Connection, runs: Collection[int]
) -> dict[int, RunLine]:
    """The line of each of ``runs``. A run is missing when it does not exist or
    when a run above it is not known or gone."""
    rows = await con.fetch(
        "WITH RECURSIVE line AS ("
        " SELECT run_id AS asked, 0 AS level, run_id, workflow, created_at, above_run"
        " FROM flow_exec.runs WHERE run_id = ANY($1::bigint[])"
        " UNION ALL"
        " SELECT line.asked, line.level + 1, above.run_id, above.workflow, above.created_at,"
        " above.above_run"
        " FROM line LEFT JOIN flow_exec.runs above"
        # A run above is older; anything else would be a circle.
        "  ON above.run_id = line.above_run AND above.run_id < line.run_id"
        " WHERE line.above_run IS NOT NULL)"
        " SELECT asked, run_id, workflow, created_at FROM line ORDER BY asked, level",
        list(runs),
    )
    found: dict[int, list[RunOrigin]] = {}
    broken: set[int] = set()
    for row in rows:
        if row["run_id"] is None:
            broken.add(row["asked"])
        else:
            origin = RunOrigin(row["workflow"], row["created_at"])
            found.setdefault(row["asked"], []).append(origin)
    return {
        run: RunLine(line[0], tuple(line[1:])) for run, line in found.items() if run not in broken
    }
