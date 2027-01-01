"""Whether the people behind a run had been told of debug (TEL-16; ADR 0246)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from engine_support import (  # noqa: F401 - fixture
    DIGEST,
    TEST_ACCOUNT,
    Env,
    EveryTrace,
    dsn,
    engine,
    run,
    sqlstate,
)
from test_planning import Scripted

from papaia_flow_engine.interface import (
    NOBODY_ENTERED,
    Extend,
    PlanContext,
    RunStart,
    StepPlan,
)
from papaia_flow_engine.run_identity import for_run
from papaia_flow_engine.run_lines import lines

NOON = dt.datetime(2027, 1, 1, 12, tzinfo=dt.UTC)
LATER = NOON + dt.timedelta(hours=1)


def _waits(_context: PlanContext) -> Extend:
    return Extend((StepPlan("a"),))


async def _run(env: Env, above: int | None, told_at: dt.datetime | None) -> int:
    run_id = await env.bare_run("w", above)
    # The trigger lets a row only lose the state, so it is written with the row.
    return int(
        await env.val(
            "WITH gone AS (DELETE FROM flow_exec.runs WHERE run_id = $1)"
            " INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps, above_run,"
            " told_at) VALUES ('w', 'demo', 'sha256:' || repeat('0', 64), '[]', $2, $3)"
            " RETURNING run_id",
            run_id,
            above,
            told_at,
        )
    )


async def _told(env: Env, run_id: int) -> Any:
    return (await lines(env.pool, [run_id]))[run_id].told_at


def test_tel_16_an_input_only_ever_takes_the_state_away(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            run_id = await _run(env, None, NOBODY_ENTERED)
            await env.layer.entered(run_id, NOBODY_ENTERED)
            assert await _told(env, run_id) == NOBODY_ENTERED
            await env.layer.entered(run_id, NOON)
            await env.layer.entered(run_id, LATER)
            assert await _told(env, run_id) == NOON
            await env.layer.entered(run_id, None)
            await env.layer.entered(run_id, LATER)
            assert await _told(env, run_id) is None
            with sqlstate("FX003"):
                await env.sql("UPDATE flow_exec.runs SET told_at = now() WHERE run_id = $1", run_id)

    run(body())


def test_tel_16_an_input_counts_for_the_runs_above_and_so_for_their_others(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            top = await _run(env, None, NOON)
            middle = await _run(env, top, NOBODY_ENTERED)
            below, beside = (
                await _run(env, middle, NOBODY_ENTERED),
                await _run(env, top, NOBODY_ENTERED),
            )
            assert await _told(env, below) == NOON
            await env.layer.entered(below, None)
            for run_id in (top, middle, below, beside):
                assert await _told(env, run_id) is None

    run(body())


def test_tel_16_a_run_from_before_and_one_whose_above_is_unknown_count_as_not_told(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            before = await env.bare_run("w", None)
            assert await _told(env, before) is None
            lost = await _run(env, 0, NOBODY_ENTERED)
            assert await lines(env.pool, [lost]) == {}

    run(body())


async def _end(env: Env, run_id: int) -> None:
    async with env.pool.acquire() as con, con.transaction():
        await con.execute("SELECT set_config('flow_exec.cause', 'test', true)")
        await con.execute(
            "UPDATE flow_exec.runs SET state = 'cancelled', finished_at = clock_timestamp()"
            " WHERE run_id = $1",
            run_id,
        )


async def _again(env: Env, run_id: int) -> Any:
    """The state of a run started by hand with the input of ``run_id``."""
    env.layer.own_traces = EveryTrace()
    new = await env.layer.start(
        RunStart(
            workflow="w",
            folder="demo",
            deployment_digest=DIGEST,
            identity=for_run("event", "service", service_account=TEST_ACCOUNT),
            told_at=LATER,
            data_of=run_id,
        )
    )
    return new, await _told(env, new)


@pytest.mark.parametrize("ended", [True, False])
def test_tel_16_after_a_restore_no_run_from_before_is_told(
    dsn: str,  # noqa: F811
    ended: bool,
) -> None:
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            nothing = "SELECT count(*) FROM flow_exec.told_restores"
            before = await _run(env, None, None)
            await env.layer.forget_told()
            assert await env.val(nothing) == 0  # where no run has a state
            told = await _run(env, None, NOBODY_ENTERED)
            if ended:
                await _end(env, told)
            await env.layer.forget_told()
            await env.layer.hold_after_restore()
            for run_id in (before, told):
                assert await _told(env, run_id) is None
            assert (await _again(env, told))[1] is None
            assert await _told(env, await _run(env, None, NOON)) == NOON

    run(body())


@pytest.mark.parametrize("top", [NOBODY_ENTERED, NOON, None])
@pytest.mark.parametrize("levels", [1, 2])
def test_tel_16_a_part_started_again_has_the_least_state_of_its_line(
    dsn: str,  # noqa: F811
    top: dt.datetime | None,
    levels: int,
) -> None:
    """``top``: a schedule, a page with the notice, or mail, the API and a task
    without the notice."""

    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            at = await _run(env, None, top)
            for _ in range(levels):
                at = await _run(env, at, NOBODY_ENTERED)
            new, state = await _again(env, at)
            assert state == top
            assert await env.above_run(new) is None
            # And again, from the one that was started again.
            assert (await _again(env, new))[1] == top

    run(body())


def test_tel_16_a_part_whose_line_is_gone_or_unknown_is_not_told_again(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            top = await _run(env, None, NOON)
            below = await _run(env, top, NOBODY_ENTERED)
            await env.sql("DELETE FROM flow_exec.runs WHERE run_id = $1", top)
            assert (await _again(env, below))[1] is None
            assert (await _again(env, await _run(env, 0, NOBODY_ENTERED)))[1] is None
            assert (await _again(env, 4711))[1] is None

    run(body())


def test_tel_16_an_input_below_a_run_that_has_ended_is_taken(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            top = await _run(env, None, NOBODY_ENTERED)
            below = await _run(env, top, NOBODY_ENTERED)
            await _end(env, top)
            await env.layer.entered(below, None)
            assert await _told(env, below) is None
            # What was entered later is not in the input of the one that ended.
            assert await _told(env, top) == NOBODY_ENTERED

    run(body())


def test_tel_16_without_an_endpoint_no_state_is_kept(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(_waits)) as env:
            assert env.layer.own_traces is None
            ended = await _run(env, None, None)
            await _end(env, ended)
            start = RunStart(
                workflow="w",
                folder="demo",
                deployment_digest=DIGEST,
                identity=for_run("event", "service", service_account=TEST_ACCOUNT),
                told_at=NOBODY_ENTERED,
            )
            first = await env.layer.start(start)
            await env.layer.entered(first, None)
            await env.layer.entered(ended, None)
            await env.layer.forget_told()
            assert await env.layer.hold_after_restore() == {}
            assert await env.val("SELECT count(told_at) FROM flow_exec.runs") == 0
            assert await env.val("SELECT count(*) FROM flow_exec.told_restores") == 0

    run(body())
