"""Regular retention purge of run data (OP-16, DS-02, GW-30 to GW-32, P-19,
B-18 part; ADR 0088). The database tests need ``FLOW_TEST_DSN``."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from api_support import HELLO, classed, reset_api, reset_governance
from engine_support import DIGEST, OTHER_DIGEST, TEST_ACCOUNT, Env, dsn, engine, run  # noqa: F401 - fixture
from test_planning import Scripted, linear
from test_subject_rights import backdate_end

from papaia_flow_engine.interface import RunNotFoundError, RunStart
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import for_run
from papaia_flow_services import retention
from papaia_flow_services.retention import RunPurge, RunRetention


def test_retention_defaults_bounds_and_the_caps_of_p19() -> None:
    assert retention.retention_from({}) == RunRetention(7, 30, 90)
    assert retention.retention_from(
        {
            "FLOW_RUN_PAYLOAD_DAYS": "0",
            "FLOW_RUN_FAILED_PAYLOAD_DAYS": " 90 ",
            "FLOW_RUN_METADATA_DAYS": "90",
        }
    ) == RunRetention(0, 90, 90)
    for env in (
        {"FLOW_RUN_PAYLOAD_DAYS": "31"},  # GW-30: 0 to 30
        {"FLOW_RUN_PAYLOAD_DAYS": "-1"},
        {"FLOW_RUN_FAILED_PAYLOAD_DAYS": "91"},  # GW-31: 0 to 90
        {"FLOW_RUN_METADATA_DAYS": "0"},
        {"FLOW_RUN_METADATA_DAYS": "91"},  # GW-32: 90 days, never longer
        {"FLOW_RUN_METADATA_DAYS": "20"},  # shorter than the payload of failed runs
    ):
        with pytest.raises(ValueError, match="FLOW_RUN_"):
            retention.retention_from(env)
    keep = RunRetention(30, 90, 90)
    # P-19 caps the configured days per data class.
    assert keep.days("succeeded", "internal") == 30
    assert keep.days("failed", "public") == 90
    assert keep.days("failed", "personal") == 90
    assert keep.days("failed", "employee") == 60
    assert keep.days("failed", "special") == 30
    assert keep.days("cancelled", "professional_secret") == 30
    # Without a known data class the strictest cap applies.
    assert keep.days("failed", None) == 30
    assert RunRetention(7, 30, 90).days("timed_out", "internal") == 30


@asynccontextmanager
async def rig(dsn: str) -> AsyncIterator[Env]:  # noqa: F811
    async with engine(dsn, planner=Scripted(linear("a", max_attempts=1))) as env:
        await reset_api(dsn)
        await reset_governance(dsn)
        for digest, data_class in ((DIGEST, "internal"), (OTHER_DIGEST, "special")):
            await env.sql(
                "INSERT INTO flow_api.deployments (workflow, folder, state, definition,"
                " definition_digest, deployment_digest, created_by)"
                " VALUES ('hello', 'demo', 'superseded', $1, $2, $2, 'rig')",
                classed(HELLO, data_class),
                digest,
            )
        yield env


async def _ended(env: Env, digest: str, outcome: Outcome, age: str) -> int:
    run_id = await env.layer.start(
        RunStart(
            workflow="hello",
            folder="demo",
            deployment_digest=digest,
            input={"mail": "a@b.c"},
            identity=for_run("manual", "service", service_account=TEST_ACCOUNT),
        )
    )
    claims = await env.layer.claim("w1", 1)
    await env.layer.mark(claims[0])
    await env.layer.report(claims[0], outcome, {"mail": "a@b.c"})
    assert (await env.layer.run(run_id)).finished
    await backdate_end(env, run_id, age)
    return run_id


async def _side_rows(env: Env, run_id: int) -> None:
    """A batch with a chunk and an error, and an approval task with a vote."""
    batch = await env.val(
        "INSERT INTO flow_api.batches (run_id, step, workflow, folder, deployment_digest,"
        " run_mode, started_by, pointer, path, frame, size, parallel, total, state)"
        " VALUES ($1, 'each', 'hello', 'demo', $2, 'caller', 'P-ada', '/rows', '$.rows',"
        " $3, 10, 1, 1, 'cancelled') RETURNING id",
        run_id,
        DIGEST,
        {"vars": {"mail": "a@b.c"}},
    )
    await env.sql(
        "INSERT INTO flow_api.batch_chunks (batch_id, n, first_row, count, rows)"
        " VALUES ($1, 0, 0, 1, $2)",
        batch,
        [{"mail": "a@b.c"}],
    )
    await env.sql(
        "INSERT INTO flow_api.batch_errors (batch_id, row_no, step, error, child_run)"
        " VALUES ($1, 0, 'send', $2, 4242)",
        batch,
        {"class": "permanent", "code": "x.bad", "detail": {"mail": "a@b.c"}},
    )
    task = await env.val(
        "INSERT INTO flow_api.approval_tasks (run_id, position, step, workflow, folder,"
        " deployment_digest, started_by, parameter_hash, persons, groups, outcomes, quorum,"
        " title, since, state, decision, decided_at) VALUES ($1, 0, 'ok', 'hello', 'demo',"
        " $2, 'P-ada', $3, ARRAY['P-rev'], ARRAY[]::text[], ARRAY['approve'], 1,"
        " 'Order of a@b.c', clock_timestamp(), 'decided', 'approve', clock_timestamp())"
        " RETURNING id",
        run_id,
        DIGEST,
        "sha256:" + "c" * 64,
    )
    await env.sql(
        "INSERT INTO flow_api.approval_votes (task_id, person, outcome, form)"
        " VALUES ($1, 'P-rev', 'approve', $2)",
        task,
        {"note": "a@b.c is known"},
    )


async def _side(env: Env, run_id: int) -> dict[str, Any]:
    row = await env.pool.fetchrow(
        "SELECT b.frame, b.started_by AS batch_by, c.rows, c.state AS chunk, e.error,"
        " t.title, t.started_by AS task_by, v.form FROM flow_api.batches b"
        " JOIN flow_api.batch_chunks c ON c.batch_id = b.id"
        " JOIN flow_api.batch_errors e ON e.batch_id = b.id"
        " JOIN flow_api.approval_tasks t ON t.run_id = b.run_id"
        " JOIN flow_api.approval_votes v ON v.task_id = t.id WHERE b.run_id = $1",
        run_id,
    )
    return {} if row is None else dict(row)


def test_purge_erases_payload_after_the_retention_of_its_class_and_state(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as env:
            kept = await _ended(env, DIGEST, Outcome.OK, "6 days")
            due = await _ended(env, DIGEST, Outcome.OK, "8 days")
            failed_kept = await _ended(env, DIGEST, Outcome.PERMANENT, "20 days")
            failed_due = await _ended(env, DIGEST, Outcome.PERMANENT, "31 days")
            # GW-31 allows 90 days, P-19 caps class special at 30.
            special_due = await _ended(env, OTHER_DIGEST, Outcome.PERMANENT, "31 days")
            await env.layer.restrict_run(due, True, actor="P-dpo", reason="Art. 18")
            await _side_rows(env, due)
            purge = RunPurge(env.pool, env.layer, RunRetention(7, 90, 90))
            erased, dropped = await purge.sweep()
            assert (erased, dropped) == (2, 0)
            for run_id in (kept, failed_kept, failed_due):
                assert (await env.layer.run(run_id)).input is not None, run_id
            # A restriction does not extend the retention (ADR 0087).
            for run_id in (due, special_due):
                view = await env.layer.run(run_id)
                assert (view.input, view.output, view.erased_at is not None) == (None, None, True)
            side = await _side(env, due)
            assert side == {
                "frame": {},
                "batch_by": "",
                "rows": None,
                "chunk": "skipped",
                "error": {"class": "permanent", "code": "x.bad"},
                "title": None,
                "task_by": "",
                "form": None,
            }
            (entry,) = [
                json.loads(r["body"])
                for r in await env.rows("SELECT body FROM flow_gov.chain ORDER BY seq")
            ]
            assert entry["action"] == "run.retention"
            assert entry["detail"]["erased"] == 2
            assert "a@b.c" not in json.dumps(entry)
            # Nothing more is due; a second sweep writes nothing.
            assert await purge.sweep() == (0, 0)
            assert await env.val("SELECT count(*) FROM flow_gov.chain") == 1

    run(body())


def test_purge_drops_metadata_after_gw32_with_the_side_rows(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as env:
            old = await _ended(env, DIGEST, Outcome.OK, "91 days")
            young = await _ended(env, DIGEST, Outcome.OK, "10 days")
            await _side_rows(env, old)
            await env.sql(
                "INSERT INTO flow_api.subflows (parent_run, step, child_run, deployment_digest)"
                " VALUES ($1, 'sub', $2, $3)",
                old,
                young,
                DIGEST,
            )
            erased, dropped = await RunPurge(env.pool, env.layer, RunRetention()).sweep()
            assert (erased, dropped) == (2, 1)
            with pytest.raises(RunNotFoundError):
                await env.layer.run(old)
            assert (await env.layer.run(young)).erased_at is not None
            for table in ("batches", "approval_tasks", "subflows"):
                count = await env.val(f"SELECT count(*) FROM flow_api.{table}")  # noqa: S608
                assert count == 0, table

    run(body())
