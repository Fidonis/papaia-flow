"""Step attempts on PostgreSQL: lease, fence, attempt mark, error classes, waits.

AR-13, AR-14, AR-15, AR-16, AR-18, AR-22, OP-08, OP-92, P-10.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from engine_support import Env, dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import (
    DeferredError,
    FencedError,
    HeartbeatStatus,
    InvalidTransitionError,
    ReviewDecision,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome

_OPERATOR = ("operator", "decided by test")


async def _one(env: Env, worker: str = "w1"):  # type: ignore[no-untyped-def]
    claims = await env.layer.claim(worker, 1)
    assert len(claims) == 1
    return claims[0]


def test_happy_path_stores_output_before_the_run_moves_on(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a"), StepPlan("b")))
            c = await _one(env)
            assert c.idempotency_key == f"{run_id}:a:0"
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.OK, {"n": 1})
            view = await env.layer.run(run_id)
            assert (view.state, view.position, view.steps[0].output) == ("running", 1, {"n": 1})
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.OK)
            view = await env.layer.run(run_id)
            assert (view.state, view.finished, view.queue_state) == ("succeeded", True, None)
            causes = [j.cause for j in await env.layer.journal(run_id)]
            assert causes == ["created", "claim", "report"]
            assert {j.epoch for j in await env.layer.journal(run_id)} == {env.layer.epoch}

    run(body())


def test_no_attempt_mark_without_a_valid_lease(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await env.layer.enqueue(plan())
            c = await _one(env)
            await env.expire_lease(c.run_id)
            with pytest.raises(FencedError):
                await env.layer.mark(c)
            marks = await env.val("SELECT count(*) FROM flow_exec.attempt_marks")
            assert marks == 0

    run(body())


def test_report_needs_the_attempt_mark(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await env.layer.enqueue(plan())
            c = await _one(env)
            with pytest.raises(InvalidTransitionError):
                await env.layer.report(c, Outcome.OK)

    run(body())


def test_zombie_worker_is_fenced_after_a_new_claim(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a", repeatability="idempotent")))
            old = await _one(env, "old")
            await env.expire_lease(run_id)
            assert await env.layer.reap() == 1
            new = await _one(env, "new")
            assert new.fence > old.fence
            with pytest.raises(FencedError):
                await env.layer.mark(old)
            with pytest.raises(FencedError):
                await env.layer.heartbeat(old)
            await env.layer.mark(new)
            await env.layer.report(new, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_not_sent_resends_without_counting(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a", max_attempts=1)))
            for _ in range(3):
                c = await _one(env)
                await env.layer.mark(c)
                await env.layer.report(c, Outcome.NOT_SENT)
                # Not at once: the target gets a pause first.
                assert await env.layer.claim("w1", 1) == []
                await env.make_due(run_id)
            step = (await env.layer.run(run_id)).steps[0]
            assert (step.status, step.attempts, step.not_sent) == ("pending", 0, 3)

    run(body())


def test_unclear_outcome_of_at_most_once_needs_review(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("pay")))
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.UNKNOWN_OUTCOME)
            view = await env.layer.run(run_id)
            assert (view.state, view.steps[0].status, view.queue_state) == (
                "needs_review",
                "unclear",
                "held",
            )
            assert await env.layer.claim("w", 5) == []
            await env.layer.resolve_review(run_id, ReviewDecision.OCCURRED, *_OPERATOR)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_lease_expiry_after_the_mark_is_unclear(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            once = await env.layer.enqueue(plan(StepPlan("a"), folder="x"))
            again = await env.layer.enqueue(
                plan(StepPlan("a", repeatability="idempotent"), folder="y")
            )
            for c in await env.layer.claim("w", 2):
                await env.layer.mark(c)
                await env.expire_lease(c.run_id)
            assert await env.layer.reap() == 2  # noqa: PLR2004
            assert (await env.layer.run(once)).state == "needs_review"
            view = await env.layer.run(again)
            assert (view.state, view.queue_state, view.steps[0].attempts) == ("running", "ready", 1)

    run(body())


def test_retryable_backs_off_and_at_most_once_never_retries(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            safe = await env.layer.enqueue(plan(StepPlan("a", repeatability="safe"), folder="x"))
            once = await env.layer.enqueue(plan(StepPlan("a"), folder="y"))
            for c in await env.layer.claim("w", 2):
                await env.layer.mark(c)
                await env.layer.report(c, Outcome.RATE_LIMITED, retry_after=120)
            view = await env.layer.run(safe)
            assert (view.state, view.wait_reason, view.queue_state) == (
                "waiting",
                "backoff",
                "waiting",
            )
            delay = await env.val(
                "SELECT extract(epoch FROM due_at - clock_timestamp()) FROM flow_exec.queue"
                " WHERE run_id = $1",
                safe,
            )
            assert 110 < delay <= 300  # noqa: PLR2004 - retry_after honoured, cap 300 s
            # Never repeated by itself: held for a person (FL-41).
            assert (await env.layer.run(once)).state == "paused"
            await env.make_due(safe)
            assert await env.layer.wake_due() == 1
            assert (await env.layer.run(safe)).state == "running"
            assert len(await env.layer.claim("w", 1)) == 1

    run(body())


@pytest.mark.parametrize("outcome", [Outcome.AUTH, Outcome.FORBIDDEN, Outcome.INVALID_INPUT])
def test_other_error_classes_fail_and_compensate(dsn: str, outcome: Outcome) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(
                plan(StepPlan("a", repeatability="safe", compensation=True), StepPlan("b"))
            )
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.OK)
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.report(c, outcome)
            view = await env.layer.run(run_id)
            assert (view.state, view.compensation_pending) == ("compensating", ("a",))
            await env.layer.compensation_result(run_id, ok=True)
            view = await env.layer.run(run_id)
            assert (view.state, view.compensated, view.finished) == ("compensated", ("a",), True)

    run(body())


def test_waiting_runs_hold_no_worker_slot(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waiting = [
                await env.layer.enqueue(
                    plan(StepPlan("ok", wait="approval", wait_seconds=86400), StepPlan("go"))
                )
                for _ in range(5)
            ]
            work = await env.layer.enqueue(plan(StepPlan("a")))
            claims = await env.layer.claim("w", 1)
            # All waits were entered without a lease, the one slot went to real work.
            assert [c.run_id for c in claims] == [work]
            m = await env.layer.metrics()
            assert (m.queue["waiting"], m.queue["leased"]) == (5, 1)
            await env.layer.signal(waiting[0], "approval")
            assert (await env.layer.run(waiting[0])).queue_state == "ready"
            with pytest.raises(InvalidTransitionError):
                await env.layer.signal(waiting[1], "signal")

    run(body())


def test_wait_deadline_and_run_timeout(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            approval = await env.layer.enqueue(
                plan(StepPlan("ok", wait="approval", wait_seconds=3600), folder="x")
            )
            slow = await env.layer.enqueue(plan(StepPlan("a"), folder="y", run_timeout_s=0.01))
            await env.layer.claim("w", 2)
            await env.make_due(approval)
            await asyncio.sleep(0.05)
            assert await env.layer.wake_due() == 2  # noqa: PLR2004
            # The deadline of the approval fails the step (spec change 36,
            # ADR 0107); the deadline of the run times the run out.
            view = await env.layer.run(approval)
            assert (view.state, view.finished) == ("failed", True)
            assert view.steps[0].status == "failed"
            assert view.steps[0].error["class"] == "timeout"
            assert (await env.layer.run(slow)).state == "timed_out"

    run(body())


@pytest.mark.parametrize("wait", ["approval", "signal"])
def test_an_expired_wait_compensates_the_steps_before(dsn: str, wait: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(
                plan(
                    StepPlan("a", repeatability="safe", compensation=True),
                    StepPlan("ok", wait=wait, wait_seconds=3600),
                    StepPlan("b"),
                )
            )
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.OK)
            await env.layer.claim("w", 1)
            assert (await env.layer.run(run_id)).state == "waiting"
            await env.make_due(run_id)
            assert await env.layer.wake_due() == 1
            view = await env.layer.run(run_id)
            assert (view.state, view.compensation_pending) == ("compensating", ("a",))
            assert view.steps[1].error["class"] == "timeout"
            assert view.steps[2].status == "pending"
            with pytest.raises(InvalidTransitionError):
                await env.layer.signal(run_id, wait)  # a late answer changes nothing

    run(body())


def test_fair_assignment_between_folders(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for _ in range(50):
                await env.layer.enqueue(plan(folder="big", workflow="big"))
            small = await env.layer.enqueue(plan(folder="small", workflow="small"))
            claims = await env.layer.claim("w", 2)
            assert small in {c.run_id for c in claims}

    run(body())


def test_workflow_concurrency_limit(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for i in range(5):
                await env.layer.enqueue(plan(folder=f"f{i}"))
            assert len(await env.layer.claim("w", 5, workflow_limit=3)) == 3  # noqa: PLR2004
            assert await env.layer.claim("w", 5, workflow_limit=3) == []

    run(body())


def test_concurrent_claims_never_share_a_step(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            for i in range(40):
                await env.layer.enqueue(plan(folder=f"f{i % 7}", workflow=f"w{i}"))
            results = await asyncio.gather(*(env.layer.claim(f"w{i}", 10) for i in range(4)))
            ids = [c.run_id for claims in results for c in claims]
            assert len(ids) == len(set(ids))
            assert len(ids) == 40  # noqa: PLR2004

    run(body())


def test_kill_switch_scopes_block_new_steps_and_defer_the_mark(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            mail = await env.layer.enqueue(
                plan(StepPlan("a", provider="mail"), folder="x", workflow="x")
            )
            other = await env.layer.enqueue(plan(folder="y", workflow="y"))
            c = await _one(env)
            assert c.run_id == mail
            started = time.monotonic()
            assert await env.layer.set_kill_switch("provider:mail", on=True, reason="test") == 1
            assert time.monotonic() - started < 2.0  # noqa: PLR2004 - P-10
            with pytest.raises(DeferredError):
                await env.layer.mark(c)
            assert await env.layer.heartbeat(c) is HeartbeatStatus.ABORT
            assert [x.run_id for x in await env.layer.claim("w", 5)] == [other]
            assert (await env.layer.run(mail)).state == "paused"
            await env.layer.set_kill_switch("provider:mail", on=False)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.OK)
            assert (await env.layer.run(mail)).state == "succeeded"
            with pytest.raises(ValueError):
                await env.layer.set_kill_switch("tenant:x", on=True)

    run(body())


def test_kill_switch_holds_ready_steps_until_released(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a"), StepPlan("b")))
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.OK)
            await env.layer.set_kill_switch("global", on=True)
            assert (await env.layer.run(run_id)).queue_state == "held"
            await env.layer.set_kill_switch("global", on=False)
            assert (await env.layer.run(run_id)).queue_state == "ready"

    run(body())


def test_heartbeat_extends_the_lease_and_aborts_after_the_step_deadline(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, lease_s=1.0) as env:
            await env.layer.enqueue(plan(StepPlan("a", timeout_s=0.3)))
            c = await _one(env)
            assert await env.layer.heartbeat(c) is HeartbeatStatus.CONTINUE
            await asyncio.sleep(0.4)
            assert await env.layer.heartbeat(c) is HeartbeatStatus.ABORT

    run(body())


def test_freeze_gap_extends_leases(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, lease_s=0.2) as env:
            await env.layer.enqueue(plan())
            c = await _one(env)
            await asyncio.sleep(0.3)
            # flow-control stood still for 60 s: the worker is not fenced.
            assert await env.layer.reap(gap_s=60.0) == 0
            await env.layer.mark(c)

    run(body())


def test_reauthentication_holds_and_releases_the_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a"), StepPlan("b")))
            c = await _one(env)
            await env.layer.mark(c)
            await env.layer.token_expired(run_id)
            with pytest.raises(DeferredError):
                await env.layer.report(c, Outcome.OK)
            await env.layer.reauthenticated(run_id)
            await env.layer.report(c, Outcome.OK)
            assert (await env.layer.run(run_id)).position == 1

    run(body())
