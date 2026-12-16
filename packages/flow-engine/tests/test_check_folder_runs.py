"""Runs of the check folder stay out of the run statistics (FLO-20-A3; ADR 0176).

The smoke runs its example in the check folder ``pruefordner``. The figures
of the installation metrics (states, waiting for review, durations, created
runs) are the same before and after it.
"""

from __future__ import annotations

import datetime as dt

from engine_support import dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine import ops

LONG_AGO = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)


def test_runs_of_the_check_folder_are_left_out(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            runs = [await env.layer.enqueue(plan(folder="sales"))]
            async with env.pool.acquire() as con:
                before = await ops.run_facts(con)
            assert (before.states, before.created_total) == ({"queued": 1}, 1)
            for folder in (ops.CHECK_FOLDER, ops.CHECK_FOLDER + "/x"):
                runs.append(await env.layer.enqueue(plan(folder=folder, workflow="smoke-example")))
            # A folder that only begins with the same letters counts.
            runs.append(await env.layer.enqueue(plan(folder="pruefordner-alt")))
            async with env.pool.acquire() as con:
                after = await ops.run_facts(con)
            assert (after.states, after.created_total) == ({"queued": 2}, 2)
            for run_id in runs:
                await env.layer.cancel(run_id)
            async with env.pool.acquire() as con:
                ended = await ops.ended_since(con, LONG_AGO, 10)
                done = await ops.run_facts(con)
            assert len(ended) == 2  # noqa: PLR2004 - sales and pruefordner-alt
            assert done.states == {"cancelled": 2}
            # Deleting old runs of the check folder keeps the counter monotonic.
            await env.sql("DELETE FROM flow_exec.runs WHERE folder LIKE 'pruefordner/%'")
            async with env.pool.acquire() as con:
                assert (await ops.run_facts(con)).created_total == 2  # noqa: PLR2004

    run(body())


def test_the_figures_of_a_workflow_count_its_runs_by_state(dsn: str) -> None:  # noqa: F811
    """Insights (#63): runs by state with durations of the ended ones; other
    workflows, older runs and the check folder stay out."""

    async def body() -> None:
        async with engine(dsn) as env:
            mine = [
                await env.layer.enqueue(plan(folder="sales", workflow="leave")) for _ in range(3)
            ]
            await env.layer.enqueue(plan(folder="sales", workflow="other"))
            await env.layer.enqueue(plan(folder=ops.CHECK_FOLDER, workflow="leave"))
            await env.layer.cancel(mine[0])
            async with env.pool.acquire() as con:
                figures = await ops.workflow_figures(con, "leave", LONG_AGO)
                later = await ops.workflow_figures(
                    con, "leave", dt.datetime(2999, 1, 1, tzinfo=dt.UTC)
                )
            by_state = {f.state: f for f in figures}
            assert {s: f.runs for s, f in by_state.items()} == {"cancelled": 1, "queued": 2}
            assert by_state["cancelled"].median_s is not None
            assert by_state["queued"].median_s is None
            assert later == []

    run(body())
