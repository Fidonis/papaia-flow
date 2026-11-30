"""A run halted because its connection is no longer shared (FL-17,
FLO-33-A2; ADR 0158) and the recheck that puts it back.

The recheck never releases a run held after the retries of its step
(ADR 0157), a run whose identity is revoked or a run under a kill switch.
Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from engine_support import dsn, engine, plan, record_revoked, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import StepPlan

WITHDRAWN = "connection_withdrawn"


def test_a_withdrawn_hold_is_put_back_once_due(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a")))
            await env.layer.claim("w", 1)
            await env.layer.hold_withdrawn(run_id)
            view = await env.layer.run(run_id)
            assert (view.state, view.hold_cause, view.held) == ("paused", WITHDRAWN, False)
            assert view.steps[0].attempts == 0
            assert await env.layer.release_withdrawn(after_s=3600) == 0
            assert await env.layer.release_withdrawn(after_s=0) == 1
            assert (await env.layer.run(run_id)).state == "running"

    run(body())


def test_the_recheck_never_releases_a_held_run(dsn: str) -> None:  # noqa: F811
    """A person continues a held run (ADR 0157); the recheck of a withdrawn
    connection leaves it where it is, whatever the last journal cause."""

    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a")))
            await env.layer.claim("w", 1)
            await env.layer.hold_withdrawn(run_id)
            await env.sql(
                "UPDATE flow_exec.runs SET held_reason = 'retries_exhausted' WHERE run_id = $1",
                run_id,
            )
            assert await env.layer.release_withdrawn(after_s=0) == 0
            view = await env.layer.run(run_id)
            assert (view.state, view.held) == ("paused", True)

    run(body())


def test_the_recheck_never_releases_a_revoked_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a")))
            await env.layer.claim("w", 1)
            await env.layer.hold_withdrawn(run_id)
            await record_revoked(env.pool, run_id)
            assert await env.layer.release_withdrawn(after_s=0) == 0
            assert (await env.layer.run(run_id)).state == "paused"

    run(body())
