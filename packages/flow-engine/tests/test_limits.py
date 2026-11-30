"""Worker pools (OP-13, B-16) and concurrency limits per worker, connection,
model and provider (GW-19) in the assignment (WP8)."""

from __future__ import annotations

import asyncio

import pytest
from engine_support import dsn, engine, plan, run  # noqa: F401

from papaia_flow_engine.interface import (
    CONCURRENCY_LIMITS,
    WORKER_CONCURRENCY,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome


def test_gw19_defaults() -> None:
    assert WORKER_CONCURRENCY == 20  # noqa: PLR2004
    assert CONCURRENCY_LIMITS == {"connection": 5, "model": 4, "provider": 10}


def test_limit_keys_of_a_step() -> None:
    step = StepPlan("a", provider="files", connection="share", model="m1")
    assert step.limit_keys() == ("provider:files", "connection:share", "model:m1")
    assert StepPlan("b").limit_keys() == ()


def test_pool_name_is_checked() -> None:
    with pytest.raises(ValueError, match="pool"):
        StepPlan("a", pool="Bad Pool")


def test_worker_of_a_pool_gets_no_step_of_another_pool(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            fetch = await env.layer.enqueue(plan(StepPlan("a", pool="fetch"), folder="x"))
            default = await env.layer.enqueue(plan(StepPlan("a"), folder="y"))
            got = await env.layer.claim("worker/default/1", 5)
            assert [c.run_id for c in got] == [default]
            got = await env.layer.claim("worker/fetch/1", 5, pool="fetch")
            assert [c.run_id for c in got] == [fetch]
            assert await env.layer.claim("worker/fetch/1", 5, pool="fetch") == []

    run(body())


def test_limit_per_connection(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            ids = [
                await env.layer.enqueue(
                    plan(StepPlan("a", connection="share"), folder=f"f{i}", workflow=f"w{i}")
                )
                for i in range(7)
            ]
            first = await env.layer.claim("w1", 20)
            assert len(first) == CONCURRENCY_LIMITS["connection"]
            assert await env.layer.claim("w2", 20) == []
            # A finished step frees its slot.
            await env.layer.mark(first[0])
            await env.layer.report(first[0], Outcome.OK)
            again = await env.layer.claim("w2", 20)
            assert len(again) == 1
            assert {c.run_id for c in first + again} <= set(ids)

    run(body())


def test_limits_per_model_and_provider_are_configurable(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for i in range(6):
                await env.layer.enqueue(
                    plan(StepPlan("a", model="m"), folder=f"m{i}", workflow=f"wm{i}")
                )
                await env.layer.enqueue(
                    plan(StepPlan("a", provider="p"), folder=f"p{i}", workflow=f"wp{i}")
                )
            got = await env.layer.claim("w", 20, limits={"model": 2, "provider": 3})
            models = [c for c in got if c.plan is not None and c.plan.model == "m"]
            providers = [c for c in got if c.plan is not None and c.plan.provider == "p"]
            assert (len(models), len(providers)) == (2, 3)

    run(body())


def test_limit_per_worker(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for i in range(WORKER_CONCURRENCY + 5):
                await env.layer.enqueue(plan(StepPlan("a"), folder=f"f{i}", workflow=f"w{i}"))
            first = await env.layer.claim("w1", 15)
            second = await env.layer.claim("w1", 15)
            assert len(first) + len(second) == WORKER_CONCURRENCY
            assert len(await env.layer.claim("w2", 15)) == 5  # noqa: PLR2004

    run(body())


def test_concurrent_assigners_respect_a_limit(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for i in range(12):
                await env.layer.enqueue(
                    plan(StepPlan("a", connection="db"), folder=f"f{i}", workflow=f"w{i}")
                )
            results = await asyncio.gather(*(env.layer.claim(f"w{i}", 4) for i in range(4)))
            leased = await env.val(
                "SELECT count(*) FROM flow_exec.queue WHERE state = 'leased'"
                " AND 'connection:db' = ANY(limit_keys)"
            )
            assert leased == sum(len(r) for r in results)
            assert leased <= CONCURRENCY_LIMITS["connection"]

    run(body())
