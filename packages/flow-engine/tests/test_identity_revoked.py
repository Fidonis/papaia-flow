"""A revoked person stops the runs that act as them (FL-15, FL-17, D-09;
PLT-17-A2, PLT-58-A4/A5, FLO-29-A4).

The run halts with error class ``identity_revoked`` and nothing releases it
again, also not when the person is active again. Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

from typing import Any

import pytest
from engine_support import as_person, dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import InvalidTransitionError, ReviewDecision, StepPlan
from papaia_flow_engine.retry import Outcome

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
BEN = "6a1d2f3b-2222-4333-8444-a55566667777"


async def _as_person(env: Any, run_id: int, person: str) -> None:
    await as_person(env.pool, run_id, person)


def test_revocation_halts_a_waiting_run_and_reactivation_does_not_revive(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            waiting = await env.layer.enqueue(
                plan(StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write"))
            )
            other = await env.layer.enqueue(
                plan(StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write"))
            )
            await _as_person(env, waiting, ANNA)
            await _as_person(env, other, BEN)
            await env.layer.claim("w", 2)
            assert (await env.layer.run(waiting)).state == "waiting"

            halted = await env.layer.revoke_identity(ANNA)

            assert halted == [waiting]
            view = await env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            assert (await env.layer.run(other)).state == "waiting"
            # Nothing releases it: not the timer, not a kill switch, not an
            # approval round, not a re-authentication.
            await env.make_due(waiting)
            await env.layer.wake_due()
            await env.layer.set_kill_switch("folder:f", True)
            await env.layer.set_kill_switch("folder:f", False)
            await env.layer.release_unapproved()
            with pytest.raises(InvalidTransitionError):
                await env.layer.reauthenticated(waiting)
            assert (await env.layer.run(waiting)).state == "paused"
            assert await env.layer.identity_revoked(waiting) is True
            assert await env.layer.identity_revoked(other) is False
            # A second revocation changes nothing.
            assert await env.layer.revoke_identity(ANNA) == []

    run(body())


def test_runs_in_other_states_end_and_service_runs_are_untouched(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            reauth = await env.layer.enqueue(plan(StepPlan("a")))
            service = await env.layer.enqueue(plan(StepPlan("a")))
            await _as_person(env, reauth, ANNA)
            await env.layer.claim("w", 2)
            await env.layer.token_expired(reauth, keep_lease=False)
            queued = await env.layer.enqueue(plan(StepPlan("a")))
            await _as_person(env, queued, ANNA)
            assert (await env.layer.run(queued)).state == "queued"

            halted = await env.layer.revoke_identity(ANNA)

            assert sorted(halted) == sorted([queued, reauth])
            for run_id in (queued, reauth):
                view = await env.layer.run(run_id)
                assert (view.state, view.error_class, view.finished) == (
                    "cancelled",
                    "identity_revoked",
                    True,
                )
            assert (await env.layer.run(service)).state == "running"

    run(body())


def test_one_run_halts_at_its_step_when_its_delegation_is_gone(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a"), StepPlan("b")))
            await _as_person(env, run_id, ANNA)
            await env.layer.claim("w", 1)

            await env.layer.hold_revoked(run_id)

            view = await env.layer.run(run_id)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            # The claim was never handed out: no attempt was counted.
            assert view.steps[0].status == "pending"
            assert await env.marks(run_id) == 0

    run(body())


@pytest.mark.parametrize(
    ("decision", "position"),
    [(ReviewDecision.OCCURRED, 1), (ReviewDecision.NOT_OCCURRED, 0)],
)
def test_a_review_decision_does_not_release_a_revoked_run(
    dsn: str,  # noqa: F811
    decision: ReviewDecision,
    position: int,
) -> None:
    """Revocation during a marked call: the call ends, the run goes to
    review, and whatever the operator decides, no further step runs as the
    revoked person (PLT-17-A2)."""

    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("write"), StepPlan("next")))
            await _as_person(env, run_id, ANNA)
            (claim,) = await env.layer.claim("w", 1)
            await env.layer.mark(claim)
            assert await env.layer.revoke_identity(ANNA) == [run_id]
            await env.layer.report(claim, Outcome.OK)
            assert (await env.layer.run(run_id)).state == "needs_review"

            await env.layer.resolve_review(run_id, decision, "ops", "checked at the target")

            view = await env.layer.run(run_id)
            assert (view.state, view.error_class, view.finished) == (
                "cancelled",
                "identity_revoked",
                True,
            )
            assert view.position == position
            targets = [j.target for j in await env.layer.journal(run_id)]
            assert targets[targets.index("needs_review") :] == ["needs_review", "cancelled"]
            assert await env.layer.claim("w", 5) == []

    run(body())


def test_claim_never_hands_out_a_step_of_a_revoked_run(dsn: str) -> None:  # noqa: F811
    """Backstop: even a queue row that is ready again yields no claim."""

    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a"), StepPlan("b")))
            await _as_person(env, run_id, ANNA)
            await env.layer.claim("w", 1)
            await env.layer.hold_revoked(run_id)
            await env.sql(
                "UPDATE flow_exec.queue SET state = 'ready', due_at = clock_timestamp(),"
                " lease_until = NULL, fence = NULL, worker = NULL WHERE run_id = $1",
                run_id,
            )

            assert await env.layer.claim("w", 5) == []

    run(body())
