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
    digest: str = ""
    # Up to when who entered something knew of debug (ADR 0246); None: not.
    told_at: dt.datetime | None = None


@dataclass(frozen=True)
class RunLine:
    """A run and every run above it (``runs.above_run``) up to the topmost."""

    own: RunOrigin
    above: tuple[RunOrigin, ...] = ()

    @property
    def top(self) -> RunOrigin:
        return self.above[-1] if self.above else self.own

    @property
    def told_at(self) -> dt.datetime | None:
        """The state of the run with every run above it: the least counts."""
        known = [origin.told_at for origin in (self.own, *self.above)]
        return None if None in known else min(at for at in known if at is not None)


async def lines(
    con: asyncpg.Pool | asyncpg.Connection, runs: Collection[int]
) -> dict[int, RunLine]:
    """The line of each of ``runs``. A run is missing when it does not exist or
    when a run above it is not known or gone."""
    rows = await con.fetch(
        "WITH RECURSIVE line AS ("
        " SELECT run_id AS asked, 0 AS level, run_id, workflow, created_at, above_run,"
        " deployment_digest, flow_exec.told(runs) AS told_at"
        " FROM flow_exec.runs WHERE run_id = ANY($1::bigint[])"
        " UNION ALL"
        " SELECT line.asked, line.level + 1, above.run_id, above.workflow, above.created_at,"
        " above.above_run, above.deployment_digest, flow_exec.told(above)"
        " FROM line LEFT JOIN flow_exec.runs above"
        # A run above is older; anything else would be a circle.
        "  ON above.run_id = line.above_run AND above.run_id < line.run_id"
        " WHERE line.above_run IS NOT NULL)"
        " SELECT asked, run_id, workflow, created_at, deployment_digest, told_at"
        " FROM line ORDER BY asked, level",
        list(runs),
    )
    found: dict[int, list[RunOrigin]] = {}
    broken: set[int] = set()
    for row in rows:
        if row["run_id"] is None:
            broken.add(row["asked"])
        else:
            origin = RunOrigin(
                row["workflow"], row["created_at"], row["deployment_digest"], row["told_at"]
            )
            found.setdefault(row["asked"], []).append(origin)
    return {
        run: RunLine(line[0], tuple(line[1:])) for run, line in found.items() if run not in broken
    }
