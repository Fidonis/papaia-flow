"""Leadership, wake-up and database hygiene (OP-09, OP-10, OP-92, OP-116, GW-44)."""

from __future__ import annotations

import asyncio
import time

import asyncpg
import pytest
from engine_support import dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine import pool
from papaia_flow_engine.freeze import GapDetector
from papaia_flow_engine.interface import NotLeaderError
from papaia_flow_engine.leadership import Leadership
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.wakeup import Waker


def test_only_one_leader_and_the_old_epoch_can_no_longer_write(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, holder="a") as env:
            other = Leadership(dsn, "b")
            assert await other.try_acquire() is None
            run_id = await env.layer.enqueue(plan())
            old_epoch = env.layer.epoch
            # The leader's connection is cut (network, freeze): the lock is gone.
            con = env.leader._con  # noqa: SLF001 - simulate the outage
            assert con is not None
            killer = await pool.connect(dsn)
            await killer.execute("SELECT pg_terminate_backend($1)", con.get_server_pid())
            await killer.close()
            new_epoch = None
            for _ in range(50):
                new_epoch = await other.try_acquire()
                if new_epoch is not None:
                    break
                await asyncio.sleep(0.05)
            assert new_epoch == old_epoch + 1
            assert not await env.leader.holds()
            with pytest.raises(NotLeaderError):
                await env.layer.cancel(run_id)
            new = PgExecutionLayer(env.pool, new_epoch)
            await new.cancel(run_id)
            assert [j.epoch for j in await new.journal(run_id)][-1] == new_epoch
            assert await other.try_acquire() == new_epoch  # re-entrant while held
            await other.release()

    run(body())


def test_notify_wakes_the_loop_and_polling_covers_a_lost_listener(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waker = Waker(dsn, poll_interval=1.0)
            await waker.start()
            try:
                assert waker.listening
                started = time.monotonic()
                task = asyncio.create_task(waker.wait())
                await asyncio.sleep(0.05)
                await env.layer.enqueue(plan())
                assert await task
                woke_after = time.monotonic() - started - 0.05
                print(f"notify wake-up {woke_after * 1000:.1f} ms")  # noqa: T201
                assert woke_after < 0.5  # noqa: PLR2004 - GW-24 asks for <= 5 s
                # The listener connection dies: the loop still wakes by polling.
                con = waker._con  # noqa: SLF001
                assert con is not None
                con.terminate()
                started = time.monotonic()
                assert not await waker.wait()
                assert time.monotonic() - started <= 1.1  # noqa: PLR2004 - GW-44
                assert waker.listening  # reconnected
            finally:
                await waker.close()
        with pytest.raises(ValueError):
            Waker(dsn, poll_interval=2.0)

    run(body())


def test_idle_transaction_is_ended_by_the_server(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        con = await pool.connect(dsn, idle_in_transaction_timeout_s=0.3)
        try:
            setting = await con.fetchval("SHOW idle_in_transaction_session_timeout")
            assert setting == "300ms"
            await con.execute("BEGIN")
            await con.fetchval("SELECT txid_current()")
            await asyncio.sleep(0.8)
            with pytest.raises((asyncpg.PostgresError, asyncpg.InterfaceError, ConnectionError)):
                await con.fetchval("SELECT 1")
        finally:
            con.terminate()
        with pytest.raises(ValueError):
            pool.session_settings(idle_in_transaction_timeout_s=0)

    run(body())


def test_metrics_expose_the_oldest_snapshot(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, xmin_age_alert=5, transaction_age_alert_s=0.1) as env:
            await env.layer.enqueue(plan())
            calm = await env.layer.metrics()
            assert calm.queue["ready"] == 1
            holder = await pool.connect(dsn)
            try:
                tx = holder.transaction(isolation="repeatable_read")
                await tx.start()
                await holder.fetchval("SELECT count(*) FROM flow_exec.runs")
                for _ in range(10):
                    await env.layer.enqueue(plan())
                await asyncio.sleep(0.2)
                m = await env.layer.metrics()
                await tx.rollback()
            finally:
                await holder.close()
            assert m.oldest_xmin_age >= 10  # noqa: PLR2004
            assert m.oldest_transaction_s >= 0.2  # noqa: PLR2004
            assert set(m.alerts) == {"oldest_xmin_age", "oldest_transaction"}
            assert m.oldest_ready_age_s >= 0

    run(body())


def test_gap_detector() -> None:
    now = [0.0]
    gaps = GapDetector(1.0, clock=lambda: now[0])
    assert gaps.tick() == 0.0
    now[0] = 1.5
    assert gaps.tick() == 0.0  # jitter
    now[0] = 62.5
    assert gaps.tick() == pytest.approx(60.0)
    with pytest.raises(ValueError):
        GapDetector(0)
