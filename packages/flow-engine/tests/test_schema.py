"""Schema of the execution layer (OP-10, AR-04, AR-05)."""

from __future__ import annotations

import asyncpg
import pytest
from engine_support import DIGEST, dsn, engine, plan, reset_schema, run, sqlstate  # noqa: F401 - fixture

from papaia_flow_engine import pool
from papaia_flow_engine.interface import RunPlan, StepPlan
from papaia_flow_engine.migrate import MigrationError, available, migrate
from papaia_flow_model.states import ALLOWED


def test_migrations_are_numbered_without_gaps() -> None:
    versions = [m.version for m in available()]
    assert versions == list(range(1, len(versions) + 1))


def test_migration_is_idempotent_and_detects_a_changed_file(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        await reset_schema(dsn)
        con = await pool.connect(dsn)
        try:
            assert await migrate(con) == []
            await con.execute("UPDATE public.flow_exec_migrations SET checksum = 'x'")
            with pytest.raises(MigrationError):
                await migrate(con)
        finally:
            await con.close()

    run(body())


def test_hot_queue_table_has_no_foreign_keys_and_own_autovacuum(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            fks = await env.val(
                "SELECT count(*) FROM pg_constraint WHERE contype = 'f'"
                " AND conrelid = 'flow_exec.queue'::regclass"
            )
            assert fks == 0
            options = await env.val(
                "SELECT reloptions FROM pg_class WHERE oid = 'flow_exec.queue'::regclass"
            )
            assert "fillfactor=70" in options
            assert "autovacuum_vacuum_scale_factor=0.0" in options

    run(body())


def test_journal_is_partitioned_and_old_partitions_drop(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            kind = await env.val(
                "SELECT relkind FROM pg_class WHERE oid = 'flow_exec.journal'::regclass"
            )
            assert kind == b"p"
            await env.val("SELECT flow_exec.ensure_journal_partition(date '2020-01-01')")
            dropped = await env.val(
                "SELECT flow_exec.drop_journal_partitions_before(date '2021-01-01')"
            )
            assert dropped == 1

    run(body())


def test_transitions_table_matches_the_model(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            rows = await env.rows("SELECT source, target FROM flow_exec.transitions")
            got = {(r["source"], r["target"]) for r in rows}
            want = {(s.value, t.value) for s, ts in ALLOWED.items() for t in ts}
            assert got == want

    run(body())


def test_database_rejects_transitions_outside_part_1_3(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan())
            async with env.pool.acquire() as con, con.transaction():
                await con.execute("SELECT set_config('flow_exec.cause', 'test', true)")
                with sqlstate("FX002"):
                    await con.execute(
                        "UPDATE flow_exec.runs SET state = 'succeeded' WHERE run_id = $1", run_id
                    )

    run(body())


def test_state_change_without_cause_is_rejected(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan())
            with sqlstate("FX004"):
                await env.sql(
                    "UPDATE flow_exec.runs SET state = 'running' WHERE run_id = $1", run_id
                )
            assert (await env.layer.run(run_id)).state == "queued"

    run(body())


def test_finished_runs_are_immutable(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan())
            await env.layer.cancel(run_id)
            with sqlstate("FX001"):
                await env.sql("UPDATE flow_exec.runs SET position = 1 WHERE run_id = $1", run_id)

    run(body())


def test_run_binds_exactly_one_deployment_digest(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan())
            assert (await env.layer.run(run_id)).deployment_digest == DIGEST
            with sqlstate("FX003"):
                await env.sql(
                    "UPDATE flow_exec.runs SET deployment_digest = $2 WHERE run_id = $1",
                    run_id,
                    "sha256:" + "c" * 64,
                )
            with pytest.raises(asyncpg.CheckViolationError):
                await env.sql(
                    "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps)"
                    " VALUES ('w', 'f', 'latest', '[]')"
                )

    run(body())


def test_transition_and_journal_are_atomic(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan())
            con = await pool.connect(dsn)
            try:
                tx = con.transaction()
                await tx.start()
                await con.execute("SELECT set_config('flow_exec.cause', 'claim', true)")
                await con.execute(
                    "UPDATE flow_exec.runs SET state = 'running' WHERE run_id = $1", run_id
                )
                # The connection dies before the commit.
                killer = await pool.connect(dsn)
                await killer.execute("SELECT pg_terminate_backend($1)", con.get_server_pid())
                await killer.close()
            finally:
                con.terminate()
            assert (await env.layer.run(run_id)).state == "queued"
            journal = await env.layer.journal(run_id)
            assert [(j.source, j.target) for j in journal] == [(None, "queued")]

    run(body())


def test_plan_validation() -> None:
    with pytest.raises(ValueError):
        RunPlan("w", "f", "sha256:abc", (StepPlan("a"),))
    with pytest.raises(ValueError):
        RunPlan("w", "f", DIGEST, ())
    with pytest.raises(ValueError):
        RunPlan("w", "f", DIGEST, (StepPlan("a"), StepPlan("a")))
