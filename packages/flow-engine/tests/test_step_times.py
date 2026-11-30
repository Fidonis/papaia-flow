"""Start and end of each step for the run view (FL-07; FLO-08-A1).

The run view shows the duration of every step. The execution layer keeps
when a step left ``pending`` for the first time and when it ended; a step
that goes back to ``pending`` keeps its start and loses its end.
"""

from __future__ import annotations

from engine_support import dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import StepPlan
from papaia_flow_engine.retry import Outcome


def test_a_step_records_start_end_type_and_provider(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(
                plan(
                    StepPlan(
                        "write",
                        type="archive/store@1",
                        provider="archive",
                        capability="store",
                    ),
                    StepPlan("b"),
                )
            )
            view = await env.layer.run(run_id)
            assert (view.steps[0].started_at, view.steps[0].finished_at) == (None, None)
            claim = (await env.layer.claim("w", 1))[0]
            view = await env.layer.run(run_id)
            first = view.steps[0]
            assert first.started_at is not None
            assert first.finished_at is None
            assert (first.type, first.provider, first.capability) == (
                "archive/store@1",
                "archive",
                "store",
            )
            await env.layer.mark(claim)
            await env.layer.report(claim, Outcome.OK, {"n": 1})
            first = (await env.layer.run(run_id)).steps[0]
            assert first.finished_at is not None
            assert first.finished_at >= first.started_at  # type: ignore[operator]

    run(body())


def test_a_failed_step_has_an_end_and_its_attempts(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            run_id = await env.layer.enqueue(plan(StepPlan("a")))
            claim = (await env.layer.claim("w", 1))[0]
            await env.layer.mark(claim)
            await env.layer.report(claim, Outcome.PERMANENT, {"class": "permanent"})
            step = (await env.layer.run(run_id)).steps[0]
            assert (step.status, step.attempts) == ("failed", 1)
            assert step.started_at is not None
            assert step.finished_at is not None

    run(body())
