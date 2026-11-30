"""Person runs after a restore (FL-43; SA-11 and FLO-50-A1 in the wording of
Ä-22; ISB-P05; ADR 0160).

Delegations from a restore point are invalid: every unfinished person run
halts with ``identity_revoked``. Unlike a revocation, a new grant by the
person releases it, and the run can be decided and ends. Service-account
runs go on. Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from typing import Any

import pytest
from engine_support import as_person, dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import InvalidTransitionError, ReviewDecision, StepPlan
from papaia_flow_engine.retry import Outcome

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
BEN = "6a1d2f3b-2222-4333-8444-a55566667777"


async def _person(env: Any, person: str, *steps: StepPlan) -> int:
    run_id: int = await env.layer.enqueue(plan(*(steps or (StepPlan("a"), StepPlan("b")))))
    await as_person(env.pool, run_id, person)
    return run_id


async def _finish(env: Any, run_id: int) -> None:
    """Claim and complete every step until the run ends."""
    for _ in range(10):
        view = await env.layer.run(run_id)
        if view.finished:
            return
        if view.state == "waiting":
            # The timer of the step: due now.
            await env.make_due(run_id)
            await env.layer.wake_due()
            continue
        for claim in [c for c in await env.layer.claim("w", 5) if c.run_id == run_id]:
            await env.layer.mark(claim)
            await env.layer.report(claim, Outcome.OK)
    raise AssertionError(f"run {run_id} did not end")


def test_a_restore_halts_person_runs_and_a_new_grant_releases_them(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waiting = await _person(
                env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            assert await env.layer.claim("w", 1) == []  # the wait begins
            assert (await env.layer.run(waiting)).state == "waiting"
            other = await _person(env, BEN)
            service = await env.layer.enqueue(plan(StepPlan("a"), StepPlan("b")))

            halted = await env.layer.hold_after_restore()

            assert halted == {ANNA: [waiting], BEN: [other]}
            view = await env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert await env.layer.identity_revoked(waiting) is True
            # Ben's queued run keeps its state and is not assigned; the
            # service-account run goes on.
            assert (await env.layer.run(other)).state == "queued"
            claims = await env.layer.claim("w", 5)
            assert {c.run_id for c in claims} == {service}
            for claim in claims:
                await env.layer.mark(claim)
                await env.layer.report(claim, Outcome.OK)
            assert await env.layer.identity_revoked(service) is False
            await _finish(env, service)
            assert (await env.layer.run(service)).state == "succeeded"
            # A second run of the step halts nothing more.
            assert await env.layer.hold_after_restore() == {}
            # Nothing but a new grant releases the run.
            await env.layer.set_kill_switch("folder:f", True)
            await env.layer.set_kill_switch("folder:f", False)
            assert (await env.layer.run(waiting)).state == "paused"

            assert await env.layer.release_after_restore(ANNA) == [waiting]

            view = await env.layer.run(waiting)
            assert (view.state, view.error_class) == ("running", None)
            assert await env.layer.identity_revoked(waiting) is False
            await _finish(env, waiting)
            assert (await env.layer.run(waiting)).state == "succeeded"
            # Ben has not granted again: his run still waits.
            assert (await env.layer.run(other)).state == "queued"
            assert await env.layer.identity_revoked(other) is True
            assert await env.layer.release_after_restore(ANNA) == []

    run(body())


def test_a_revocation_after_the_restore_is_final(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waiting = await _person(
                env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await env.layer.claim("w", 1)
            await env.layer.hold_after_restore()
            # Anna is locked before she grants again (FL-17).
            assert await env.layer.revoke_identity(ANNA) == [waiting]

            assert await env.layer.release_after_restore(ANNA) == []
            view = await env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            with pytest.raises(InvalidTransitionError):
                await env.layer.reauthenticated(waiting)

    run(body())


def test_a_run_revoked_before_the_restore_stays_halted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waiting = await _person(
                env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await env.layer.claim("w", 1)
            assert await env.layer.revoke_identity(ANNA) == [waiting]

            assert await env.layer.hold_after_restore() == {}
            assert await env.layer.release_after_restore(ANNA) == []
            assert (await env.layer.run(waiting)).state == "paused"

    run(body())


def test_a_released_run_under_a_kill_switch_waits_for_the_switch(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waiting = await _person(
                env, ANNA, StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write")
            )
            await env.layer.claim("w", 1)
            await env.layer.hold_after_restore()
            await env.layer.set_kill_switch("folder:f", True)

            assert await env.layer.release_after_restore(ANNA) == [waiting]
            assert (await env.layer.run(waiting)).state == "paused"

            await env.layer.set_kill_switch("folder:f", False)
            assert (await env.layer.run(waiting)).state == "running"

    run(body())


@pytest.mark.parametrize("decision", [ReviewDecision.OCCURRED, ReviewDecision.NOT_OCCURRED])
def test_a_run_in_review_at_the_restore_halts_at_its_next_step_until_a_new_grant(
    dsn: str,  # noqa: F811
    decision: ReviewDecision,
) -> None:
    """Ä-22 for a run that waits for a review at the restore point: the
    review keeps its question; once resolved, the next step finds the
    delegation ended by the restore and halts with the restore mark, so a
    new grant releases it and the run ends."""

    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _person(env, ANNA, StepPlan("pay"), StepPlan("next"))
            (claim,) = await env.layer.claim("w", 1)
            await env.layer.mark(claim)
            await env.layer.report(claim, Outcome.UNKNOWN_OUTCOME)
            assert (await env.layer.run(run_id)).state == "needs_review"

            await env.layer.hold_after_restore()
            await env.layer.resolve_review(run_id, decision, "ops", "checked at the target")
            assert (await env.layer.run(run_id)).state == "running"
            (claim,) = await env.layer.claim("w", 1)
            await env.layer.hold_revoked(run_id, restore=True)

            view = await env.layer.run(run_id)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert await env.layer.identity_revoked(run_id) is True
            assert await env.layer.release_after_restore(ANNA) == [run_id]
            await _finish(env, run_id)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_a_halt_without_the_restore_mark_is_final(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            first = await _person(env, ANNA)
            await env.layer.claim("w", 1)
            await env.layer.hold_revoked(first)
            assert await env.layer.release_after_restore(ANNA) == []
            # A restore mark from a step is made final by a later revocation.
            second = await _person(env, ANNA)
            await env.layer.claim("w", 1)
            await env.layer.hold_revoked(second, restore=True)
            assert await env.layer.revoke_identity(ANNA) == [second]
            assert await env.layer.release_after_restore(ANNA) == []
            assert (await env.layer.run(second)).state == "paused"

    run(body())


def test_a_subject_is_required(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            with pytest.raises(ValueError, match="subject"):
                await env.layer.release_after_restore("")

    run(body())


def test_the_persons_with_restore_marked_runs_are_listed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            assert await env.layer.restore_held_subjects() == []
            await _person(env, BEN)
            await _person(env, ANNA)
            await env.layer.hold_after_restore()
            assert await env.layer.restore_held_subjects() == sorted([ANNA, BEN])
            await env.layer.release_after_restore(ANNA)
            assert await env.layer.restore_held_subjects() == [BEN]

    run(body())
