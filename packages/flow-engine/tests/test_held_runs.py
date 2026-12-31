"""Retries, held runs and no duplicate writes on PostgreSQL (FL-41, FLO-31).

A step that keeps failing with a retryable error, or whose outcome stays
unclear, is retried as its setting says; then the run is held ("Angehalten")
for a person, who continues it once the target runs again. A write is sent
with the same idempotency key on every attempt and after continuing, so the
target keeps one entry.
"""

from __future__ import annotations

from typing import Any

import asyncpg
import pytest
from engine_support import Env, dsn, engine, plan, run  # noqa: F401 - fixture
from test_planning import Scripted, start

from papaia_flow_engine.interface import (
    Claim,
    Complete,
    Extend,
    HeldRun,
    InvalidTransitionError,
    PlanContext,
    StepPlan,
)
from papaia_flow_engine.retry import NOT_SENT_MAX, Outcome

_OPERATOR = ("P-anna", "target runs again")


async def _one(env: Env) -> Claim:
    claims = await env.layer.claim("w1", 1)
    assert len(claims) == 1
    return claims[0]


class Target:
    """A target that deduplicates writes by idempotency key, as the contract
    of an action asks (same key, at most one effect)."""

    def __init__(self) -> None:
        self.entries: dict[str, int] = {}

    def write(self, key: str) -> None:
        self.entries.setdefault(key, len(self.entries) + 1)


async def _attempt(env: Env, outcome: Outcome, target: Target | None = None) -> Claim:
    c = await _one(env)
    await env.layer.mark(c)
    if target is not None:
        target.write(c.idempotency_key)
    await env.layer.report(c, outcome, {"class": outcome.value})
    return c


def _write(**kw: Any) -> StepPlan:
    return StepPlan("archive", repeatability="idempotent", provider="paperless", **kw)


def test_idempotency_key_names_run_step_and_attempt_group(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(_write()))
            c = await _one(env)
            assert c.idempotency_key == f"{run_id}:archive:0"

    run(body())


def test_retry_after_timeout_writes_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            target = Target()
            run_id = await env.layer.enqueue(plan(_write()))
            # The target wrote, but the answer never came (timeout).
            first = await _attempt(env, Outcome.UNKNOWN_OUTCOME, target)
            second = await _attempt(env, Outcome.OK, target)
            assert first.idempotency_key == second.idempotency_key
            assert len(target.entries) == 1
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_exhausted_retries_hold_the_run_and_tell_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        held: list[tuple[int, int]] = []

        async def on_hold(con: asyncpg.Connection, run: HeldRun) -> None:
            # Called inside the transaction of the hold (outbox of the services).
            assert con.is_in_transaction()
            assert (run.workflow, run.folder, run.step) == ("w", "f", "archive")
            held.append((run.run_id, run.hold))

        async with engine(dsn) as env:
            env.layer.on_hold = on_hold
            run_id = await env.layer.enqueue(plan(_write(max_attempts=2)))
            await _attempt(env, Outcome.RETRYABLE)
            view = await env.layer.run(run_id)
            assert (view.state, view.wait_reason) == ("waiting", "backoff")
            await env.make_due(run_id)
            assert await env.layer.wake_due() == 1
            await _attempt(env, Outcome.RETRYABLE)
            view = await env.layer.run(run_id)
            assert (view.state, view.queue_state, view.held) == ("paused", "held", True)
            assert (view.failed_step, view.error_class, view.error_code) == (
                "archive",
                "retryable",
                "FLOW-TARGET-UNREACHABLE",
            )
            assert (view.steps[0].status, view.steps[0].attempts) == ("pending", 2)
            assert [j.cause for j in await env.layer.journal(run_id)][-1] == "retries_exhausted"
            assert held == [(run_id, 1)]
            assert await env.layer.claim("w1", 5) == []
            # A held run is no failure: the failure handler is not started.
            assert await env.layer.failures() == []

    run(body())


