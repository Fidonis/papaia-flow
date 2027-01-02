"""Which traces are to be deleted at the collector (TEL-08, TEL-21; ADR 0243)."""

from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path

import asyncpg
import pytest
from engine_support import Env, dsn, engine, run, sqlstate  # noqa: F401 - fixture

from papaia_flow_engine import trace_deletions as stored

MIGRATIONS = Path(stored.__file__).parent / "migrations"
CALLER = "00-" + "c" * 32 + "-00f067aa0ba902b7-01"


def trace(number: int) -> str:
    return f"{number:032x}"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC) + dt.timedelta(seconds=5)


async def _run(env: Env, number: int | None, *, ended: bool = True) -> int:
    """A run with the own trace ``number``, or with that of its caller alone."""
    return int(
        await env.val(
            "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps, state,"
            " finished_at, own_trace, traceparent) VALUES ('w', 'demo',"
            " 'sha256:' || repeat('0', 64), '[]', CASE WHEN $1 THEN 'succeeded' ELSE 'running' END,"
            " CASE WHEN $1 THEN clock_timestamp() END, $2, $3) RETURNING run_id",
            ended,
            None if number is None else f"00-{trace(number)}-00f067aa0ba902b7-01",
            CALLER,
        )
    )


async def _traces(env: Env, run_id: int) -> tuple[str | None, str | None]:
    view = await env.layer.run(run_id)
    return view.own_trace, view.traceparent


def test_tel_08_an_erased_run_leaves_its_trace_to_be_deleted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id, other = await _run(env, 1), await _run(env, 2)
            assert await stored.due(env.pool, _now(), lambda _: 10) is None
            await env.layer.erase_run(run_id, actor="t", reason="t")
            first = await stored.due(env.pool, _now(), lambda _: 10)
            assert first == stored.Batch(1, 0, (trace(1),))
            # The ids stay until the second time was answered.
            second = _now() + dt.timedelta(minutes=5)
            await stored.taken(env.pool, stored.Batch(2, 0, first.trace_ids), second)
            assert (await stored.still_open(env.pool)).count == 1
            await stored.taken(env.pool, first, second)
            assert await stored.due(env.pool, _now(), lambda _: 10) is None
            assert (await _traces(env, run_id))[0] is not None
            last = await stored.due(env.pool, second, lambda _: 10)
            assert last == stored.Batch(2, 0, (trace(1),))
            # An answer that comes late to the first time changes nothing.
            await stored.taken(env.pool, first, second)
            assert (await stored.still_open(env.pool)).count == 1
            await stored.taken(env.pool, last, second)
            assert await _traces(env, run_id) == (None, None)
            assert (await stored.still_open(env.pool)).count == 0
            assert (await _traces(env, other))[0] is not None

    run(body())


def test_tel_08_a_dropped_run_is_not_forgotten(dsn: str) -> None:  # noqa: F811
    """Dropped while its deletion waits, and dropped with a trace nobody asked
    to delete, as a run erased by an earlier version."""

    async def body() -> None:
        async with engine(dsn) as env:
            first, second = await _run(env, 1), await _run(env, 2)
            for run_id in (first, second):
                await env.layer.erase_run(run_id, actor="t", reason="t")
            await env.sql("DELETE FROM flow_exec.trace_deletions WHERE trace_id = $1", trace(2))
            assert sorted(await env.layer.drop_runs(_now())) == [first, second]
            found = await stored.due(env.pool, _now(), lambda _: 10)
            assert found is not None
            assert sorted(found.trace_ids) == [trace(1), trace(2)]
            await stored.taken(env.pool, found, _now())
            again = await stored.due(env.pool, _now(), lambda _: 10)
            assert again is not None
            await stored.taken(env.pool, again, _now())
            assert (await stored.still_open(env.pool)).count == 0

    run(body())


