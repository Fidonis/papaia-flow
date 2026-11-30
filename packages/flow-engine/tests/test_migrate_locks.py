"""Lock waits of migrations (ADR 0110).

Each migration sets its own short ``lock_timeout``: a migration that cannot
get its lock gives up quickly instead of queueing every later statement of
the application behind it, and is retried a bounded number of times with
jittered backoff.
"""

from __future__ import annotations

import asyncio
import random
from pathlib import Path

import pytest
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_engine import pool
from papaia_flow_engine.migrate import LockRetry, MigrationError, migrate

TABLE = "migtest_migrations"


def test_delays_grow_are_jittered_and_bounded() -> None:
    retry = LockRetry(lock_timeout_s=1.0, attempts=6, base_s=0.5, cap_s=4.0)
    delays = [retry.delay(n, random.Random(7)) for n in range(1, 6)]
    for n, d in enumerate(delays, start=1):
        nominal = min(4.0, 0.5 * 2 ** (n - 1))
        assert nominal / 2 <= d <= nominal, (n, d)
    rolls = {retry.delay(3, random.Random(seed)) for seed in range(20)}
    assert len(rolls) > 1


def test_retry_comes_from_the_environment() -> None:
    assert LockRetry.from_env({}) == LockRetry()
    retry = LockRetry.from_env(
        {"FLOW_DB_MIGRATION_LOCK_TIMEOUT_S": "2", "FLOW_DB_MIGRATION_ATTEMPTS": "9"}
    )
    assert (retry.lock_timeout_s, retry.attempts) == (2.0, 9)
    for bad in ({"FLOW_DB_MIGRATION_ATTEMPTS": "0"}, {"FLOW_DB_MIGRATION_LOCK_TIMEOUT_S": "-1"}):
        with pytest.raises(ValueError, match="FLOW_DB_MIGRATION_"):
            LockRetry.from_env(bad)


def _package(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    name = "migtest_package"
    pkg = root / name
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "0001_add_column.sql").write_text("ALTER TABLE public.migtest_probe ADD COLUMN c int;\n")
    monkeypatch.syspath_prepend(str(root))
    return name


async def _prepare(target: str) -> None:
    con = await pool.connect(target)
    try:
        await con.execute(
            f"DROP TABLE IF EXISTS public.{TABLE}; DROP TABLE IF EXISTS public.migtest_probe;"
            " CREATE TABLE public.migtest_probe (id int)"
        )
    finally:
        await con.close()


def test_migration_retries_until_the_lock_is_free(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = _package(tmp_path, monkeypatch)
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)
        await asyncio.sleep(seconds)

    async def body() -> None:
        await _prepare(dsn)
        holder = await pool.connect(dsn)
        con = await pool.connect(dsn)
        try:
            tx = holder.transaction()
            await tx.start()
            await holder.execute("LOCK TABLE public.migtest_probe IN ACCESS EXCLUSIVE MODE")

            async def free_later() -> None:
                await asyncio.sleep(1.0)
                await tx.rollback()

            freeing = asyncio.create_task(free_later())
            retry = LockRetry(lock_timeout_s=0.2, attempts=20, base_s=0.1, cap_s=0.4)
            applied = await migrate(con, package=package, table=TABLE, retry=retry, sleep=sleep)
            await freeing
            assert applied == [1]
            assert slept
            assert await con.fetchval(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_name = 'migtest_probe' AND column_name = 'c'"
            )
        finally:
            await holder.close()
            await con.close()

    run(body())


def test_migration_gives_up_after_bounded_attempts(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    package = _package(tmp_path, monkeypatch)

    async def no_sleep(_seconds: float) -> None:
        return None

    async def body() -> None:
        await _prepare(dsn)
        holder = await pool.connect(dsn)
        con = await pool.connect(dsn)
        try:
            tx = holder.transaction()
            await tx.start()
            await holder.execute("LOCK TABLE public.migtest_probe IN ACCESS EXCLUSIVE MODE")
            retry = LockRetry(lock_timeout_s=0.1, attempts=3, base_s=0.01, cap_s=0.02)
            with pytest.raises(MigrationError, match=r"0001_add_column\.sql.*3 attempts"):
                await migrate(con, package=package, table=TABLE, retry=retry, sleep=no_sleep)
            await tx.rollback()
            assert await con.fetchval(f"SELECT count(*) FROM public.{TABLE}") == 0  # noqa: S608
            # The migration lock was released: a second run applies it.
            assert await migrate(con, package=package, table=TABLE, retry=retry) == [1]
        finally:
            await holder.close()
            await con.close()

    run(body())
