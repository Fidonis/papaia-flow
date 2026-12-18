"""Operator flow on runs: review decisions, abort, kill switch, audit (WP6).

AR-48: three decisions on a forced unclear case, one audit entry each, review
rate per workflow (GW-68). AR-22 / P-10 / T-11: kill switch on three workers;
a step that could not be aborted puts its run into ``needs_review``. T-44
(action part): switches per provider and per capability.
"""

from __future__ import annotations

import pytest
from engine_support import Env, dsn, engine, plan, run, sqlstate  # noqa: F401 - fixture

from papaia_flow_engine.interface import (
    DeferredError,
    HeartbeatStatus,
    ReviewDecision,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome


async def _unclear(env: Env, *steps: StepPlan, workflow: str = "w") -> int:
    """A run whose first step had an unknown outcome: forced needs_review."""
    run_id = await env.layer.enqueue(plan(*steps, workflow=workflow))
    (claim,) = await env.layer.claim("w1", 1)
    await env.layer.mark(claim)
    await env.layer.report(claim, Outcome.UNKNOWN_OUTCOME)
    assert (await env.layer.run(run_id)).state == "needs_review"
    return run_id


@pytest.mark.parametrize(
    ("decision", "state", "position"),
    [
        (ReviewDecision.OCCURRED, "running", 1),
        (ReviewDecision.NOT_OCCURRED, "running", 0),
        (ReviewDecision.CANCEL, "cancelled", 0),
    ],
)
def test_each_review_decision_writes_one_audit_entry(
    dsn: str,  # noqa: F811
    decision: ReviewDecision,
    state: str,
    position: int,
) -> None:
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _unclear(env, StepPlan("a"), StepPlan("b"))
            await env.layer.resolve_review(
                run_id, decision, actor="ops-anna", reason="checked the target system"
            )
            view = await env.layer.run(run_id)
            assert (view.state, view.position) == (state, position)
            (entry,) = await env.layer.audit(run_id)
            assert (entry.action, entry.actor, entry.reason) == (
                f"review_{decision.value}",
                "ops-anna",
                "checked the target system",
            )
            assert entry.detail == {"step": "a", "position": 0}
            causes = [j.cause for j in await env.layer.journal(run_id)]
            assert f"review_{decision.value}" in causes

    run(body())


@pytest.mark.parametrize(("actor", "reason"), [(None, "x"), ("ops", None), ("", "x"), ("ops", "")])
def test_review_needs_actor_and_reason(dsn: str, actor: str | None, reason: str | None) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _unclear(env, StepPlan("a"))
            with pytest.raises(ValueError, match="actor and a reason"):
                await env.layer.resolve_review(run_id, ReviewDecision.OCCURRED, actor, reason)
            assert (await env.layer.run(run_id)).state == "needs_review"
            assert await env.layer.audit(run_id) == []

    run(body())


def test_audit_is_append_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await _unclear(env, StepPlan("a"))
            await env.layer.resolve_review(run_id, ReviewDecision.CANCEL, "ops", "duplicate")
            with sqlstate("FX005"):
                await env.sql("UPDATE flow_exec.audit SET reason = 'changed'")
            with sqlstate("FX005"):
                await env.sql("DELETE FROM flow_exec.audit")

    run(body())


def test_operator_abort_and_kill_switch_are_audited(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a")))
            await env.layer.cancel(run_id, actor="ops", reason="customer withdrew")
            await env.layer.set_kill_switch("provider:mail", True, "outage", actor="ops")
            assert await env.layer.kill_switches() == ["provider:mail"]
            await env.layer.set_kill_switch("provider:mail", False, "resolved", actor="ops")
            rows = [(a.action, a.run_id, a.scope, a.reason) for a in await env.layer.audit()]
            assert rows == [
                ("cancel", run_id, None, "customer withdrew"),
                ("kill_on", None, "provider:mail", "outage"),
                ("kill_off", None, "provider:mail", "resolved"),
            ]
            second = await env.layer.enqueue(plan(StepPlan("a")))
            with pytest.raises(ValueError):
                await env.layer.cancel(second, actor="ops")
            assert (await env.layer.run(second)).state == "queued"

    run(body())


def test_review_rate_per_workflow_and_alert(dsn: str) -> None:  # noqa: F811
    # GW-68: alert above 1 % of the runs in 24 h, from 5 cases on.
    async def body() -> None:
        async with engine(dsn) as env:
            for _ in range(5):
                await _unclear(env, StepPlan("a"), workflow="often")
            for _ in range(4):
                await _unclear(env, StepPlan("a"), workflow="rare")
            await env.layer.enqueue(plan(StepPlan("a"), workflow="often"))
            metrics = await env.layer.metrics()
            rates = {r.workflow: (r.runs, r.reviews) for r in metrics.review_rates}
            assert rates == {"often": (6, 5), "rare": (4, 4)}
            assert "review_rate:often" in metrics.alerts
            assert "review_rate:rare" not in metrics.alerts  # fewer than 5 cases

    run(body())


def test_review_rate_per_provider_and_alert(dsn: str) -> None:  # noqa: F811
    # GW-68 per provider (spec change 20): share of the runs that called the
    # provider and went to needs_review because of one of its steps. A step
    # resolved by an operator still counts; steps never attempted do not.
    async def body() -> None:
        async with engine(dsn) as env:
            for _ in range(5):
                await _unclear(env, StepPlan("a", provider="shaky"))
            for _ in range(3):
                await _unclear(env, StepPlan("a", provider="steady"))
            ok = await env.layer.enqueue(plan(StepPlan("a", provider="steady")))
            (claim,) = await env.layer.claim("w1", 1)
            await env.layer.mark(claim)
            await env.layer.report(claim, Outcome.OK)
            assert (await env.layer.run(ok)).state == "succeeded"
            # A resolved review still counts for the provider.
            first = await _unclear(env, StepPlan("a", provider="shaky"))
            await env.layer.resolve_review(first, ReviewDecision.OCCURRED, "ops", "checked")
            # Planned but never attempted: not a run that called the provider.
            await env.layer.enqueue(plan(StepPlan("a", provider="idle")))
            metrics = await env.layer.metrics()
            rates = {r.provider: (r.runs, r.reviews) for r in metrics.provider_review_rates}
            assert rates == {"shaky": (6, 6), "steady": (4, 3)}
            assert "review_rate_provider:shaky" in metrics.alerts
            assert "review_rate_provider:steady" not in metrics.alerts  # fewer than 5 cases

    run(body())


def test_kill_switch_on_three_workers(dsn: str) -> None:  # noqa: F811
    """T-11 / P-10: no new step starts; running steps get the abort signal.

    Worker 1 has claimed but not called: the attempt mark is refused.
    Worker 2 runs a repeatable call and aborts it: the step is repeated later.
    Worker 3 runs a call that cannot be aborted and has possible external
    effect: it completes and its run goes to ``needs_review``.
    """

    async def body() -> None:
        async with engine(dsn) as env:
            layer = env.layer
            one = await layer.enqueue(plan(StepPlan("a", provider="erp"), folder="f1"))
            two = await layer.enqueue(
                plan(StepPlan("a", provider="erp", repeatability="idempotent"), folder="f2")
            )
            three = await layer.enqueue(plan(StepPlan("a", provider="erp"), folder="f3"))
            claims = {}
            for worker in ("w1", "w2", "w3"):
                (claim,) = await layer.claim(worker, 1)
                claims[claim.run_id] = claim
            await layer.mark(claims[two])
            await layer.mark(claims[three])

            assert await layer.set_kill_switch("provider:erp", True, "wrong data", "ops") == 3
            for claim in claims.values():
                assert await layer.heartbeat(claim) is HeartbeatStatus.ABORT
            with pytest.raises(DeferredError):
                await layer.mark(claims[one])
            await layer.report(claims[two], Outcome.RETRYABLE)  # aborted call
            await layer.report(claims[three], Outcome.OK)  # ran to its end
            assert await layer.claim("w4", 3) == []

            states = {r: (await layer.run(r)).state for r in (one, two, three)}
            assert states == {one: "paused", two: "paused", three: "needs_review"}
            journal = [(j.source, j.target, j.cause) for j in await layer.journal(three)]
            assert journal[-1] == ("paused", "needs_review", "kill_switch")

            assert await layer.set_kill_switch("provider:erp", False, "fixed", "ops") == 2
            await layer.mark(claims[one])
            await layer.report(claims[one], Outcome.OK)
            (again,) = await layer.claim("w4", 1)
            assert again.run_id == two
            await layer.mark(again)
            await layer.report(again, Outcome.OK)
            await layer.resolve_review(three, ReviewDecision.OCCURRED, "ops", "booked once")
            assert {(await layer.run(r)).state for r in (one, two, three)} == {"succeeded"}

    run(body())


def test_kill_switch_scopes_provider_and_capability(dsn: str) -> None:  # noqa: F811
    # T-44 (action part): only steps of the switched provider or capability stop.
    async def body() -> None:
        async with engine(dsn) as env:
            layer = env.layer
            mail = await layer.enqueue(plan(StepPlan("a", provider="mail"), folder="f1"))
            send = await layer.enqueue(
                plan(StepPlan("a", provider="erp", capability="send"), folder="f2")
            )
            other = await layer.enqueue(
                plan(StepPlan("a", provider="erp", capability="read"), folder="f3")
            )
            await layer.set_kill_switch("provider:mail", True, "revoked", "ops")
            await layer.set_kill_switch("capability:send", True, "review", "ops")
            claims = await layer.claim("w1", 3)
            assert [c.run_id for c in claims] == [other]
            await layer.set_kill_switch("provider:mail", False, "ok", "ops")
            assert [c.run_id for c in await layer.claim("w1", 3)] == [mail]
            assert (await layer.run(send)).queue_state == "ready"

    run(body())


def test_runs_are_listed_newest_first_with_filters_and_paging(dsn: str) -> None:  # noqa: F811
    async def go() -> None:
        async with engine(dsn) as env:
            first = await env.layer.enqueue(plan(StepPlan("a"), workflow="w"))
            second = await env.layer.enqueue(plan(StepPlan("a"), workflow="v"))
            third = await env.layer.enqueue(plan(StepPlan("a"), workflow="w"))
            await env.layer.cancel(third)
            assert [r.run_id for r in await env.layer.runs()] == [third, second, first]
            assert [r.run_id for r in await env.layer.runs(workflow="w")] == [third, first]
            listed = await env.layer.runs(state="cancelled")
            assert [(r.run_id, r.finished) for r in listed] == [(third, True)]
            # The end of a run for its duration in the list (#66); a queued run
            # has none and stands at no step it waits at.
            assert listed[0].finished_at is not None
            assert listed[0].finished_at >= listed[0].started_at
            queued = (await env.layer.runs(workflow="v"))[0]
            assert (queued.finished_at, queued.at_step) == (None, None)
            assert [r.run_id for r in await env.layer.runs(before=second)] == [first]
            assert len(await env.layer.runs(limit=1)) == 1

    run(go())
