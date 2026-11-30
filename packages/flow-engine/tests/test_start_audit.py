"""The start of a run in the run audit (FLO-52-A1; ADR 0046, ADR 0132).

Every start writes one row ``run.started`` into ``flow_exec.audit`` in the
transaction of the start, in every mode: the person who started the run, or
the service account a run nobody started acts as; the way of the start as a
fixed word; the deployment digest and the identity kind. The row is never
handed to ``audit_forward``: in the stack the one platform row of the start
stays the one of ``start_forward``.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

from typing import Any

import pytest
from engine_support import DIGEST, Env, dsn, engine, run, sqlstate  # noqa: F401 - fixture
from test_planning import Scripted, linear, start
from test_recovery import by_record, failed_at_c

from papaia_flow_engine.interface import StepPlan
from papaia_flow_engine.run_identity import for_run

ANNA = "P-anna"
SCHEDULE_ACCOUNT = "svc-flow-reports"


async def _started(env: Env, run_id: int | None = None) -> list[Any]:
    return [r for r in await env.layer.audit(run_id) if r.action == "run.started"]


def test_a_run_started_by_a_person_gives_one_start_row(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            identity = for_run("form", "caller", person=ANNA)
            run_id = await env.layer.start(
                start(run_mode="caller", started_by=ANNA, identity=identity)
            )
            (row,) = await env.layer.audit(run_id)
            assert (row.action, row.actor, row.reason, row.run_id) == (
                "run.started",
                ANNA,
                "form",
                run_id,
            )
            assert row.detail == {"deployment_digest": DIGEST, "identity_kind": "person"}
            assert row.at is not None
            # Another run has its own row; a second start of the same key none.
            other = await env.layer.start(
                start(run_mode="caller", started_by=ANNA, identity=identity)
            )
            assert [r.run_id for r in await _started(env)] == [run_id, other]

    run(body())


def test_a_run_nobody_started_names_its_service_account(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            identity = for_run("schedule", "service", service_account=SCHEDULE_ACCOUNT)
            run_id = await env.layer.start(start(identity=identity))
            (row,) = await _started(env, run_id)
            assert (row.actor, row.reason) == (SCHEDULE_ACCOUNT, "schedule")
            assert row.detail["identity_kind"] == "service"
            # A person who starts a service run is the actor of its start.
            started = await env.layer.start(
                start(
                    started_by=ANNA,
                    identity=for_run("webhook", "service", service_account=SCHEDULE_ACCOUNT),
                    start_key="k-2",
                )
            )
            (row,) = await _started(env, started)
            assert (row.actor, row.reason) == (ANNA, "webhook")
            assert row.detail["identity_kind"] == "service"

    run(body())


def test_a_second_start_of_the_same_key_writes_no_second_row(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            first = await env.layer.start(start(start_key="once"))
            assert await env.layer.start(start(start_key="once")) == first
            assert len(await _started(env, first)) == 1

    run(body())


def test_a_continued_run_names_the_way_retry(dsn: str) -> None:  # noqa: F811
    abc = (StepPlan("a"), StepPlan("b"), StepPlan("c"))

    async def body() -> None:
        async with engine(dsn, planner=by_record(*abc)) as env:
            first = await failed_at_c(env)
            second = await env.layer.resume(first, started_by=ANNA)
            (row,) = await _started(env, second)
            assert (row.actor, row.reason, row.run_id) == (ANNA, "retry", second)
            assert row.detail == {"deployment_digest": DIGEST, "identity_kind": "service"}
            assert await env.layer.resume(first, started_by=ANNA) == second
            assert len(await _started(env, second)) == 1

    run(body())


def test_a_start_rolled_back_leaves_no_row(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:

            async def refuse(*_args: Any) -> None:
                raise RuntimeError("the start is refused after its row")

            env.layer.start_forward = refuse
            with pytest.raises(RuntimeError):
                await env.layer.start(start())
            assert await env.val("SELECT count(*) FROM flow_exec.runs") == 0
            assert await env.layer.audit() == []

    run(body())


def test_the_start_row_is_not_handed_to_the_operator_forward(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            operator: list[str] = []
            starts: list[int] = []

            async def forward(_con: Any, action: str, *_rest: Any) -> None:
                operator.append(action)

            async def started(_con: Any, run_id: int, _start: Any) -> None:
                starts.append(run_id)

            env.layer.audit_forward = forward
            env.layer.start_forward = started
            run_id = await env.layer.start(start())
            assert (operator, starts) == ([], [run_id])
            assert len(await _started(env, run_id)) == 1

    run(body())


def test_the_start_row_cannot_be_changed_or_deleted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            await env.layer.start(start())
            with sqlstate("FX005"):
                await env.sql("UPDATE flow_exec.audit SET actor = 'P-mallory'")
            with sqlstate("FX005"):
                await env.sql("DELETE FROM flow_exec.audit")
            assert len(await _started(env)) == 1

    run(body())


def test_a_limited_read_gives_the_newest_rows_with_the_filters_in_the_store(
    dsn: str,  # noqa: F811
) -> None:
    """The run audit grows by one row per start: a page of the view asks the
    store for at most ``limit`` rows, newest first in the store, with the
    action and person filters applied before the limit."""

    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            runs = [await env.layer.start(start(start_key=f"k-{n}")) for n in range(5)]
            await env.layer.cancel(runs[1], actor=ANNA, reason="wrong input")
            everything = await env.layer.audit()
            assert len(everything) == 6  # noqa: PLR2004

            newest = await env.layer.audit(limit=2)
            # Oldest first, like an unlimited read: the two newest rows.
            assert newest == everything[-2:]
            assert [r.action for r in newest] == ["run.started", "cancel"]

            starts = await env.layer.audit(limit=3, action="run.started")
            assert [r.run_id for r in starts] == runs[2:]
            assert {r.action for r in starts} == {"run.started"}

            # The person filter is applied before the limit: Anna's one row
            # is found though five newer-or-older start rows name others.
            (cancelled,) = await env.layer.audit(limit=1, actors=[ANNA])
            assert (cancelled.action, cancelled.run_id) == ("cancel", runs[1])
            assert await env.layer.audit(limit=5, actors=["P-nobody"]) == []
            assert await env.layer.audit(limit=5, actors=[]) == []

            # With a run, only its rows, newest within the limit.
            assert [r.action for r in await env.layer.audit(runs[1], limit=1)] == ["cancel"]
            assert [r.action for r in await env.layer.audit(runs[1], limit=5)] == [
                "run.started",
                "cancel",
            ]

    run(body())
