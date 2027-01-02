"""The runs above a run, for the modes of the traces (ADR 0240).

The tables of ``flow_exec`` stay private to this package (AR-03);
``flow-control`` learns of the line of a run only through this function:
names and times, no input and no output.

:func:`used` says what a run took data from, for the class of the content of its
spans (ADR 0242): types, connections and times, again no input and no output.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import asyncpg


@dataclass(frozen=True)
class RunOrigin:
    workflow: str
    created_at: dt.datetime
    digest: str = ""
    # Up to when who entered something knew of debug (ADR 0246); None: not.
    told_at: dt.datetime | None = None
    # Its payload was erased; its processing is restricted.
    erased: bool = False
    restricted: bool = False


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
        " deployment_digest, flow_exec.told(runs) AS told_at,"
        " erased_at IS NOT NULL AS erased, restricted"
        " FROM flow_exec.runs WHERE run_id = ANY($1::bigint[])"
        " UNION ALL"
        " SELECT line.asked, line.level + 1, above.run_id, above.workflow, above.created_at,"
        " above.above_run, above.deployment_digest, flow_exec.told(above),"
        " above.erased_at IS NOT NULL, above.restricted"
        " FROM line LEFT JOIN flow_exec.runs above"
        # A run above is older; anything else would be a circle.
        "  ON above.run_id = line.above_run AND above.run_id < line.run_id"
        " WHERE line.above_run IS NOT NULL)"
        " SELECT asked, run_id, workflow, created_at, deployment_digest, told_at, erased,"
        " restricted"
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
                row["workflow"],
                row["created_at"],
                row["deployment_digest"],
                row["told_at"],
                row["erased"],
                row["restricted"],
            )
            found.setdefault(row["asked"], []).append(origin)
    return {
        run: RunLine(line[0], tuple(line[1:])) for run, line in found.items() if run not in broken
    }


@dataclass(frozen=True)
class StepFailure:
    """Why a step failed, in the words that should be codes, and whether its
    error says anything else, such as a message of the target."""

    named: tuple[str, ...]
    more: bool


@dataclass(frozen=True)
class StepUse:
    """A step of a run that gave something back: an output or an error."""

    path: str
    type: str
    provider: str | None
    capability: str | None
    connection: str | None
    # The run a subflow step started.
    child: int | None
    # Of a step that failed and that later steps followed, so that they could
    # read why; else None.
    failure: StepFailure | None = None


@dataclass(frozen=True)
class RunUse:
    run_id: int
    deployment_digest: str
    created_at: dt.datetime
    # When the first attempt of the chain of a continued run was created; None
    # if that one is gone.
    first_at: dt.datetime | None
    # The run this one continues (ADR 0116).
    retry_of: int | None
    # ``source`` and ``time`` of what started the run, if they are texts, and
    # whether it was an event this run got itself.
    source: str | None
    time: str | None
    by_event: bool
    # ``runs.above_run``: None for a run that stands for itself, 0 for not known.
    above_run: int | None
    steps: tuple[StepUse, ...]


# Everything in an error but codes and numbers counts as ``more``.
_FAILURE = (
    "CASE WHEN jsonb_typeof(s.error) = 'object' THEN jsonb_build_object("
    "'named', jsonb_build_array(s.error -> 'class', s.error -> 'code',"
    " s.error #> '{detail,class}', s.error #> '{detail,code}'),"
    " 'more', jsonb_strip_nulls(s.error) - ARRAY['class', 'code', 'detail'] <> '{}'"
    "  OR CASE coalesce(jsonb_typeof(s.error -> 'detail'), 'null')"
    "   WHEN 'null' THEN false"
    "   WHEN 'object' THEN jsonb_strip_nulls(s.error -> 'detail')"
    "    - ARRAY['class', 'code', 'http'] <> '{}'"
    "   ELSE true END)"
    " ELSE jsonb_build_object('named', '[]'::jsonb, 'more', true) END"
)


def _step(found: dict[str, Any]) -> StepUse:
    why = found["failure"]
    failure = None
    if why is not None:
        named = tuple(str(word) for word in why["named"] if word is not None)
        failure = StepFailure(named, bool(why["more"]))
    return StepUse(**{**found, "type": str(found["type"] or ""), "failure": failure})


async def used(con: asyncpg.Pool | asyncpg.Connection, run_id: int) -> RunUse | None:
    """What run ``run_id`` has taken data from so far; None if it is gone."""
    row = await con.fetchrow(
        "SELECT r.deployment_digest, r.created_at, r.above_run, r.retry_of,"  # noqa: S608 - fixed
        " CASE WHEN r.origin_run IS NULL THEN r.created_at ELSE o.created_at END AS first_at,"
        " CASE WHEN jsonb_typeof(r.input -> 'source') = 'string' THEN r.input ->> 'source' END"
        "  AS source,"
        " CASE WHEN jsonb_typeof(r.input -> 'time') = 'string' THEN r.input ->> 'time' END AS time,"
        " r.trigger_event IS NOT NULL AS by_event,"
        " ARRAY(SELECT jsonb_build_object('path', p.plan ->> 'id', 'type', p.plan ->> 'type',"
        "   'provider', p.plan ->> 'provider', 'capability', p.plan ->> 'capability',"
        "   'connection', p.plan ->> 'connection',"
        "   'child', CASE WHEN p.plan ->> 'type' LIKE 'subflow@%'"
        "    THEN s.output -> 'run_id' END,"
        "   'failure', CASE WHEN s.status = 'failed' AND EXISTS (SELECT 1"
        "     FROM flow_exec.step_states n WHERE n.run_id = s.run_id AND n.idx > s.idx)"
        "    THEN " + _FAILURE + " END)"
        "  FROM flow_exec.step_states s, LATERAL (SELECT r.steps -> s.idx AS plan) p"
        "  WHERE s.run_id = r.run_id AND (s.output IS NOT NULL OR s.error IS NOT NULL)"
        "  ORDER BY s.idx) AS steps"
        " FROM flow_exec.runs r LEFT JOIN flow_exec.runs o ON o.run_id = r.origin_run"
        " WHERE r.run_id = $1",
        run_id,
    )
    if row is None:
        return None
    steps = tuple(_step(s) for s in row["steps"])
    return RunUse(run_id, **{**dict(row), "steps": steps})


async def brought(
    con: asyncpg.Pool | asyncpg.Connection, run_id: int, known: Collection[int]
) -> dict[int, str] | None:
    """What run ``run_id`` has taken in, as JSON: what started it under -1, and under its
    place the output of each step. Without those in ``known``; None if the run or its data
    is gone."""
    rows = await con.fetch(
        "SELECT -1 AS idx, CASE WHEN -1 = ANY($2::int[]) THEN '' ELSE r.input::text END AS given"
        " FROM flow_exec.runs r"
        " WHERE r.run_id = $1 UNION ALL"
        " SELECT s.idx, s.output::text FROM flow_exec.step_states s"
        " WHERE s.run_id = $1 AND s.output IS NOT NULL AND s.idx <> ALL($2::int[])",
        run_id,
        list(known),
    )
    found = {row["idx"]: row["given"] for row in rows}
    if found.get(-1) is None:
        return None
    return {idx: given for idx, given in found.items() if idx not in known}
