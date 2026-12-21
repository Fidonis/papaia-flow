"""Data-subject rights and retention on run data (DS-09, DS-02, GW-30 to
GW-32; ADR 0087, ADR 0088).

The execution layer finds the runs of a person (who started them, or whose
payload carries one of the person's identifiers), erases the payload of a
finished run, restricts a run, lists finished runs whose payload is still
kept, and drops the metadata of erased runs into daily counts.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest
from engine_support import DIGEST, Env, dsn, engine, run, sqlstate  # noqa: F401 - fixture
from test_planning import Scripted, linear, start

from papaia_flow_engine.interface import Complete, InvalidTransitionError, RunNotFoundError
from papaia_flow_engine.retry import Outcome

ACTOR = "P-dpo"


async def _step(env: Env, output: Any = None, outcome: Outcome = Outcome.OK) -> None:
    claims = await env.layer.claim("w1", 1)
    assert len(claims) == 1
    await env.layer.mark(claims[0])
    await env.layer.report(claims[0], outcome, output)


async def _finished(env: Env, **kw: Any) -> int:
    """A run of one step that succeeds with an output naming the customer."""
    run_id = await env.layer.start(start(**kw))
    await _step(env, output={"customer": {"mail": "ada@example.org"}, "total": 3})
    assert (await env.layer.run(run_id)).finished
    return run_id


async def backdate_end(env: Env, run_id: int, age: str) -> None:
    """Virtual clock: the run ended ``age`` earlier (a finished run is
    immutable, so the guard is off for this one statement)."""
    async with env.pool.acquire() as con, con.transaction():
        await con.execute("ALTER TABLE flow_exec.runs DISABLE TRIGGER runs_guard")
        await con.execute(
            "UPDATE flow_exec.runs SET finished_at = finished_at - $2::text::interval"
            " WHERE run_id = $1",
            run_id,
            age,
        )
        await con.execute("ALTER TABLE flow_exec.runs ENABLE TRIGGER runs_guard")


async def restore_payload(env: Env, run_id: int, payload: dict[str, Any]) -> None:
    """What a restore of a backup taken before an erasure leaves: the run
    holds its input again and is not marked erased."""
    async with env.pool.acquire() as con, con.transaction():
        await con.execute("ALTER TABLE flow_exec.runs DISABLE TRIGGER runs_guard")
        await con.execute(
            "UPDATE flow_exec.runs SET input = $2, erased_at = NULL WHERE run_id = $1",
            run_id,
            payload,
        )
        await con.execute("ALTER TABLE flow_exec.runs ENABLE TRIGGER runs_guard")


def test_find_runs_by_starter_and_by_a_value_anywhere_in_the_payload(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            mine = await _finished(env, started_by="P-ada", input={"n": 1})
            about = await _finished(env, input={"to": ["x", {"id": "K-17"}]})
            other = await env.layer.start(start(input={"id": "K-170"}))
            await _step(env, output={"text": "not ada@example.org exactly"})
            assert other

            async def found(**kw: Any) -> set[int]:
                return {r.run_id for r in await env.layer.find_runs(**kw)}

            assert await found(started_by="P-ada") == {mine}
            # Exact values at any depth of input and outputs, not substrings.
            assert await found(values=("K-17",)) == {about}
            assert await found(values=("ada@example.org",)) == {mine, about}
            assert await found(started_by="P-ada", values=("K-17",)) == {mine, about}
            assert await found(values=("nobody",)) == set()
            assert await found() == set()

    run(body())


def test_erase_removes_payload_and_starter_and_keeps_the_skeleton(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a", config={"to": "ada"}))) as env:
            run_id = await _finished(env, started_by="P-ada", input={"mail": "ada@example.org"})
            assert await env.layer.erase_run(run_id, actor=ACTOR, reason="Art. 17 request 1")
            view = await env.layer.run(run_id)
            assert (view.input, view.output, view.started_by) == (None, None, "")
            assert [s.output for s in view.steps] == [None]
            assert view.erased_at is not None
            assert (view.state, view.workflow, view.deployment_digest) == ("succeeded", "w", DIGEST)
            plans = await env.val("SELECT steps FROM flow_exec.runs WHERE run_id = $1", run_id)
            assert [p["config"] for p in plans] == [None]
            # The journal holds no payload and stays; the erasure is audited.
            assert [j.target for j in await env.layer.journal(run_id)][-1] == "succeeded"
            # The row of the start stays (append-only, subject id only).
            started, audit = await env.layer.audit(run_id)
            assert started.action == "run.started"
            assert (audit.action, audit.actor) == ("erase", ACTOR)
            # Nothing is found any more; a second erasure changes nothing.
            assert await env.layer.find_runs(values=("ada@example.org",)) == []
            assert await env.layer.find_runs(started_by="P-ada") == []
            assert not await env.layer.erase_run(run_id, actor=ACTOR, reason="again")
            assert len(await env.layer.audit(run_id)) == 2  # noqa: PLR2004

    run(body())


def test_erase_keeps_only_class_and_code_of_a_step_error(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a", max_attempts=1))) as env:
            run_id = await env.layer.start(start())
            claims = await env.layer.claim("w1", 1)
            await env.layer.mark(claims[0])
            await env.layer.report(
                claims[0],
                Outcome.PERMANENT,
                {"message": "ada@example.org"},
            )
            view = await env.layer.run(run_id)
            assert view.finished and view.steps[0].error["detail"]
            await env.layer.erase_run(run_id, actor=ACTOR, reason="Art. 17")
            error = (await env.layer.run(run_id)).steps[0].error
            assert error == {"class": "permanent"}

    run(body())


def test_erase_refuses_unfinished_and_unknown_runs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            run_id = await env.layer.start(start(input={"k": 1}))
            with pytest.raises(InvalidTransitionError):
                await env.layer.erase_run(run_id, actor=ACTOR, reason="r")
            with pytest.raises(RunNotFoundError):
                await env.layer.erase_run(9999, actor=ACTOR, reason="r")
            with pytest.raises(ValueError, match="actor and a reason"):
                await env.layer.erase_run(run_id, actor="", reason="r")

    run(body())


def test_finished_runs_stay_immutable_outside_an_erasure(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            run_id = await _finished(env, input={"k": 1})
            with sqlstate("FX001"):
                await env.sql("UPDATE flow_exec.runs SET input = NULL WHERE run_id = $1", run_id)
            async with env.pool.acquire() as con, con.transaction():
                await con.execute("SELECT set_config('flow_exec.erase', $1, true)", str(run_id))
                with sqlstate("FX001"):
                    # Even in an erasure the state and the identity stay.
                    await con.execute(
                        "UPDATE flow_exec.runs SET input = NULL, output = NULL,"
                        " erased_at = clock_timestamp(), state = 'failed' WHERE run_id = $1",
                        run_id,
                    )

    run(body())


def test_restriction_pauses_a_run_until_it_is_lifted(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a", "b"))) as env:
            run_id = await env.layer.start(start(input={"k": 1}))
            await _step(env)
            await env.layer.restrict_run(run_id, True, actor=ACTOR, reason="Art. 18")
            view = await env.layer.run(run_id)
            assert (view.state, view.restricted) == ("paused", True)
            assert await env.layer.claim("w1", 1) == []
            # A kill switch released elsewhere does not release a restricted run.
            await env.layer.set_kill_switch("global", True, reason="x", actor="op")
            await env.layer.set_kill_switch("global", False, reason="x", actor="op")
            assert (await env.layer.run(run_id)).state == "paused"
            await env.layer.restrict_run(run_id, False, actor=ACTOR, reason="lifted")
            view = await env.layer.run(run_id)
            assert (view.state, view.restricted) == ("running", False)
            await _step(env)
            assert (await env.layer.run(run_id)).state == "succeeded"
            causes = [j.cause for j in await env.layer.journal(run_id)]
            assert "restricted" in causes and "restriction_lifted" in causes
            assert [a.action for a in await env.layer.audit(run_id)] == [
                "run.started",
                "restrict_on",
                "restrict_off",
            ]

    run(body())


def test_restriction_of_a_finished_run_and_of_a_queued_one(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            done = await _finished(env)
            await env.layer.restrict_run(done, True, actor=ACTOR, reason="Art. 18")
            assert (await env.layer.run(done)).restricted
            assert [r.restricted for r in await env.layer.find_runs(values=("ada@example.org",))]
            await env.layer.restrict_run(done, False, actor=ACTOR, reason="lifted")
            assert not (await env.layer.run(done)).restricted
            queued = await env.layer.start(start(concurrency_key="k", on_conflict="queue"))
            held = await env.layer.start(start(concurrency_key="k", on_conflict="queue"))
            assert queued and (await env.layer.run(held)).state == "queued"
            with pytest.raises(InvalidTransitionError):
                await env.layer.restrict_run(held, True, actor=ACTOR, reason="Art. 18")

    run(body())


def test_expired_runs_and_dropping_the_metadata_of_erased_runs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn, planner=Scripted(linear("a"))) as env:
            old = await _finished(env)
            new = await _finished(env)
            running = await env.layer.start(start())
            await backdate_end(env, old, "40 days")
            now: dt.datetime = await env.val("SELECT clock_timestamp()")
            due = await env.layer.expired_runs(now - dt.timedelta(days=30))
            assert [(r.run_id, r.state, r.workflow) for r in due] == [(old, "succeeded", "w")]
            assert {r.run_id for r in await env.layer.expired_runs(now)} == {old, new}
            assert await env.layer.expired_runs(now, after=new) == []
            # Only erased runs are dropped; their counts stay per day.
            assert await env.layer.drop_runs(now) == []
            await env.layer.erase_run(old, actor="flow-control", reason="retention")
            assert await env.layer.expired_runs(now - dt.timedelta(days=30)) == []
            assert await env.layer.drop_runs(now - dt.timedelta(days=30)) == [old]
            with pytest.raises(RunNotFoundError):
                await env.layer.run(old)
            assert await env.layer.journal(old) == []
            daily = await env.rows("SELECT workflow, state, runs FROM flow_exec.run_daily")
            assert [tuple(r) for r in daily] == [("w", "succeeded", 1)]
            assert not (await env.layer.run(running)).finished

    run(body())


def test_notes_are_kept_found_and_erased_with_the_payload(dsn: str) -> None:  # noqa: F811
    """ADR 0187: notes are payload."""

    def decide(ctx: Any) -> Any:
        if not ctx.steps:
            return linear("a")(ctx)
        return Complete("succeeded", None, {"customer": "Kunde ada@example.org"})

    async def body() -> None:
        async with engine(dsn, planner=Scripted(decide)) as env:
            run_id = await env.layer.start(start(input={"n": 1}))
            await _step(env)
            view = await env.layer.run(run_id)
            assert view.notes == {"customer": "Kunde ada@example.org"}
            assert [r.run_id for r in await env.layer.runs(note=("customer", "KUNDE ada"))] == [
                run_id
            ]
            assert await env.layer.runs(note=("customer", "ada")) == []
            assert [r.run_id for r in await env.layer.find_runs(values=("ada@example.org",))] == [
                run_id
            ]
            assert await env.layer.erase_run(run_id, actor=ACTOR, reason="Art. 17 request 2")
            assert (await env.layer.run(run_id)).notes is None
            assert await env.layer.runs(note=("customer", "Kunde")) == []

    run(body())
