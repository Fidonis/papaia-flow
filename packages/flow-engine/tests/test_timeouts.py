"""Time limits of engine sessions (ADR 0110).

A statement or a lock wait never hangs a process: every session carries
``statement_timeout`` and ``lock_timeout``, every asyncpg pool a
``command_timeout`` above the statement limit. The migration connection has
its own, larger limits.
"""

from __future__ import annotations

import time

import asyncpg
import pytest
from engine_support import dsn, plan, reset_schema, run  # noqa: F401 - fixture

from papaia_flow_engine import pool
from papaia_flow_engine.leadership import Leadership
from papaia_flow_engine.pg import PgExecutionLayer


def test_defaults_bound_statements_and_lock_waits() -> None:
    limits = pool.Timeouts.from_env({})
    assert limits == pool.Timeouts()
    assert 0 < limits.lock_s < limits.statement_s < limits.command_s
    settings = pool.session_settings(timeouts=limits)
    assert settings["statement_timeout"] == str(int(limits.statement_s * 1000))
    assert settings["lock_timeout"] == str(int(limits.lock_s * 1000))


def test_migration_limits_are_separate_and_larger() -> None:
    normal = pool.Timeouts.from_env({})
    migration = pool.Timeouts.migration_from_env({})
    assert migration.statement_s > normal.statement_s
    assert migration.command_s > migration.statement_s
    assert migration.lock_s >= normal.lock_s


def test_limits_come_from_the_environment() -> None:
    env = {
        "FLOW_DB_STATEMENT_TIMEOUT_S": "12",
        "FLOW_DB_LOCK_TIMEOUT_S": "0.5",
        "FLOW_DB_COMMAND_TIMEOUT_S": "20",
        "FLOW_DB_MIGRATION_STATEMENT_TIMEOUT_S": "900",
    }
    assert pool.Timeouts.from_env(env) == pool.Timeouts(12.0, 0.5, 20.0)
    migration = pool.Timeouts.migration_from_env(env)
    assert migration.statement_s == 900.0  # noqa: PLR2004
    assert migration.command_s > migration.statement_s


@pytest.mark.parametrize(
    "env",
    [
        {"FLOW_DB_LOCK_TIMEOUT_S": "0"},
        {"FLOW_DB_LOCK_TIMEOUT_S": "-1"},
        {"FLOW_DB_STATEMENT_TIMEOUT_S": "soon"},
        {"FLOW_DB_LOCK_TIMEOUT_S": "90", "FLOW_DB_STATEMENT_TIMEOUT_S": "60"},
        # The server cancels first: the client limit lies above the statement limit.
        {"FLOW_DB_STATEMENT_TIMEOUT_S": "60", "FLOW_DB_COMMAND_TIMEOUT_S": "60"},
    ],
)
def test_invalid_limits_refuse_the_start(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="FLOW_DB_"):
        pool.Timeouts.from_env(env)


def test_held_exclusive_lock_makes_a_claim_fail_within_the_limit(
    dsn: str,  # noqa: F811
) -> None:
    limit_s = 0.5

    async def body() -> None:
        await reset_schema(dsn)
        leader = Leadership(dsn, "test")
        epoch = await leader.try_acquire()
        assert epoch is not None
        limits = pool.Timeouts(statement_s=5.0, lock_s=limit_s, command_s=10.0)
        p = await pool.create_pool(dsn, min_size=1, max_size=2, timeouts=limits)
        holder = await pool.connect(dsn)
        try:
            layer = PgExecutionLayer(p, epoch)
            await layer.enqueue(plan())
            tx = holder.transaction()
            await tx.start()
            await holder.execute("LOCK TABLE flow_exec.queue IN ACCESS EXCLUSIVE MODE")
            started = time.monotonic()
            with pytest.raises(asyncpg.exceptions.LockNotAvailableError):
                await layer.claim("w1", 1)
            took = time.monotonic() - started
            await tx.rollback()
            assert took < limit_s + 2.0, took
            assert await layer.claim("w1", 1)
        finally:
            await holder.close()
            await p.close()
            await leader.release()

    run(body())


def test_a_long_statement_is_cancelled_by_the_server(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        limits = pool.Timeouts(statement_s=0.3, lock_s=0.1, command_s=5.0)
        con = await pool.connect(dsn, timeouts=limits)
        try:
            started = time.monotonic()
            with pytest.raises(asyncpg.exceptions.QueryCanceledError):
                await con.execute("SELECT pg_sleep(3)")
            assert time.monotonic() - started < 2.0  # noqa: PLR2004
            assert await con.fetchval("SELECT 1") == 1
        finally:
            await con.close()

    run(body())
