"""Back channel (AR-61, GW-59) and callbacks of asynchronous actions (AR-57, P-29).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import datetime as dt

import pytest
from contract_support import contract, manifest
from engine_support import dsn, run  # noqa: F401

from papaia_flow_contract import ingress as ing
from papaia_flow_contract.actions import Answer, PgActions
from papaia_flow_contract.registry import Registry


def _soon(seconds: float) -> dt.datetime:
    return dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)


CALL = {
    "execution_id": "e-1",
    "idempotency_key": "k-1",
    "deadline": "2030-01-01T00:00:00Z",
    "input": {"x": 1},
}


async def _session(f: ing.PgIngress, name: str = "edge", instance: str = "i1") -> ing.Instance:
    reg = Registry(f.pool)
    digest = await reg.register(manifest(name), endpoint=None)
    await reg.set_reach(name, "back_channel")
    session = await f.open_session(name, instance, digest, ["v1alpha"])
    return await f.authenticate(session.token)


def test_job_is_fetched_once_and_answered(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            inst = await _session(f)
            other = await _session(f, instance="i2")
            job = await actions.enqueue(
                "edge", "send", CALL, run_id=1, fence=7, repeatability="safe", deadline=_soon(60)
            )
            jobs = await actions.fetch(inst, max_jobs=10, wait_s=0)
            assert [(j.id, j.action, j.call["input"]) for j in jobs] == [(job, "send", {"x": 1})]
            assert await actions.fetch(other, max_jobs=10, wait_s=0) == []
            with pytest.raises(ing.ConflictError, match="stale_lease"):
                await actions.answer(other, job, {"status": "succeeded"})
            await actions.answer(inst, job, {"status": "succeeded", "output": {"ok": True}})
            assert await actions.wait_job(job, wait_s=0) == Answer(
                "answered", {"status": "succeeded", "output": {"ok": True}}
            )
            with pytest.raises(ing.ConflictError):
                await actions.answer(inst, job, {"status": "succeeded"})

    run(body())


def test_long_poll_returns_when_a_job_arrives(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool, poll_step_s=0.05)
            inst = await _session(f)

            async def later() -> str:
                await asyncio.sleep(0.2)
                return await actions.enqueue(
                    "edge",
                    "send",
                    CALL,
                    run_id=1,
                    fence=1,
                    repeatability="safe",
                    deadline=_soon(60),
                )

            fetched, job = await asyncio.gather(actions.fetch(inst, 5, wait_s=5), later())
            assert [j.id for j in fetched] == [job]

    run(body())


def test_unfetched_job_expires_with_provider_unavailable(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            await _session(f)
            job = await actions.enqueue(
                "edge",
                "send",
                CALL,
                run_id=1,
                fence=1,
                repeatability="safe",
                deadline=_soon(60),
                fetch_wait_s=0.0,
            )
            assert await actions.wait_job(job, wait_s=0) == Answer("provider_unavailable", None)

    run(body())


@pytest.mark.parametrize("repeatability", ["safe", "idempotent", "at_most_once"])
def test_lease_lost_after_fetch(dsn: str, repeatability: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            inst = await _session(f)
            job = await actions.enqueue(
                "edge",
                "send",
                CALL,
                run_id=1,
                fence=1,
                repeatability=repeatability,
                deadline=_soon(0.3),
            )
            assert len(await actions.fetch(inst, 1, wait_s=0)) == 1
            await asyncio.sleep(0.4)
            answer = await actions.wait_job(job, wait_s=0)
            # safe and idempotent are assigned again; at_most_once goes to review.
            expected = "reassign" if repeatability != "at_most_once" else "unknown_outcome"
            assert answer == Answer(expected, None)
            with pytest.raises(ing.ConflictError, match="stale_lease"):
                await actions.answer(inst, job, {"status": "succeeded"})

    run(body())


def test_disturbed_instance_loses_its_jobs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            inst = await _session(f)
            job = await actions.enqueue(
                "edge",
                "send",
                CALL,
                run_id=1,
                fence=1,
                repeatability="at_most_once",
                deadline=_soon(60),
            )
            await actions.fetch(inst, 1, wait_s=0)
            await f.pool.execute(
                "UPDATE flow_providers.instances SET disturbed = true WHERE id = $1", inst.id
            )
            assert await actions.wait_job(job, wait_s=0) == Answer("unknown_outcome", None)

    run(body())


def test_cancel_and_wait_without_answer(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            await _session(f)
            job = await actions.enqueue(
                "edge", "send", CALL, run_id=1, fence=1, repeatability="safe", deadline=_soon(60)
            )
            assert await actions.wait_job(job, wait_s=0.05) is None
            await actions.cancel(job)
            assert await actions.wait_job(job, wait_s=0) == Answer("cancelled", None)
            with pytest.raises(ing.NotFoundError):
                await actions.wait_job("nope", wait_s=0)

    run(body())


def test_callback_token_is_single_use_and_bound(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            await Registry(f.pool).register(manifest("demo"))
            cb_id, token = await actions.open_callback(
                "demo", run_id=1, fence=3, deadline=_soon(60)
            )
            assert await actions.wait_callback(cb_id, wait_s=0) is None
            with pytest.raises(ing.UnauthorizedError):
                await actions.callback(cb_id, "wrong", "demo", {"status": "succeeded"})
            with pytest.raises(ing.ForbiddenError, match="wrong_provider"):
                await actions.callback(cb_id, token, "other", {"status": "succeeded"})
            await actions.callback(cb_id, token, "demo", {"status": "succeeded", "output": 1})
            with pytest.raises(ing.ConflictError, match="callback_used"):
                await actions.callback(cb_id, token, "demo", {"status": "succeeded"})
            assert await actions.wait_callback(cb_id, wait_s=0) == Answer(
                "answered", {"status": "succeeded", "output": 1}
            )
            late, late_token = await actions.open_callback(
                "demo", run_id=1, fence=4, deadline=_soon(-1)
            )
            with pytest.raises(ing.ForbiddenError, match="callback_expired"):
                await actions.callback(late, late_token, "demo", {"status": "succeeded"})
            assert await actions.wait_callback(late, wait_s=0) == Answer("expired", None)
            with pytest.raises(ing.NotFoundError):
                await actions.callback("nope", token, "demo", {"status": "succeeded"})

    run(body())


def test_answers_are_checked(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            inst = await _session(f)
            job = await actions.enqueue(
                "edge", "send", CALL, run_id=1, fence=1, repeatability="safe", deadline=_soon(60)
            )
            await actions.fetch(inst, 1, wait_s=0)
            with pytest.raises(ing.BadRequestError):
                await actions.answer(inst, job, {"status": "maybe"})
            with pytest.raises(ing.NotFoundError):
                await actions.answer(inst, "nope", {"status": "succeeded"})

    run(body())


def test_old_delivery_ids_and_jobs_are_purged(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            f = c.ingress
            actions = PgActions(f.pool)
            await _session(f)
            assert await f.first_delivery("edge", "m-1") is True
            assert await f.first_delivery("edge", "m-1") is False
            await f.pool.execute(
                "UPDATE flow_providers.delivery_ids SET seen_at = seen_at - interval '25 hours'"
            )
            assert await actions.purge() >= 1
            assert await f.first_delivery("edge", "m-1") is True

    run(body())
