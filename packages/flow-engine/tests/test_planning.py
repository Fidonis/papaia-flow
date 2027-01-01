"""Runs planned step by step by a planner (WP5, ADR 0029).

The interpreter is a :class:`Planner`: it is asked for the next steps when the
planned ones are done. Covers ``start``, growing plans, ``on_failure:
continue``, signal outputs and correlated signals (FA-35), concurrency
(FA-04), backoff of the declared retry (FA-04) and the claim payload.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest
from engine_support import DIGEST, Env, dsn, engine, run, sqlstate  # noqa: F401 - fixture

from papaia_flow_engine.interface import (
    Complete,
    ConcurrencyLimitError,
    Extend,
    InvalidTransitionError,
    PlanContext,
    RunStart,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import for_run
from papaia_flow_engine.run_lines import lines

Decide = Callable[[PlanContext], Extend | Complete]


class Scripted:
    """Planner from a function; records every context it was asked with."""

    def __init__(self, decide: Decide) -> None:
        self.decide = decide
        self.seen: list[PlanContext] = []

    async def next(self, context: PlanContext) -> Extend | Complete:
        self.seen.append(context)
        return self.decide(context)


def linear(*ids: str, **kw: Any) -> Decide:
    """Plan the given steps one at a time, then succeed."""

    def decide(ctx: PlanContext) -> Extend | Complete:
        done = len(ctx.steps)
        if done < len(ids):
            return Extend((StepPlan(ids[done], **kw),))
        return Complete("succeeded")

    return decide


def start(**kw: Any) -> RunStart:
    if "identity" not in kw and kw.get("run_mode", "service") in ("service", "caller"):
        # Every run names its identity (FL-14, D-06).
        kw["identity"] = for_run(
            "manual",
            kw.get("run_mode", "service"),
            service_account="svc-flow-test",
            person=kw.get("started_by", ""),
            initiator_sub=kw.get("started_by", ""),
        )
    return RunStart(workflow=kw.pop("workflow", "w"), folder="f", deployment_digest=DIGEST, **kw)


async def _step(env: Env, outcome: Outcome = Outcome.OK, output: Any = None) -> None:
    claims = await env.layer.claim("w1", 1)
    assert len(claims) == 1
    await env.layer.mark(claims[0])
    await env.layer.report(claims[0], outcome, output)


def test_plan_grows_step_by_step_and_sees_outputs(dsn: str) -> None:  # noqa: F811
    planner = Scripted(linear("a", "b", "c"))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            run_id = await env.layer.start(start(input={"id": "e1", "data": {"n": 2}}))
            for n in range(3):
                await _step(env, output={"n": n})
            view = await env.layer.run(run_id)
            assert view.state == "succeeded"
            assert [s.id for s in view.steps] == ["a", "b", "c"]
            assert view.input == {"id": "e1", "data": {"n": 2}}
            last = planner.seen[-1]
            assert view.started_at == last.started_at
            assert [(r.plan.id, r.status, r.output) for r in last.steps] == [
                ("a", "succeeded", {"n": 0}),
                ("b", "succeeded", {"n": 1}),
                ("c", "succeeded", {"n": 2}),
            ]
            assert last.input == {"id": "e1", "data": {"n": 2}}
            assert len({c.started_at for c in planner.seen}) == 1

    run(body())


def test_run_without_steps_completes_at_start(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(lambda ctx: Complete("succeeded"))) as env:
            run_id = await env.layer.start(start())
            view = await env.layer.run(run_id)
            assert (view.state, view.finished, view.steps) == ("succeeded", True, ())
            journal = [(j.source, j.target) for j in await env.layer.journal(run_id)]
            assert journal == [(None, "queued"), ("queued", "running"), ("running", "succeeded")]

    run(body())


def test_planner_failure_compensates_in_reverse_order(dsn: str) -> None:  # noqa: F811
    def decide(ctx: PlanContext) -> Extend | Complete:
        if len(ctx.steps) < 2:
            return Extend((StepPlan(f"s{len(ctx.steps)}", compensation=True),))
        return Complete("failed")

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            run_id = await env.layer.start(start())
            await _step(env)
            await _step(env)
            view = await env.layer.run(run_id)
            assert view.state == "compensating"
            assert view.compensation_pending == ("s0", "s1")
            assert await env.layer.compensating() == [run_id]
            await env.layer.compensation_result(run_id, True)
            await env.layer.compensation_result(run_id, True)
            view = await env.layer.run(run_id)
            assert (view.state, view.compensated) == ("compensated", ("s1", "s0"))
            assert await env.layer.compensating() == []

    run(body())


def test_failure_handed_to_the_planner_with_on_failure_continue(dsn: str) -> None:  # noqa: F811
    planner = Scripted(linear("a", "b", on_failure="continue"))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            run_id = await env.layer.start(start())
            await _step(env, Outcome.PERMANENT, {"message": "no such file"})
            view = await env.layer.run(run_id)
            assert (view.state, view.steps[0].status) == ("running", "failed")
            assert view.steps[0].error == {
                "class": "permanent",
                "detail": {"message": "no such file"},
            }
            record = planner.seen[-1].steps[0]
            assert (record.status, record.error["class"]) == ("failed", "permanent")
            await _step(env)
            assert (await env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_failure_without_continue_ends_the_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a", "b"))) as env:
            run_id = await env.layer.start(start())
            await _step(env, Outcome.PERMANENT)
            assert (await env.layer.run(run_id)).state == "failed"

    run(body())


def test_existing_steps_of_a_plan_are_immutable(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a", "b"))) as env:
            run_id = await env.layer.start(start())
            with sqlstate("FX003"):
                await env.sql(
                    "UPDATE flow_exec.runs SET steps = jsonb_set(steps, '{0,id}', '\"x\"')"
                    " WHERE run_id = $1",
                    run_id,
                )
            with sqlstate("FX003"):
                await env.sql("UPDATE flow_exec.runs SET steps = '[]' WHERE run_id = $1", run_id)

    run(body())


def test_claim_carries_the_step_plan(dsn: str) -> None:  # noqa: F811
    def decide(ctx: PlanContext) -> Extend | Complete:
        if ctx.steps:
            return Complete("succeeded")
        return Extend(
            (StepPlan("send", type="notify@1", config={"text": "hi"}, idempotency_key="k-1"),)
        )

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            await env.layer.start(start())
            (claim,) = await env.layer.claim("w1", 1)
            assert claim.plan is not None
            assert (claim.plan.type, claim.plan.config) == ("notify@1", {"text": "hi"})
            assert claim.idempotency_key == "k-1"

    run(body())


def test_signal_output_reaches_the_planner(dsn: str) -> None:  # noqa: F811
    def decide(ctx: PlanContext) -> Extend | Complete:
        if not ctx.steps:
            return Extend((StepPlan("ok", wait="approval"),))
        return Complete("succeeded", ctx.steps[0].output)

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            run_id = await env.layer.start(start())
            assert await env.layer.claim("w1", 1) == []
            with pytest.raises(InvalidTransitionError):
                await env.layer.signal(run_id, "approval", {"outcome": "x"}, position=1)
            await env.layer.signal(run_id, "approval", {"outcome": "approve"}, position=0)
            view = await env.layer.run(run_id)
            assert (view.state, view.steps[0].output) == ("succeeded", {"outcome": "approve"})
            assert view.output == {"outcome": "approve"}

    run(body())


def test_correlated_signal_wakes_exactly_the_waiting_run(dsn: str) -> None:  # noqa: F811
    # FA-35 / A12: the reply wakes only the run with the same correlation key.
    def waits_for(key: str) -> Decide:
        def decide(ctx: PlanContext) -> Extend | Complete:
            if not ctx.steps:
                return Extend(
                    (
                        StepPlan(
                            "reply", wait="signal", config={"signal": "reply", "correlation": key}
                        ),
                    )
                )
            return Complete("succeeded")

        return decide

    keys = {"c-1": "c-1", "c-2": "c-2"}
    planner = Scripted(lambda ctx: waits_for(keys[ctx.input["key"]])(ctx))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            one = await env.layer.start(start(input={"key": "c-1"}))
            two = await env.layer.start(start(input={"key": "c-2"}))
            await env.layer.claim("w1", 2)
            assert await env.layer.deliver_signal("reply", "c-9", {"x": 1}) == []
            assert await env.layer.deliver_signal("other", "c-1", {"x": 1}) == []
            assert await env.layer.deliver_signal("reply", "c-1", {"x": 1}) == [one]
            assert (await env.layer.run(one)).state == "succeeded"
            assert (await env.layer.run(one)).steps[0].output == {"x": 1}
            view = await env.layer.run(two)
            assert (view.state, view.wait_reason) == ("waiting", "signal")
            assert await env.layer.deliver_signal("reply", "c-1", {"x": 2}) == []

    run(body())


def test_concurrency_reject(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            kw = {"concurrency_key": "k", "concurrency_max": 1, "on_conflict": "reject"}
            await env.layer.start(start(**kw))
            with pytest.raises(ConcurrencyLimitError):
                await env.layer.start(start(**kw))
            await env.layer.start(start(**{**kw, "concurrency_key": "other"}))

    run(body())


def test_concurrency_cancel_oldest(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            kw = {"concurrency_key": "k", "concurrency_max": 1, "on_conflict": "cancel_oldest"}
            first = await env.layer.start(start(**kw))
            second = await env.layer.start(start(**kw))
            assert (await env.layer.run(first)).state == "cancelled"
            assert (await env.layer.run(second)).state == "queued"
            assert "concurrency" in [j.cause for j in await env.layer.journal(first)]

    run(body())


def test_concurrency_queue_admits_the_next_run_when_one_ends(dsn: str) -> None:  # noqa: F811
    planner = Scripted(linear("a"))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            kw = {"concurrency_key": "k", "concurrency_max": 1, "on_conflict": "queue"}
            first = await env.layer.start(start(**kw))
            second = await env.layer.start(start(**kw))
            view = await env.layer.run(second)
            assert (view.state, view.queue_state, view.steps) == ("queued", "held", ())
            await _step(env)  # only the first run is assignable
            assert (await env.layer.run(first)).state == "succeeded"
            view = await env.layer.run(second)
            assert (view.state, view.queue_state, len(view.steps)) == ("queued", "ready", 1)
            await _step(env)
            assert (await env.layer.run(second)).state == "succeeded"

    run(body())


def test_queued_run_waiting_for_admission_can_be_cancelled(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            kw = {"concurrency_key": "k", "concurrency_max": 1}
            await env.layer.start(start(**kw))
            second = await env.layer.start(start(**kw))
            await env.layer.cancel(second)
            assert (await env.layer.run(second)).state == "cancelled"

    run(body())


def test_declared_backoff_is_used(dsn: str) -> None:  # noqa: F811
    plan = linear("a", repeatability="idempotent", backoff="fixed", backoff_initial_s=7.0)

    async def body() -> None:
        async with engine(dsn, planner=Scripted(plan)) as env:
            run_id = await env.layer.start(start())
            await _step(env, Outcome.RETRYABLE)
            seconds = await env.val(
                "SELECT extract(epoch FROM due_at - clock_timestamp())::float8"
                " FROM flow_exec.queue WHERE run_id = $1",
                run_id,
            )
            assert 6.0 < seconds <= 7.0

    run(body())


def test_start_needs_a_planner(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            with pytest.raises(InvalidTransitionError):
                await env.layer.start(start())

    run(body())


def test_start_with_trigger_event_is_idempotent(dsn: str) -> None:  # noqa: F811
    # AR-53, OP-105, WP7: one run per accepted event. A consumer that crashed
    # after starting the run but before marking the event starts it again; the
    # second start returns the same run and has no further effect, not even
    # under cancel_oldest.
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            kw = {"concurrency_key": "k", "on_conflict": "cancel_oldest"}
            first = await env.layer.start(start(trigger_event=17, **kw))
            again = await env.layer.start(start(trigger_event=17, **kw))
            assert again == first
            assert (await env.layer.run(first)).state == "queued"
            assert await env.val("SELECT count(*) FROM flow_exec.runs") == 1
            other = await env.layer.start(start(trigger_event=18, **kw))
            assert other != first
            assert (await env.layer.run(first)).state == "cancelled"
            with pytest.raises(ValueError, match="trigger_event"):
                start(trigger_event=0)

    run(body())


def test_start_with_a_start_key_is_idempotent(dsn: str) -> None:  # noqa: F811
    # FA-33, ADR 0078: flow-control starts the runs of a batch by a key of its
    # own. A start repeated after a crash returns the run started before.
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            first = await env.layer.start(start(start_key="batch:1:0"))
            assert await env.layer.start(start(start_key="batch:1:0")) == first
            assert await env.layer.start(start(start_key="batch:1:1")) != first
            assert await env.val("SELECT count(*) FROM flow_exec.runs") == 2
            with pytest.raises(ValueError, match="start_key"):
                start(start_key="")
            with pytest.raises(ValueError, match="start_key"):
                start(start_key="x" * 201)

    run(body())


class Every:
    """Every run may have a trace of its own."""

    async def starts(self, _con: Any, _start: Any) -> bool:
        return True

    async def goes_on(self, _con: Any, _run_id: int) -> bool:
        return True


def test_a_run_gets_a_trace_of_its_own_only_when_asked(dsn: str) -> None:  # noqa: F811
    # ADR 0237: off without an OTLP endpoint; drawn at the start, or at the
    # first claim of a run created before. The trace of its start stays.
    parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a", "b"))) as env:
            before = await env.layer.start(start(workflow="w1", traceparent=parent))
            assert (await env.layer.run(before)).own_trace is None
            env.layer.own_traces = Every()
            runs = [
                before,
                *[
                    await env.layer.start(start(workflow=w, traceparent=parent))
                    for w in ("w2", "w3")
                ],
            ]
            assert (await env.layer.run(before)).own_trace is None
            claims = {c.run_id: c for c in await env.layer.claim("w1", 5)}
            kept = {n: str((await env.layer.run(n)).own_trace) for n in runs}
            assert len({t.split("-")[1] for t in kept.values()} - {parent.split("-")[1]}) == 3  # noqa: PLR2004
            for run_id, claim in claims.items():
                assert (claim.own_trace, claim.traceparent) == (kept[run_id], parent)
                await env.layer.mark(claim)
                await env.layer.report(claim, Outcome.OK)
            # The next claim, also by another worker, finds the same one.
            assert {c.run_id: c.own_trace for c in await env.layer.claim("w2", 5)} == kept
            with sqlstate("23514"):
                await env.sql("UPDATE flow_exec.runs SET own_trace = 'x' WHERE run_id = $1", before)

    run(body())


def test_the_end_of_a_run_is_told_after_its_commit(dsn: str) -> None:  # noqa: F811
    # ADR 0237: once per run, and never for a transaction that was rolled back.
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            told: list[int] = []
            env.layer.on_finished = told.append
            run_id = await env.layer.start(start())
            assert await env.layer.ending(run_id) is None
            await _step(env)
            assert told == [run_id]
            with pytest.raises(InvalidTransitionError):
                await env.layer.cancel(run_id)
            assert told == [run_id]
            ending = await env.layer.ending(run_id)
            assert ending is not None
            assert (ending.state, ending.failed, ending.budget) == ("succeeded", False, False)
            assert ending.finished_at >= ending.started_at

    run(body())


@pytest.mark.parametrize(
    ("detail", "budget"),
    [({"max_total_tokens": 10, "used": 12}, True), ({"max_rounds": 3}, False)],
)
def test_the_end_tells_a_used_up_budget_from_other_limits(
    dsn: str,  # noqa: F811
    detail: dict[str, int],
    budget: bool,
) -> None:
    error = {"step": "a", "error": {"class": "tools_limit", "detail": detail}}

    async def body() -> None:
        async with engine(dsn, planner=Scripted(lambda _ctx: Complete("failed", error))) as env:
            run_id = await env.layer.start(start())
            ending = await env.layer.ending(run_id)
            assert ending is not None
            assert (ending.failed, ending.error_class, ending.budget) == (
                True,
                "tools_limit",
                budget,
            )

    run(body())


def test_a_run_keeps_the_trace_context_of_its_start(dsn: str) -> None:  # noqa: F811
    # OP-29, ADR 0081: the run carries the traceparent of its start, so that
    # every step continues the same trace up to the provider.
    parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            traced = await env.layer.start(start(traceparent=parent))
            plain = await env.layer.start(start(workflow="w2"))
            assert (await env.layer.run(traced)).traceparent == parent
            assert (await env.layer.run(plain)).traceparent is None
            claims = {c.run_id: c.traceparent for c in await env.layer.claim("w1", 5)}
            assert claims == {traced: parent, plain: None}
            with pytest.raises(ValueError, match="traceparent"):
                start(traceparent="00-xyz")
            with sqlstate("23514"):
                await env.sql(
                    "UPDATE flow_exec.runs SET traceparent = 'x' WHERE run_id = $1", plain
                )

    run(body())


def test_run_records_who_started_it_and_its_mode(dsn: str) -> None:  # noqa: F811
    """M2 (ADR 0042): own runs and the run mode decide rights on run data."""
    planner = Scripted(linear("a"))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            mine = await env.layer.start(start(started_by="P-1001", run_mode="caller"))
            other = await env.layer.start(start(workflow="w2"))
            view = await env.layer.run(mine)
            assert (view.started_by, view.run_mode) == ("P-1001", "caller")
            assert (await env.layer.run(other)).run_mode == "service"
            listed = {r.run_id: (r.started_by, r.run_mode) for r in await env.layer.runs()}
            assert listed == {mine: ("P-1001", "caller"), other: ("", "service")}
            # FLO-28-A1: every run read over the layer names a person or an
            # account, never an empty or collective value (D-06).
            identities = {r.run_id: r.identity for r in await env.layer.runs()}
            assert identities[mine] == view.identity
            assert view.identity == {
                "trigger": "manual",
                "identity_kind": "person",
                "subject": "P-1001",
                "initiator": {"module_azp": "", "sub": "P-1001"},
            }
            served = identities[other]
            assert served is not None
            assert (served["identity_kind"], served["subject"]) == ("service", "svc-flow-test")

    run(body())


def test_unknown_run_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="run mode"):
        start(run_mode="sudo")


def test_waits_list_the_waiting_step_and_its_start(dsn: str) -> None:  # noqa: F811
    # FA-37, ADR 0077: flow-control sets the due time of a wait in working
    # time from the exact start of the wait.
    def decide(ctx: PlanContext) -> Extend | Complete:
        if not ctx.steps:
            return Extend((StepPlan("ok", wait="approval", config={"due": "2bd"}),))
        return Complete("succeeded")

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            run_id = await env.layer.start(start())
            await env.layer.claim("w1", 1)
            (wait,) = await env.layer.waits("approval")
            assert (wait.run_id, wait.position, wait.step_id) == (run_id, 0, "ok")
            assert wait.config == {"due": "2bd"}
            assert (wait.workflow, wait.folder, wait.due_at) == ("w", "f", None)
            assert await env.layer.waits("signal") == []

            due = wait.since + dt.timedelta(seconds=-1)
            assert await env.layer.set_wait_due(run_id, 1, due) is False  # other step
            assert await env.layer.set_wait_due(run_id, 0, due) is True
            (again,) = await env.layer.waits("approval")
            assert again.due_at == due
            assert await env.layer.wake_due() == 1
            assert (await env.layer.run(run_id)).state == "failed"  # ADR 0107
            assert await env.layer.set_wait_due(run_id, 0, due) is False  # no longer waits

    run(body())


def test_an_expired_wait_comes_back_to_the_planner_inside_try(dsn: str) -> None:  # noqa: F811
    seen: list[tuple[str, Any]] = []

    def decide(ctx: PlanContext) -> Extend | Complete:
        if not ctx.steps:
            plan_ = StepPlan("ask", wait="approval", wait_seconds=3600, on_failure="continue")
            return Extend((plan_,))
        seen.append((ctx.steps[0].status, ctx.steps[0].error))
        return Complete("succeeded", {"escalated": True})

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            run_id = await env.layer.start(start())
            await env.layer.claim("w1", 1)
            await env.make_due(run_id)
            assert await env.layer.wake_due() == 1
            view = await env.layer.run(run_id)
            assert (view.state, view.output) == ("succeeded", {"escalated": True})
            ((status, error),) = seen
            assert (status, error["class"]) == ("failed", "timeout")

    run(body())


def test_the_line_of_a_run_is_kept_and_given_out_whole_or_not_at_all(dsn: str) -> None:  # noqa: F811
    # ADR 0240: a run above that is not known (0) or gone leaves no line.
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            top = await env.layer.start(start(workflow="top"))
            low = await env.layer.start(start(workflow="low", above_run=top))
            unknown = await env.layer.start(start(workflow="other", above_run=0))
            gone = await env.layer.start(start(workflow="other", above_run=10**9))
            below_gone = await env.layer.start(start(workflow="other", above_run=gone))
            found = await lines(env.pool, [top, low, unknown, gone, below_gone, 10**9])
            assert {run: [o.workflow for o in (x.own, *x.above)] for run, x in found.items()} == {
                top: ["top"],
                low: ["low", "top"],
            }
            with sqlstate("FX003"):
                await env.sql("UPDATE flow_exec.runs SET above_run = NULL WHERE run_id = $1", low)

    run(body())