def test_tel_08_erasure_and_deletion_are_one_transaction(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _run(env, 1)
            with pytest.raises(RuntimeError):
                async with env.pool.acquire() as con, con.transaction():
                    await con.execute("SELECT set_config('flow_exec.erase', $1, true)", str(run_id))
                    await con.execute(
                        "UPDATE flow_exec.runs SET input = NULL, output = NULL, started_by = '',"
                        " erased_at = clock_timestamp() WHERE run_id = $1",
                        run_id,
                    )
                    assert await con.fetchval("SELECT count(*) FROM flow_exec.trace_deletions") == 1
                    raise RuntimeError
            assert (await stored.still_open(env.pool)).count == 0
            assert (await env.layer.run(run_id)).erased_at is None

    run(body())


def test_without_a_trace_of_its_own_nothing_is_written(dsn: str) -> None:  # noqa: F811
    """An installation that never had a collector: the erasure is as before."""

    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _run(env, None)
            await env.layer.erase_run(run_id, actor="t", reason="t")
            assert (await stored.still_open(env.pool)).count == 0
            assert await _traces(env, run_id) == (None, CALLER)
            await env.layer.drop_runs(_now())
            assert (await stored.still_open(env.pool)).count == 0

    run(body())


def test_tel_08_runs_erased_before_the_migration(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            erased, kept = await _run(env, 1), await _run(env, 2)
            await env.layer.erase_run(erased, actor="t", reason="t")
            await env.sql(
                "DROP VIEW flow_exec.open_trace_deletions; DROP TABLE flow_exec.trace_deletions;"
                " DROP TRIGGER runs_erased_delete_trace ON flow_exec.runs;"
                " DROP TRIGGER runs_dropped_delete_trace ON flow_exec.runs;"
                " DROP FUNCTION flow_exec.delete_trace, flow_exec.forget_trace"
            )
            (migration,) = MIGRATIONS.glob("*_trace_deletions.sql")
            await env.sql(migration.read_text(encoding="utf-8"))
            found = await stored.due(env.pool, _now(), lambda _: 10)
            assert found == stored.Batch(1, 0, (trace(1),))
            assert (await _traces(env, kept))[0] is not None

    run(body())


@pytest.mark.parametrize(
    "change",
    [
        "own_trace = NULL",
        "traceparent = NULL",
        "own_trace = NULL, traceparent = NULL, state = 'failed'",
    ],
)
def test_a_finished_run_stays_as_it_is_otherwise(dsn: str, change: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _run(env, 1)
            await env.layer.erase_run(run_id, actor="t", reason="t")
            for named in ("0", str(run_id)):
                with sqlstate("FX001"):
                    async with env.pool.acquire() as con, con.transaction():
                        await con.execute(
                            "SELECT set_config('flow_exec.forget_trace', $1, true)", named
                        )
                        text = f"UPDATE flow_exec.runs SET {change} WHERE run_id = $1"  # noqa: S608
                        await con.execute(text, run_id)

    run(body())


def test_tel_08_what_fails_goes_behind_the_others(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for number in (1, 2, 3):
                run_id = await _run(env, number)
                await env.layer.erase_run(run_id, actor="t", reason="t")
            one = await stored.due(env.pool, _now(), lambda _: 1)
            assert one == stored.Batch(1, 0, (trace(1),))
            # Also once it is overdue for longer than they are.
            await stored.failed(env.pool, one, _now() - dt.timedelta(hours=1))
            others = await stored.due(env.pool, _now(), lambda _: 10)
            assert others == stored.Batch(1, 0, (trace(2), trace(3)))
            await stored.taken(env.pool, others, _now() + dt.timedelta(hours=1))
            assert await stored.due(env.pool, _now(), lambda _: 10) == stored.Batch(
                1, 1, (trace(1),)
            )
            still = await stored.still_open(env.pool, 1)
            assert (still.count, still.stuck) == (3, 1)
            assert still.age_s >= 0

    run(body())


def test_tel_08_dropping_runs_and_forgetting_traces_do_not_block_each_other(
    dsn: str,  # noqa: F811
) -> None:
    """The run is held by the one that drops it. The one that forgets its trace
    waits for it without holding the order the other needs."""

    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _run(env, 1)
            await env.layer.erase_run(run_id, actor="t", reason="t")
            batch = stored.Batch(1, 0, (trace(1),))
            await stored.taken(env.pool, batch, _now())
            async with env.pool.acquire() as con, con.transaction():
                await con.execute("SET LOCAL deadlock_timeout = '100ms'")
                await con.execute(
                    "SELECT 1 FROM flow_exec.runs WHERE run_id = $1 FOR UPDATE", run_id
                )
                last = stored.Batch(2, 0, batch.trace_ids)
                forgetting = asyncio.create_task(stored.taken(env.pool, last, _now()))
                await asyncio.sleep(0.3)
                assert not forgetting.done()
                await con.execute("DELETE FROM flow_exec.runs WHERE run_id = $1", run_id)
            await asyncio.wait_for(forgetting, 5)
            assert (await stored.still_open(env.pool)).count == 0

    run(body())


def test_tel_08_many_at_once(dsn: str) -> None:  # noqa: F811
    """The hourly clean-up beside the sender, over and over."""

    async def body() -> None:
        async with engine(dsn) as env:
            for turn in range(5):
                numbers = range(turn * 40 + 1, turn * 40 + 41)
                for number in numbers:
                    run_id = await _run(env, number)
                    await env.layer.erase_run(run_id, actor="t", reason="t")
                ids = tuple(trace(n) for n in reversed(numbers))
                await stored.taken(env.pool, stored.Batch(1, 0, ids), _now())
                await asyncio.gather(
                    stored.taken(env.pool, stored.Batch(2, 0, ids), _now()),
                    env.layer.drop_runs(_now()),
                )
                assert (await stored.still_open(env.pool)).count == 0

    run(body())


def test_only_trace_ids_are_kept(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            with pytest.raises(asyncpg.CheckViolationError):
                await env.sql(
                    "INSERT INTO flow_exec.trace_deletions (trace_id, run_id) VALUES ('ZEBRA', 1)"
                )

    run(body())