def test_a_language_model_step_is_held_with_its_own_code(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            step = StepPlan("sum", repeatability="safe", max_attempts=1, model="m1")
            run_id = await env.layer.enqueue(plan(step))
            await _attempt(env, Outcome.UNKNOWN_OUTCOME)
            view = await env.layer.run(run_id)
            assert (view.state, view.error_code) == ("paused", "FLOW-MODEL-UNREACHABLE")

    run(body())


def test_continue_sends_the_write_once_more_with_the_same_key(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            target = Target()
            run_id = await env.layer.enqueue(plan(_write(max_attempts=1), StepPlan("b")))
            before = await _attempt(env, Outcome.UNKNOWN_OUTCOME, target)
            assert (await env.layer.run(run_id)).state == "paused"
            await env.layer.continue_held(run_id, *_OPERATOR)
            view = await env.layer.run(run_id)
            assert (view.state, view.held, view.error_code, view.failed_step) == (
                "running",
                False,
                None,
                None,
            )
            assert view.steps[0].attempts == 0
            after = await _attempt(env, Outcome.OK, target)
            assert after.idempotency_key == before.idempotency_key
            await _attempt(env, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "succeeded"
            assert len(target.entries) == 1
            audit = await env.layer.audit(run_id)
            assert [(a.action, a.actor, a.reason) for a in audit] == [
                ("continue", "P-anna", "target runs again")
            ]
            causes = [j.cause for j in await env.layer.journal(run_id)]
            assert "continue" in causes

    run(body())


def test_a_second_hold_tells_again(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        holds: list[int] = []

        async def on_hold(_con: asyncpg.Connection, run: HeldRun) -> None:
            holds.append(run.hold)

        async with engine(dsn) as env:
            env.layer.on_hold = on_hold
            run_id = await env.layer.enqueue(plan(_write(max_attempts=1)))
            await _attempt(env, Outcome.RETRYABLE)
            await env.layer.continue_held(run_id, *_OPERATOR)
            await _attempt(env, Outcome.RETRYABLE)
            assert holds == [1, 2]

    run(body())


def test_continue_needs_a_held_run_an_actor_and_a_reason(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            running = await env.layer.enqueue(plan(_write()))
            with pytest.raises(InvalidTransitionError):
                await env.layer.continue_held(running, *_OPERATOR)
            # Paused by a kill switch: the switch decides, not "continue".
            c = await _one(env)
            await env.layer.set_kill_switch("global", True)
            assert (await env.layer.run(running)).state == "paused"
            with pytest.raises(InvalidTransitionError):
                await env.layer.continue_held(running, *_OPERATOR)
            await env.layer.set_kill_switch("global", False)
            await env.layer.mark(c)
            await env.layer.report(c, Outcome.RETRYABLE)
            await env.make_due(running)
            await env.layer.wake_due()
            await _attempt(env, Outcome.RETRYABLE)
            await env.make_due(running)
            await env.layer.wake_due()
            await _attempt(env, Outcome.RETRYABLE)
            assert (await env.layer.run(running)).held
            with pytest.raises(ValueError, match="actor and a reason"):
                await env.layer.continue_held(running, "P-anna", "")

    run(body())


def test_no_switch_and_no_lifted_restriction_releases_a_held_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(_write(max_attempts=1)))
            await _attempt(env, Outcome.RETRYABLE)
            await env.layer.set_kill_switch("global", True)
            await env.layer.set_kill_switch("global", False)
            assert (await env.layer.run(run_id)).state == "paused"
            await env.layer.restrict_run(run_id, True, actor="dpo", reason="Art. 18")
            await env.layer.restrict_run(run_id, False, actor="dpo", reason="Art. 18")
            view = await env.layer.run(run_id)
            assert (view.state, view.held) == ("paused", True)
            # A cancel ends it as any paused run.
            await env.layer.cancel(run_id, actor="P-anna", reason="not needed")
            assert (await env.layer.run(run_id)).state == "cancelled"

    run(body())


def test_continue_of_a_run_under_a_kill_switch_waits_for_the_switch(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(_write(max_attempts=1)))
            await _attempt(env, Outcome.RETRYABLE)
            await env.layer.set_kill_switch("global", True)
            await env.layer.continue_held(run_id, *_OPERATOR)
            assert (await env.layer.run(run_id)).state == "running"
            assert await env.layer.claim("w1", 1) == []
            await env.layer.set_kill_switch("global", False)
            await _attempt(env, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


# -- a declared error path after an unclear outcome (FLO-31-A4) ----------------------


def _guarded(step: StepPlan) -> Scripted:
    """``step`` with a declared error path: "caught" runs once it failed."""

    def decide(ctx: PlanContext) -> Extend | Complete:
        if not ctx.steps:
            return Extend((step,))
        if len(ctx.steps) == 1 and ctx.steps[0].status == "failed":
            return Extend((StepPlan("caught"),))
        return Complete("succeeded")

    return Scripted(decide)


async def _lose(env: Env, run_id: int) -> None:
    """The worker marks the attempt and is never heard of again."""
    await env.layer.mark(await _one(env))
    await env.expire_lease(run_id)
    assert await env.layer.reap() == 1


@pytest.mark.parametrize("lost", [False, True], ids=["report", "lease_expiry"])
def test_an_unclear_reading_step_takes_its_error_path_after_the_last_attempt(
    dsn: str,  # noqa: F811
    lost: bool,
) -> None:
    held: list[int] = []

    async def on_hold(_con: asyncpg.Connection, run: HeldRun) -> None:
        held.append(run.run_id)

    step = StepPlan("ask", repeatability="safe", max_attempts=2, model="m1", on_failure="continue")
    planner = _guarded(step)

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            env.layer.on_hold = on_hold
            run_id = await env.layer.start(start())
            for attempt in (1, 2):
                assert (await env.layer.run(run_id)).state in ("queued", "running")
                if lost:
                    await _lose(env, run_id)
                else:
                    await _attempt(env, Outcome.UNKNOWN_OUTCOME)
                assert (await env.layer.run(run_id)).steps[0].attempts == attempt
            view = await env.layer.run(run_id)
            assert (view.state, view.held) == ("running", False)
            assert [(s.id, s.status) for s in view.steps] == [
                ("ask", "failed"),
                ("caught", "pending"),
            ]
            # The error path reads the class, as for every other failure.
            assert planner.seen[-1].steps[0].error == {
                "class": "unknown_outcome",
                "detail": None if lost else {"class": "unknown_outcome"},
            }
            await _attempt(env, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "succeeded"
            assert held == []

    run(body())


@pytest.mark.parametrize("lost", [False, True], ids=["report", "lease_expiry"])
def test_an_unclear_write_is_held_although_it_has_an_error_path(dsn: str, lost: bool) -> None:  # noqa: F811
    # The target may hold the entry: "failed" would be a guess (ADR 0157).
    async def body() -> None:
        async with engine(dsn, planner=_guarded(_write(max_attempts=1, on_failure="continue"))) as (
            env
        ):
            target = Target()
            run_id = await env.layer.start(start())
            if lost:
                await _lose(env, run_id)
            else:
                await _attempt(env, Outcome.UNKNOWN_OUTCOME, target)
            view = await env.layer.run(run_id)
            assert (view.state, view.held, view.error_class) == ("paused", True, "unknown_outcome")
            assert [s.id for s in view.steps] == ["archive"]
            await env.layer.continue_held(run_id, *_OPERATOR)
            await _attempt(env, Outcome.OK, target)
            assert (await env.layer.run(run_id)).state == "succeeded"
            assert len(target.entries) == 1

    run(body())


def test_an_unclear_step_that_may_run_once_goes_to_review_despite_an_error_path(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with engine(dsn, planner=_guarded(StepPlan("a", on_failure="continue"))) as env:
            run_id = await env.layer.start(start())
            await _attempt(env, Outcome.UNKNOWN_OUTCOME)
            view = await env.layer.run(run_id)
            assert (view.state, view.steps[0].status) == ("needs_review", "unclear")

    run(body())


def test_an_unclear_reading_step_without_an_error_path_is_held(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        step = StepPlan("ask", repeatability="safe", max_attempts=1, model="m1")
        async with engine(dsn, planner=_guarded(step)) as env:
            run_id = await env.layer.start(start())
            await _attempt(env, Outcome.UNKNOWN_OUTCOME)
            view = await env.layer.run(run_id)
            assert (view.state, view.held, view.error_code) == (
                "paused",
                True,
                "FLOW-MODEL-UNREACHABLE",
            )

    run(body())


# -- a target that cannot be reached (ADR 0157, addendum 2) ---------------------------


async def _refuse(env: Env, run_id: int, times: int) -> None:
    """The connection is refused ``times`` times; the pauses are skipped."""
    for _ in range(times):
        await env.make_due(run_id)
        await _attempt(env, Outcome.NOT_SENT)


@pytest.mark.parametrize("repeatability", ["safe", "idempotent", "at_most_once"])
def test_a_call_never_sent_takes_the_error_path_after_the_bound(
    dsn: str,  # noqa: F811
    repeatability: str,
) -> None:
    # Nothing reached the target, so "failed" is the truth for a write as well.
    planner = _guarded(StepPlan("a", repeatability=repeatability, on_failure="continue"))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            run_id = await env.layer.start(start())
            await _refuse(env, run_id, NOT_SENT_MAX - 1)
            view = await env.layer.run(run_id)
            assert (view.state, view.steps[0].status) == ("running", "pending")
            await _refuse(env, run_id, 1)
            view = await env.layer.run(run_id)
            assert [(s.id, s.status) for s in view.steps] == [
                ("a", "failed"),
                ("caught", "pending"),
            ]
            assert (view.steps[0].attempts, view.steps[0].not_sent) == (0, NOT_SENT_MAX)
            assert planner.seen[-1].steps[0].error == {
                "class": "not_sent",
                "detail": {"class": "not_sent"},
            }
            await _attempt(env, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_a_call_never_sent_goes_on_trying_without_an_error_path(dsn: str) -> None:  # noqa: F811
    # A service that restarts for longer than the bound costs no run.
    async def body() -> None:
        async with engine(dsn, planner=_guarded(StepPlan("a"))) as env:
            run_id = await env.layer.start(start())
            await _refuse(env, run_id, NOT_SENT_MAX * 2)
            view = await env.layer.run(run_id)
            assert (view.state, view.held, view.steps[0].status) == ("running", False, "pending")
            await env.make_due(run_id)
            await _attempt(env, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_a_write_sent_once_never_takes_the_error_path_for_a_refused_connection(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        planner = _guarded(_write(max_attempts=3, on_failure="continue"))
        async with engine(dsn, planner=planner) as env:
            target = Target()
            run_id = await env.layer.start(start())
            # The target wrote, the answer was lost, then the target went away.
            await _attempt(env, Outcome.UNKNOWN_OUTCOME, target)
            await _refuse(env, run_id, NOT_SENT_MAX * 2)
            view = await env.layer.run(run_id)
            assert (view.state, [s.id for s in view.steps]) == ("running", ["archive"])
            await env.make_due(run_id)
            await _attempt(env, Outcome.OK, target)
            assert (await env.layer.run(run_id)).state == "succeeded"
            assert len(target.entries) == 1

    run(body())


def test_a_continued_write_does_not_forget_that_it_may_have_acted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        planner = _guarded(_write(max_attempts=1, on_failure="continue"))
        async with engine(dsn, planner=planner) as env:
            run_id = await env.layer.start(start())
            await _attempt(env, Outcome.UNKNOWN_OUTCOME)
            assert (await env.layer.run(run_id)).held
            await env.layer.continue_held(run_id, *_OPERATOR)
            await _refuse(env, run_id, NOT_SENT_MAX * 2)
            view = await env.layer.run(run_id)
            assert (view.state, [s.id for s in view.steps]) == ("running", ["archive"])

    run(body())


def test_a_reading_step_sent_before_takes_the_error_path(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        step = StepPlan("ask", repeatability="safe", max_attempts=3, on_failure="continue")
        async with engine(dsn, planner=_guarded(step)) as env:
            run_id = await env.layer.start(start())
            await _attempt(env, Outcome.UNKNOWN_OUTCOME)
            await _refuse(env, run_id, NOT_SENT_MAX)
            assert (await env.layer.run(run_id)).steps[0].status == "failed"

    run(body())
