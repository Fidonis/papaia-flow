"""Erasure of the payload of one run, in the engine and in the tables of
flow-control that hold run data (DS-09, DS-02; ADR 0087, ADR 0088).

The engine erases input, output, step outputs, rendered step configurations
and error details of the run through its interface. The tables of flow-api
keep these pieces of a run:

* ``batches``: the frame of the batch step (variables of the run) and the
  person who started it;
* ``batch_chunks``: the rows a chunk run had not taken yet;
* ``batch_errors``: the error detail per row (class and code stay);
* ``approval_tasks``: the rendered title and the person who started the run;
  the assignees stay, they are the deciders' record like the evidence;
* ``approval_votes``: the form a person filled in and the comment they gave
  when deciding;
* ``notifications``: subject and text of a message and the person who
  started the run; deliveries not yet sent are suppressed (ADR 0113);
* ``run_settings``: the values of settings a run was pinned to, which can
  name a person or a role (ADR 0117). The pin of a finished run is deleted;
  a run that has not ended keeps it, because its next plan decision must
  read the same values (ADR 0118).

``subflows`` holds run ids and digests only. The artifacts of the run go
with it (ADR 0097): those its trigger event, a replayed event or an event
that woke it names, unless another event still holds them, and those
uploaded for its executions; so do the envelopes of these events once no
other run of theirs keeps its payload (ADR 0106). The
artifacts and the side tables are cleared first and the engine last: the
engine's mark ``erased_at`` is what the retention purge looks at, so an
erasure cut off in between is completed by the next sweep.
"""

from __future__ import annotations

from dataclasses import dataclass

import asyncpg

from papaia_flow_contract import artifact_holds
from papaia_flow_engine.interface import ExecutionLayer, RunNotFoundError
from papaia_flow_services import notifications, run_ratings, workflow_settings

_CODE_ONLY = (
    "CASE WHEN jsonb_typeof(error) = 'object' THEN coalesce(nullif(jsonb_strip_nulls("
    "jsonb_build_object('class', error->'class', 'code', error->'code')), '{}'::jsonb),"
    " '{}'::jsonb) ELSE '{}'::jsonb END"
)


async def erase_side_tables(con: asyncpg.Connection | asyncpg.Pool, run_id: int) -> None:
    await con.execute(
        "UPDATE flow_api.batches SET frame = '{}'::jsonb, started_by = '' WHERE run_id = $1",
        run_id,
    )
    await con.execute(
        "UPDATE flow_api.batch_chunks c SET rows = NULL,"
        " state = CASE WHEN c.state = 'pending' THEN 'skipped' ELSE c.state END"
        " FROM flow_api.batches b WHERE b.id = c.batch_id AND b.run_id = $1"
        " AND c.rows IS NOT NULL",
        run_id,
    )
    await con.execute(
        f"UPDATE flow_api.batch_errors SET error = {_CODE_ONLY}"  # noqa: S608 - fixed fragment
        " WHERE (child_run = $1 OR batch_id IN"
        " (SELECT id FROM flow_api.batches WHERE run_id = $1))",
        run_id,
    )
    await con.execute(
        "UPDATE flow_api.approval_tasks SET title = NULL, started_by = '' WHERE run_id = $1",
        run_id,
    )
    await con.execute(
        "UPDATE flow_api.approval_votes v SET form = NULL, comment = NULL"
        " FROM flow_api.approval_tasks t WHERE t.id = v.task_id AND t.run_id = $1"
        " AND (v.form IS NOT NULL OR v.comment IS NOT NULL)",
        run_id,
    )
    await notifications.erase_run(con, run_id)


@dataclass(frozen=True)
class Erased:
    payload: bool  # False: the engine had erased the payload before
    artifacts: int  # artifacts deleted with the run


async def erase(
    pool: asyncpg.Pool, layer: ExecutionLayer, run_id: int, *, actor: str, reason: str
) -> Erased:
    """Erase the payload of a finished run everywhere, with its artifacts.
    The side tables and the artifacts are cleared again on every call; a run
    that has not ended is left alone (the engine refuses it)."""
    artifacts = 0
    ended = await _ended_or_gone(layer, run_id)
    if ended:
        artifacts = await artifact_holds.release_run(pool, run_id, kept_by(layer))
    async with pool.acquire() as con, con.transaction():
        await erase_side_tables(con, run_id)
        if ended:
            await workflow_settings.drop_pins(con, [run_id])
    payload = await layer.erase_run(run_id, actor=actor, reason=reason)
    await run_ratings.forget(pool, run_id)
    return Erased(payload, artifacts)


async def erase_run(
    pool: asyncpg.Pool, layer: ExecutionLayer, run_id: int, *, actor: str, reason: str
) -> bool:
    """:func:`erase`; False when the engine had erased the payload before."""
    return (await erase(pool, layer, run_id, actor=actor, reason=reason)).payload


def kept_by(layer: ExecutionLayer) -> artifact_holds.Kept:
    """Whether the engine still keeps the payload of a run."""

    async def kept(run_id: int) -> bool:
        try:
            return (await layer.run(run_id)).erased_at is None
        except RunNotFoundError:
            return False

    return kept


async def _ended_or_gone(layer: ExecutionLayer, run_id: int) -> bool:
    try:
        return (await layer.run(run_id)).finished
    except RunNotFoundError:
        return True


async def drop_side_rows(con: asyncpg.Connection | asyncpg.Pool, run_ids: list[int]) -> None:
    """Rows of runs whose metadata the engine dropped (GW-32)."""
    if not run_ids:
        return
    await con.execute("DELETE FROM flow_api.batches WHERE run_id = ANY($1::bigint[])", run_ids)
    await notifications.drop_runs(con, run_ids)
    await workflow_settings.drop_pins(con, run_ids)
    await con.execute(
        "DELETE FROM flow_api.approval_tasks WHERE run_id = ANY($1::bigint[])", run_ids
    )
    await con.execute("DELETE FROM flow_api.subflows WHERE parent_run = ANY($1::bigint[])", run_ids)
