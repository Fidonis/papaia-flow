"""Whether the people behind a run had been told of debug (TEL-16; ADR 0246)."""

from __future__ import annotations

import datetime as dt
from typing import Any

from engine_support import Env, dsn, engine, run, sqlstate  # noqa: F401 - fixture

from papaia_flow_engine.interface import NOBODY_ENTERED
from papaia_flow_engine.run_lines import lines

NOON = dt.datetime(2027, 1, 1, 12, tzinfo=dt.UTC)
LATER = NOON + dt.timedelta(hours=1)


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
        async with engine(dsn) as env:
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
        async with engine(dsn) as env:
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
        async with engine(dsn) as env:
            before = await env.bare_run("w", None)
            assert await _told(env, before) is None
            lost = await _run(env, 0, NOBODY_ENTERED)
            assert await lines(env.pool, [lost]) == {}

    run(body())


def test_tel_16_after_a_restore_no_run_is_told(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _run(env, None, NOON)
            await env.layer.hold_after_restore()
            assert await _told(env, run_id) is None

    run(body())
