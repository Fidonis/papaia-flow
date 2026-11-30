"""Read access to runs for other services (AR-03, ADR 0044)."""

from __future__ import annotations

import asyncpg
import pytest
from engine_support import dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.grants import run_read_grants
from papaia_flow_engine.pg import PgExecutionLayer

ROLE = "flow_reader_t"


async def _as_reader(con: asyncpg.Connection) -> None:
    await engine_pool.init_connection(con)
    await con.execute(f"SET ROLE {ROLE}")


def test_reader_role_reads_runs_and_writes_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await env.sql(f"DROP ROLE IF EXISTS {ROLE}")
            await env.sql(f"CREATE ROLE {ROLE} NOLOGIN")
            for stmt in run_read_grants(ROLE):
                await env.sql(stmt)
            reader = await asyncpg.create_pool(env.dsn, min_size=1, max_size=2, init=_as_reader)
            try:
                run_id = await env.layer.enqueue(plan())
                view = PgExecutionLayer(reader, 0)
                assert (await view.run(run_id)).run_id == run_id
                assert [r.run_id for r in await view.runs()] == [run_id]
                assert await view.journal(run_id) is not None
                assert await view.audit(run_id) == []
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await view.cancel(run_id, actor="x", reason="y")
                async with reader.acquire() as con:
                    for forbidden in (
                        "UPDATE flow_exec.runs SET state = 'cancelled'",
                        "DELETE FROM flow_exec.queue",
                        "INSERT INTO flow_exec.audit (action) VALUES ('x')",
                        "SELECT * FROM flow_exec.attempt_marks",
                        "SELECT * FROM flow_exec.leadership",
                        "SELECT * FROM flow_exec.transitions",
                    ):
                        with pytest.raises(asyncpg.InsufficientPrivilegeError):
                            await con.execute(forbidden)
            finally:
                await reader.close()
                await env.sql(f"DROP OWNED BY {ROLE}")
                await env.sql(f"DROP ROLE {ROLE}")

    run(body())


def test_role_name_is_checked() -> None:
    with pytest.raises(ValueError, match="role"):
        run_read_grants("a b")
