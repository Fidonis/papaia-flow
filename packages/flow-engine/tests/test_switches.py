"""Read access to the kill switches for other services (OP-100, AR-03)."""

from __future__ import annotations

import asyncpg
import pytest
from engine_support import dsn, engine, plan, run  # noqa: F401 - fixture

from papaia_flow_engine import switches
from papaia_flow_engine.interface import DeferredError, HeartbeatStatus, StepPlan
from papaia_flow_engine.retry import Outcome


def test_provider_switch_with_read_only_role(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with engine(dsn) as env:
            await env.sql("DROP ROLE IF EXISTS flow_switch_t")
            await env.sql("CREATE ROLE flow_switch_t NOLOGIN")
            for stmt in switches.read_grants("flow_switch_t"):
                await env.sql(stmt)
            try:
                async with env.pool.acquire() as con, con.transaction():
                    await con.execute("SET LOCAL ROLE flow_switch_t")
                    assert await switches.provider_switch(con, "mail") is None
                await env.layer.set_kill_switch("provider:mail", True)
                await env.layer.set_kill_switch("provider:other", True)
                async with env.pool.acquire() as con, con.transaction():
                    await con.execute("SET LOCAL ROLE flow_switch_t")
                    assert await switches.provider_switch(con, "mail") == "provider:mail"
                await env.layer.set_kill_switch("global", True)
                async with env.pool.acquire() as con, con.transaction():
                    await con.execute("SET LOCAL ROLE flow_switch_t")
                    assert await switches.provider_switch(con, "files") == "global"
                for forbidden in (
                    "INSERT INTO flow_exec.kill_switches (scope) VALUES ('folder:x')",
                    "SELECT count(*) FROM flow_exec.runs",
                ):
                    async with env.pool.acquire() as con, con.transaction():
                        await con.execute("SET LOCAL ROLE flow_switch_t")
                        with pytest.raises(asyncpg.InsufficientPrivilegeError):
                            await con.execute(forbidden)
            finally:
                await env.sql("DROP OWNED BY flow_switch_t")
                await env.sql("DROP ROLE flow_switch_t")

    run(body())


def test_role_name_is_checked() -> None:
    with pytest.raises(ValueError, match="role"):
        switches.read_grants("a b")


def test_folder_switch_covers_the_folders_below(dsn: str) -> None:  # noqa: F811
    """SE-62 with the folder tree of part 3.3: a folder switch holds downwards."""

    async def body() -> None:
        async with engine(dsn) as env:
            await env.layer.set_kill_switch("folder:finance", True)

            async def killed(folder: str) -> bool:
                return bool(
                    await env.pool.fetchval("SELECT flow_exec.is_killed($1, 'w', 'p', 'c')", folder)
                )

            assert await killed("finance")
            assert await killed("finance/invoices")
            assert await killed("finance/invoices/a/b")
            assert not await killed("financeteam")
            assert not await killed("hr/finance")
            await env.layer.set_kill_switch("folder:finance", False)
            await env.layer.set_kill_switch("folder:finance/invoices", True)
            assert not await killed("finance")
            assert await killed("finance/invoices/x")

    run(body())


def test_platform_switch_stops_every_run_and_is_lifted_by_itself_only(dsn: str) -> None:  # noqa: F811
    """FLO-55-A1 to A3 for the mirrored halt of the platform (ADR 0134): one
    run waits, two work. No step starts, the write that was on its way goes
    to review and is not repeated, the others continue after the halt; a
    global switch of Flow stays in force when the halt is lifted."""

    async def body() -> None:
        async with engine(dsn) as env:
            layer = env.layer
            waits = await layer.enqueue(
                plan(StepPlan("ok", wait="signal", wait_seconds=3600), StepPlan("b"), folder="f1")
            )
            assert await layer.claim("w0", 1) == []
            assert (await layer.run(waits)).state == "waiting"
            works = await layer.enqueue(
                plan(StepPlan("a", repeatability="idempotent"), folder="f2")
            )
            writes = await layer.enqueue(plan(StepPlan("a"), folder="f3"))
            claims = {c.run_id: c for c in await layer.claim("w1", 2)}
            await layer.mark(claims[writes])  # the write is on its way

            assert await layer.set_kill_switch("platform", True, "incident 42", "host:ops") == 3  # noqa: PLR2004
            assert await layer.kill_switches() == ["platform"]
            with pytest.raises(DeferredError):
                await layer.mark(claims[works])
            assert await layer.heartbeat(claims[writes]) is HeartbeatStatus.ABORT
            await layer.report(claims[writes], Outcome.OK)  # it ran to its end
            assert await layer.claim("w2", 5) == []
            states = {r: (await layer.run(r)).state for r in (waits, works, writes)}
            assert states == {waits: "paused", works: "paused", writes: "needs_review"}
            journal = [(j.source, j.target, j.cause) for j in await layer.journal(writes)]
            assert journal[-1] == ("paused", "needs_review", "kill_switch")
            async with env.pool.acquire() as con:
                assert await switches.provider_switch(con, "mail") == "platform"

            # A run started while the halt holds does not begin a step.
            late = await layer.enqueue(plan(folder="f4"))
            assert await layer.claim("w2", 5) == []

            await layer.set_kill_switch("global", True, "own stop", "ops")
            assert await layer.set_kill_switch("platform", False, "closed", "host:ops") == 0
            assert await layer.claim("w2", 5) == []
            assert await layer.kill_switches() == ["global"]
            await layer.set_kill_switch("global", False, "done", "ops")

            assert (await layer.run(writes)).state == "needs_review"  # never repeated
            # The step claimed before the halt keeps its lease and starts now.
            await layer.mark(claims[works])
            await layer.report(claims[works], Outcome.OK)
            assert (await layer.run(works)).state == "succeeded"
            assert [c.run_id for c in await layer.claim("w2", 5)] == [late]
            assert (await layer.run(waits)).state == "waiting"  # it waits on as before
            audit = [(a.action, a.actor, a.scope, a.reason) for a in await layer.audit()]
            assert audit[0] == ("kill_on", "host:ops", "platform", "incident 42")
            assert ("kill_off", "host:ops", "platform", "closed") in audit

    run(body())


def test_installation_switch_names_the_platform_first() -> None:
    assert switches.installation_switch(["folder:x", "workflow:y"]) is None
    assert switches.installation_switch(["folder:x", "global"]) == "global"
    assert switches.installation_switch(["global", "platform"]) == "platform"
