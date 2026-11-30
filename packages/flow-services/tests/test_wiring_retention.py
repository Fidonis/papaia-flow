"""Retention reaches the tables of ADR 0117: pins of settings go with the
payload of their run, rate buckets with the hourly purge and with the
erasure of a person (ADR 0118). Needs ``FLOW_TEST_DSN``."""

from __future__ import annotations

import pytest
from engine_support import DIGEST, TEST_ACCOUNT, Env, dsn, run  # noqa: F401 - fixture
from test_run_retention import _ended, rig

from papaia_flow_engine.interface import InvalidTransitionError, RunStart
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import for_run
from papaia_flow_services import erasure, limits
from papaia_flow_services.retention import RunPurge


async def _pin(env: Env, run_id: int) -> None:
    await env.sql(
        "INSERT INTO flow_api.run_settings (run_id, workflow, version, settings)"
        " VALUES ($1, 'hello', 1, $2)",
        run_id,
        {"approver": "P-ada"},
    )


async def _pins(env: Env) -> list[int]:
    rows = await env.pool.fetch("SELECT run_id FROM flow_api.run_settings ORDER BY run_id")
    return [r["run_id"] for r in rows]


def test_the_pin_of_a_run_goes_with_its_payload(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as env:
            kept = await _ended(env, DIGEST, Outcome.OK, "6 days")
            due = await _ended(env, DIGEST, Outcome.OK, "8 days")
            waiting = await env.layer.start(
                RunStart(
                    workflow="hello",
                    folder="demo",
                    deployment_digest=DIGEST,
                    input={},
                    identity=for_run("manual", "service", service_account=TEST_ACCOUNT),
                )
            )
            for run_id in (kept, due, waiting):
                await _pin(env, run_id)
            assert await RunPurge(env.pool, env.layer).sweep() == (1, 0)
            assert await _pins(env) == [kept, waiting]
            # A run that has not ended keeps its pin: the next plan decision
            # must read the same values.
            with pytest.raises(InvalidTransitionError):
                await erasure.erase(env.pool, env.layer, waiting, actor="P-dpo", reason="request")
            assert await _pins(env) == [kept, waiting]
            await erasure.erase(env.pool, env.layer, kept, actor="P-dpo", reason="request")
            assert await _pins(env) == [waiting]
            # A pin whose run is gone goes with the metadata.
            await _pin(env, 987654)
            await erasure.drop_side_rows(env.pool, [987654])
            assert await _pins(env) == [waiting]

    run(body())


def test_idle_rate_buckets_are_purged_and_a_person_takes_theirs_along(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as env:
            for subject, age in (
                ("person:P-ada", 2 * 86400.0),
                ("person:P-bob", 600.0),
                ("service:svc-flow-demo", 3 * 86400.0),
                ("person:P-eve", 60.0),
            ):
                await env.sql(
                    "INSERT INTO flow_api.rate_buckets (subject, tokens, updated_at)"
                    " VALUES ($1, 3, clock_timestamp() - make_interval(secs => $2))",
                    subject,
                    age,
                )
            # A bucket nobody charged for a day is full again and says nothing.
            assert await limits.purge_buckets(env.pool) == 2
            assert await limits.erase_person(env.pool, "P-eve") == 1
            rows = await env.pool.fetch("SELECT subject FROM flow_api.rate_buckets")
            assert [r["subject"] for r in rows] == ["person:P-bob"]

    run(body())
