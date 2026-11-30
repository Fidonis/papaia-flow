"""Compensation calls with lease, fence and attempt mark (AR-13, AR-17; WP8).

Before WP8 a compensation call had no attempt mark of its own (ADR 0029). A
compensation is now claimed like a step: one worker at a time holds it with
a fenced lease, writes the mark directly before the call and reports the
outcome. An expired lease after a mark leaves an unfinished mark behind; the
next claim reports it, so the worker can decide by the repeatability of the
compensation (ADR 0033).
"""

from __future__ import annotations

import pytest
from engine_support import dsn, engine, plan, run  # noqa: F401

from papaia_flow_engine.interface import (
    CompensationClaim,
    FencedError,
    InvalidTransitionError,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome


async def _compensating(env: object, steps: int = 2) -> int:
    layer = env.layer  # type: ignore[attr-defined]
    run_id: int = await layer.enqueue(
        plan(
            *(StepPlan(f"s{i}", repeatability="safe", compensation=True) for i in range(steps)),
            StepPlan("boom"),
        )
    )
    for _ in range(steps):
        (c,) = await layer.claim("w", 1)
        await layer.mark(c)
        await layer.report(c, Outcome.OK)
    (c,) = await layer.claim("w", 1)
    await layer.mark(c)
    await layer.report(c, Outcome.PERMANENT)
    assert (await layer.run(run_id)).state == "compensating"
    return run_id


def test_compensations_run_in_reverse_order_with_marks(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _compensating(env)
            paths = []
            while (cc := await env.layer.claim_compensation("worker/default/1")) is not None:
                assert isinstance(cc, CompensationClaim)
                assert (cc.attempt, cc.unfinished) == (1, 0)
                await env.layer.mark_compensation(cc)
                await env.layer.report_compensation(cc, ok=True)
                paths.append(cc.path)
            assert paths == ["s1", "s0"]
            view = await env.layer.run(run_id)
            assert (view.state, view.compensated) == ("compensated", ("s1", "s0"))
            marks = await env.rows(
                "SELECT path, attempt, outcome FROM flow_exec.compensation_marks"
                " WHERE run_id = $1 ORDER BY at",
                run_id,
            )
            assert [(m["path"], m["attempt"], m["outcome"]) for m in marks] == [
                ("s1", 1, "ok"),
                ("s0", 1, "ok"),
            ]

    run(body())


def test_one_holder_at_a_time(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await _compensating(env, steps=1)
            cc = await env.layer.claim_compensation("w1")
            assert cc is not None
            assert await env.layer.claim_compensation("w2") is None

    run(body())


def test_report_needs_the_mark_and_a_valid_fence(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await _compensating(env, steps=1)
            cc = await env.layer.claim_compensation("w1")
            assert cc is not None
            with pytest.raises(InvalidTransitionError):
                await env.layer.report_compensation(cc, ok=True)
            await env.layer.mark_compensation(cc)
            await env.sql(
                "UPDATE flow_exec.runs SET comp_lease_until = clock_timestamp()"
                " - interval '1 second' WHERE run_id = $1",
                cc.run_id,
            )
            with pytest.raises(FencedError):
                await env.layer.report_compensation(cc, ok=True)

    run(body())


def test_expired_lease_after_mark_is_reported_to_the_next_claim(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _compensating(env, steps=1)
            first = await env.layer.claim_compensation("w1")
            assert first is not None
            await env.layer.mark_compensation(first)
            await env.sql(
                "UPDATE flow_exec.runs SET comp_lease_until = clock_timestamp()"
                " - interval '1 second' WHERE run_id = $1",
                run_id,
            )
            assert await env.layer.reap() == 1
            second = await env.layer.claim_compensation("w2")
            assert second is not None
            assert (second.path, second.attempt, second.unfinished) == ("s0", 2, 1)
            assert second.fence > first.fence
            with pytest.raises(FencedError):
                await env.layer.mark_compensation(first)
            await env.layer.mark_compensation(second)
            await env.layer.report_compensation(second, ok=False)
            view = await env.layer.run(run_id)
            assert (view.state, view.finished) == ("compensation_failed", True)
            outcomes = await env.rows(
                "SELECT attempt, outcome FROM flow_exec.compensation_marks WHERE run_id = $1"
                " ORDER BY attempt",
                run_id,
            )
            assert [(r["attempt"], r["outcome"]) for r in outcomes] == [(1, None), (2, "failed")]

    run(body())


def test_heartbeat_extends_and_aborts_on_kill_switch(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await _compensating(env, steps=1)
            cc = await env.layer.claim_compensation("w1")
            assert cc is not None
            before = await env.val(
                "SELECT comp_lease_until FROM flow_exec.runs WHERE run_id = $1", cc.run_id
            )
            assert (await env.layer.heartbeat_compensation(cc)).value == "continue"
            after = await env.val(
                "SELECT comp_lease_until FROM flow_exec.runs WHERE run_id = $1", cc.run_id
            )
            assert after >= before
            await env.layer.set_kill_switch("global", True, reason="test", actor="op")
            assert (await env.layer.heartbeat_compensation(cc)).value == "abort"
            assert await env.layer.claim_compensation("w2") is None

    run(body())
