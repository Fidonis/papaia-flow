"""Recovery in the execution layer (AR-30, ADR 0116).

A run that continues a finished run at its first failed step, the key of a
run that is unique while it lives, the first of several signals, the run
search, the watchdog flags and the list of failures for the handler round.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from engine_support import DIGEST, OTHER_DIGEST, Env, dsn, engine, run  # noqa: F401 - fixture
from test_planning import Scripted, start

from papaia_flow_engine.interface import (
    Complete,
    Extend,
    PlanContext,
    ResumeRefusedError,
    ReviewDecision,
    RunStart,
    StepPlan,
)
from papaia_flow_engine.retry import Outcome
from papaia_flow_engine.run_identity import for_run


def by_record(*plans: StepPlan) -> Scripted:
    """Planner that replays by step id, as the interpreter does: the first
    step without a record is next; a failed record fails the run."""

    def decide(ctx: PlanContext) -> Extend | Complete:
        records = {r.plan.id: r for r in ctx.steps}
        for plan in plans:
            record = records.get(plan.id)
            if record is None:
                return Extend((plan,))
            if record.status != "succeeded":
                return Complete("failed", {"step": plan.id, "error": record.error})
        return Complete("succeeded")

    return Scripted(decide)


async def step(env: Env, outcome: Outcome = Outcome.OK, output: Any = None) -> Any:
    (claim,) = await env.layer.claim("w1", 1)
    await env.layer.mark(claim)
    await env.layer.report(claim, outcome, output)
    return claim


async def failed_at_c(env: Env) -> int:
    run_id = await env.layer.start(start(input={"id": "e1"}))
    await step(env, output={"n": 1})
    await step(env, output={"n": 2})
    await step(env, Outcome.PERMANENT, {"code": "FLOW-TEST-E7", "message": "no"})
    return run_id


ABC = (StepPlan("a"), StepPlan("b"), StepPlan("c"))


def test_resume_replays_succeeded_steps_and_runs_the_failed_one_again(dsn: str) -> None:  # noqa: F811
    planner = by_record(*ABC)

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            first = await failed_at_c(env)
            view = await env.layer.run(first)
            assert (view.state, view.failed_step, view.error_class) == ("failed", "c", "permanent")
            assert view.error_code == "FLOW-TEST-E7"
            second = await env.layer.resume(first, started_by="P-1")
            assert second != first
            assert await env.layer.resume(first, started_by="P-1") == second  # idempotent
            view = await env.layer.run(second)
            assert (view.retry_of, view.origin_run, view.started_by) == (first, first, "P-1")
            # FL-14: the continued service run keeps its account; the person
            # who continued it is the initiator, not the identity.
            assert view.identity == {
                "trigger": "manual",
                "identity_kind": "service",
                "subject": "svc-flow-test",
                "initiator": {"module_azp": "", "sub": "P-1"},
            }
            assert [(s.id, s.status, s.output, s.attempts) for s in view.steps] == [
                ("a", "succeeded", {"n": 1}, 0),
                ("b", "succeeded", {"n": 2}, 0),
                ("c", "pending", None, 0),
            ]
            # The planner sees the start time of the first attempt (replay).
            assert planner.seen[-1].started_at == planner.seen[0].started_at
            (claim,) = await env.layer.claim("w1", 1)
            assert claim.step_id == "c"
            assert claim.idempotency_key == f"{first}:c:0"
            await env.layer.mark(claim)
            await env.layer.report(claim, Outcome.PERMANENT, None)
            # A second resume continues the chain with the key of the first attempt.
            third = await env.layer.resume(second)
            view = await env.layer.run(third)
            assert (view.retry_of, view.origin_run) == (second, first)
            claim = await step(env)
            assert claim.idempotency_key == f"{first}:c:0"
            assert (await env.layer.run(third)).state == "succeeded"
            assert await env.marks(third) == 1

    run(body())


def test_resume_keeps_every_succeeded_step_and_drops_the_others(dsn: str) -> None:  # noqa: F811
    """Two of five steps failed with ``continue``: only they run again."""
    plans = tuple(StepPlan(f"each[{i}]/send", on_failure="continue") for i in range(5))

    def decide(ctx: PlanContext) -> Extend | Complete:
        records = {r.plan.id: r for r in ctx.steps}
        for plan in plans:
            if plan.id not in records:
                return Extend((plan,))
        bad = [p.id for p in plans if records[p.id].status != "succeeded"]
        return Complete("failed", {"step": bad[0]}) if bad else Complete("succeeded")

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            first = await env.layer.start(start())
            for i in range(5):
                await step(env, Outcome.PERMANENT if i in (1, 3) else Outcome.OK, {"i": i})
            assert (await env.layer.run(first)).state == "failed"
            second = await env.layer.resume(first)
            ran = [(await step(env, output={"again": True})).step_id for _ in range(2)]
            assert ran == ["each[1]/send", "each[3]/send"]
            view = await env.layer.run(second)
            assert view.state == "succeeded"
            assert {s.id: s.output for s in view.steps}["each[2]/send"] == {"i": 2}

    run(body())


def test_resume_refuses_what_cannot_be_continued_soundly(dsn: str) -> None:  # noqa: F811
    async def refused(env: Env, run_id: int) -> str:
        with pytest.raises(ResumeRefusedError) as caught:
            await env.layer.resume(run_id)
        return caught.value.reason

    async def body() -> None:
        async with engine(dsn, planner=by_record(*ABC)) as env:
            running = await env.layer.start(start())
            assert await refused(env, running) == "state"
            await env.layer.cancel(running)
            first = await failed_at_c(env)
            await env.layer.restrict_run(first, True, actor="dpo", reason="Art. 18")
            assert await refused(env, first) == "restricted"
            await env.layer.restrict_run(first, False, actor="dpo", reason="lifted")
            await env.layer.erase_run(first, actor="dpo", reason="Art. 17")
            assert await refused(env, first) == "erased"
        # A call whose outcome is unknown may have had its effect.
        async with engine(dsn, planner=by_record(*ABC)) as env:
            unclear = await env.layer.start(start())
            await step(env, Outcome.UNKNOWN_OUTCOME)
            await env.layer.resolve_review(unclear, ReviewDecision.CANCEL, "op", "stop")
            assert await refused(env, unclear) == "unclear_call"
        # Compensation undid the steps that succeeded.
        comp = (StepPlan("a", compensation=True), StepPlan("b"))
        async with engine(dsn, planner=by_record(*comp)) as env:
            undone = await env.layer.start(start())
            await step(env)
            await step(env, Outcome.PERMANENT)
            await env.layer.compensation_result(undone, True)
            assert (await env.layer.run(undone)).state == "compensated"
            assert await refused(env, undone) == "compensated"
        # A run of its own behind the failed step (subflow, batch).
        child = (StepPlan("sub/start", type="subflow@1"), StepPlan("b"))
        async with engine(dsn, planner=by_record(*child)) as env:
            parent = await env.layer.start(start())
            await step(env, Outcome.PERMANENT)
            assert await refused(env, parent) == "run_of_runs"

        # The kept records alone reproduce the failure: nothing would run.
        def ends(ctx: PlanContext) -> Extend | Complete:
            return Complete("failed") if ctx.steps else Extend((StepPlan("a"),))

        async with engine(dsn, planner=Scripted(ends)) as env:
            same = await env.layer.start(start())
            await step(env)
            assert (await env.layer.run(same)).state == "failed"
            assert await refused(env, same) == "nothing_to_run"
            assert await env.val("SELECT count(*) FROM flow_exec.runs") == 1

    run(body())


def test_live_key_admits_one_unfinished_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=by_record(StepPlan("a"))) as env:
            first = await env.layer.start(start(live_key="signal:w:paid:42"))
            assert await env.layer.start(start(live_key="signal:w:paid:42")) == first
            other = await env.layer.start(start(live_key="signal:w:paid:43"))
            assert other != first
            await step(env)
            assert (await env.layer.run(first)).state == "succeeded"
            again = await env.layer.start(start(live_key="signal:w:paid:42"))
            assert again not in {first, other}

    run(body())


def test_a_continued_run_holds_the_live_key_of_its_origin(dsn: str) -> None:  # noqa: F811
    """A trigger that signals or starts finds the continued run before it
    reaches its wait, as it found the first attempt (ADR 0116)."""

    async def body() -> None:
        async with engine(dsn, planner=by_record(*ABC)) as env:
            first = await env.layer.start(start(input={"id": "e1"}, live_key="pay:paid:k-1"))
            await step(env, output={"n": 1})
            await step(env, Outcome.PERMANENT, {"code": "E-7"})
            second = await env.layer.resume(first)
            # The next event of the correlation finds the continued run.
            event = start(input={"id": "e2"}, live_key="pay:paid:k-1")
            assert await env.layer.start(event) == second
            await step(env, Outcome.PERMANENT, {"code": "E-7"})
            # The key is free again; a run started for it now holds it, and
            # a second unfinished run of the correlation is refused.
            other = await env.layer.start(event)
            assert other not in (first, second)
            with pytest.raises(ResumeRefusedError) as refused:
                await env.layer.resume(second)
            assert (refused.value.reason, refused.value.detail) == ("live_run", str(other))
            await env.layer.cancel(other, actor="op", reason="test")
            third = await env.layer.resume(second)
            assert await env.layer.start(event) == third

    run(body())


def test_the_first_of_several_signals_wins_and_is_named(dsn: str) -> None:  # noqa: F811
    choice = StepPlan(
        "choice",
        wait="signal",
        wait_seconds=60,
        repeatability="safe",
        config={"signals": ["paid", "cancelled"], "correlation": "42"},
    )
    single = StepPlan(
        "one", wait="signal", repeatability="safe", config={"signal": "paid", "correlation": "42"}
    )

    async def body() -> None:
        async with engine(dsn, planner=by_record(choice, single)) as env:
            run_id = await env.layer.start(start())
            assert await env.layer.claim("w1", 1) == []
            assert await env.layer.deliver_signal("shipped", "42", {}) == []
            assert await env.layer.deliver_signal("cancelled", "42", {"by": "x"}) == [run_id]
            # The other signal of the choice is no longer awaited by that step.
            assert await env.layer.claim("w1", 1) == []
            view = await env.layer.run(run_id)
            assert view.steps[0].output == {"signal": "cancelled", "payload": {"by": "x"}}
            assert view.position == 1
            assert await env.layer.deliver_signal("paid", "42", {"n": 1}) == [run_id]
            view = await env.layer.run(run_id)
            assert view.steps[1].output == {"n": 1}  # a single signal keeps its output
            assert view.state == "succeeded"

    run(body())


def test_choice_without_a_signal_fails_at_its_deadline(dsn: str) -> None:  # noqa: F811
    choice = StepPlan(
        "choice",
        wait="signal",
        wait_seconds=60,
        repeatability="safe",
        config={"signals": ["paid", "cancelled"], "correlation": "42"},
    )

    async def body() -> None:
        async with engine(dsn, planner=by_record(choice)) as env:
            run_id = await env.layer.start(start())
            assert await env.layer.claim("w1", 1) == []
            await env.make_due(run_id)
            await env.layer.wake_due()
            view = await env.layer.run(run_id)
            assert (view.state, view.error_class, view.failed_step) == (
                "failed",
                "timeout",
                "choice",
            )

    run(body())


def test_runs_are_found_by_key_error_class_digest_folder_and_time(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=by_record(*ABC)) as env:
            failed = await failed_at_c(env)
            keyed = await env.layer.start(
                start(start_key="order-7", concurrency_key="w:cust-1", workflow="w")
            )
            live = await env.layer.start(start(live_key="signal:w:paid:42"))
            other = await env.layer.start(
                RunStart(
                    workflow="x",
                    folder="g/h",
                    deployment_digest=OTHER_DIGEST,
                    identity=for_run("manual", "service", service_account="svc-flow-test"),
                )
            )

            async def ids(**kw: Any) -> list[int]:
                return [r.run_id for r in await env.layer.runs(**kw)]

            assert await ids(error_class="permanent") == [failed]
            (summary,) = await env.layer.runs(error_class="permanent")
            assert (summary.failed_step, summary.error_class) == ("c", "permanent")
            assert await ids(key="order-7") == [keyed]
            assert await ids(key="cust-1") == [keyed]
            assert await ids(key="42") == [live]
            assert await ids(digest=OTHER_DIGEST) == [other]
            assert await ids(folder="g") == [other]
            assert await ids(folder="f") == [live, keyed, failed]
            assert await ids(digest=DIGEST, state="failed") == [failed]
            now = dt.datetime.now(dt.UTC)
            assert await ids(until=now - dt.timedelta(hours=1)) == []
            assert len(await ids(since=now - dt.timedelta(hours=1), until=now)) == 4
            resumed = await env.layer.resume(failed)
            assert await ids(retry_of=failed) == [resumed]

    run(body())


def test_watchdog_flags_overdue_waits_long_waits_and_old_queue_entries(dsn: str) -> None:  # noqa: F811
    timer = StepPlan("t", wait="timer", wait_seconds=3600, repeatability="safe")
    signal = StepPlan(
        "s", wait="signal", repeatability="safe", config={"signal": "x", "correlation": "1"}
    )

    async def body() -> None:
        async def flags(env: Env) -> list[Any]:
            return await env.layer.flag_stuck(
                overdue_s=60.0, long_wait_s={"signal": 3600.0}, queue_age_s=300.0
            )

        async with engine(dsn, planner=by_record(timer)) as env:
            late = await env.layer.start(start())
            assert await env.layer.claim("w1", 1) == []
            assert await flags(env) == []
            await env.sql(
                "UPDATE flow_exec.queue SET due_at = clock_timestamp() - interval '2 minutes'"
            )
            (flag,) = await flags(env)
            assert (flag.run_id, flag.reason, flag.workflow) == (late, "wait_overdue", "w")
            assert await flags(env) == []  # flagged once
            assert [r.run_id for r in await env.layer.runs(stuck=True)] == [late]
            assert (await env.layer.run(late)).stuck_reason == "wait_overdue"
            await env.layer.wake_due()  # the wait ends: the flag goes with it
            assert await env.layer.runs(stuck=True) == []
        async with engine(dsn, planner=by_record(signal, StepPlan("a"))) as env:
            waiting = await env.layer.start(start())
            assert await env.layer.claim("w1", 1) == []
            await env.sql(
                "UPDATE flow_exec.journal SET at = at - interval '2 hours' WHERE target = 'waiting'"
            )
            (flag,) = await flags(env)
            assert (flag.run_id, flag.reason) == (waiting, "wait_long")
            assert await env.layer.deliver_signal("x", "1") == [waiting]
            assert await flags(env) == []
            assert (await env.layer.run(waiting)).stuck_reason is None
            await env.sql(
                "UPDATE flow_exec.queue SET due_at = clock_timestamp() - interval '10 minutes'"
            )
            (flag,) = await flags(env)
            assert (flag.run_id, flag.reason) == (waiting, "queue_age")
            assert (await env.layer.stuck_counts()) == {"queue_age": 1}

    run(body())


def test_failures_are_listed_once_for_the_handler_round(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=by_record(*ABC)) as env:
            failed = await failed_at_c(env)
            cancelled = await env.layer.start(start())
            await env.layer.cancel(cancelled, actor="P-1", reason="stop")
            late = await env.layer.start(start(started_by="P-2"))
            assert len(await env.layer.claim("w1", 1)) == 1
            await env.layer.time_out(late)
            rows = await env.layer.failures()
            assert [(f.run_id, f.state, f.error_class, f.failed_step) for f in rows] == [
                (failed, "failed", "permanent", "c"),
                (late, "timed_out", "run_timeout", "a"),
            ]
            assert rows[1].started_by == "P-2"
            assert rows[0].error_code == "FLOW-TEST-E7"
            assert await env.layer.notice_failure(failed, "started", handler="h", handler_run=9)
            assert not await env.layer.notice_failure(failed, "started", handler="h")
            assert [f.run_id for f in await env.layer.failures()] == [late]
            assert await env.layer.notice_failure(late, "no_handler")
            assert await env.layer.failures() == []
            assert await env.layer.failure_notice(cancelled) is None

    run(body())


@pytest.mark.parametrize(
    ("named", "kept"),
    [
        ("FLOW-LINK-SUSPENDED", "FLOW-LINK-SUSPENDED"),
        # What a provider wrote there can be anything, also data of the run.
        ("E-7", "other"),
        ("customer 4711, Erika Mustermann", "other"),
        ("FLOW-" + "A" * 120, "other"),
        ("flow-link-suspended", "other"),
        ("FLOW-LINK-SUSPENDED\n", "other"),
        (4711, "other"),
        ({"deep": "value"}, "other"),
        (None, None),
    ],
)
def test_only_a_catalogue_code_is_kept_as_the_error_code(
    dsn: str,  # noqa: F811
    named: Any,
    kept: str | None,
) -> None:
    """ADR 0116: the error code goes into run metadata and the event of the
    failure handler, which never hold run data."""
    planner = by_record(StepPlan("a"))

    async def body() -> None:
        async with engine(dsn, planner=planner) as env:
            run_id = await env.layer.start(start(input={"id": "e1"}))
            detail = {"message": "no"} if named is None else {"code": named, "message": "no"}
            await step(env, Outcome.PERMANENT, detail)
            view = await env.layer.run(run_id)
            assert (view.state, view.error_class, view.error_code) == ("failed", "permanent", kept)
            (row,) = await env.layer.failures()
            assert row.error_code == kept

    run(body())
