"""Answers to the callers of webhooks on the Flow side (ADR 0121): the store
flow-control writes and the bounded wait flow-ingress serves.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest
from contract_support import ContractEnv, contract, event
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract import answer as rules
from papaia_flow_contract import ingress as ing
from papaia_flow_contract.answers import AnswerStore, AnswerWaits
from papaia_flow_contract.app import PREFIX, create_app
from papaia_flow_contract.metrics import Registry
from papaia_flow_contract.roles import ingress_grants

STEP = {"answer": {"mode": "step", "timeout_s": 2}}


async def _accepted(c: ContractEnv, config: dict[str, Any] | None = None) -> ing.Instance:
    await c.bind(config=STEP if config is None else config)
    inst, epoch = await c.leased()
    result = await c.ingress.deliver(inst, "s1", epoch, [event("e-1")])
    assert result.results[0].status == "accepted"
    await c.sql("UPDATE flow_providers.events SET run_id = 41 WHERE event_id = 'e-1'")
    return inst


def _answer(ticket: str = "T-1") -> rules.Answer:
    return rules.build({"status": 201, "body": {"ticket": ticket}})


def test_the_first_answer_of_the_run_counts_and_is_handed_out(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await _accepted(c)
            store = AnswerStore(c.env.pool)
            first = await store.record(41, "reply", _answer())
            assert first.status == "answered"
            assert first.subscription == "s1"
            # A repeated attempt of the same step is the same answer.
            again = await store.record(41, "reply", _answer())
            assert again.status == "answered"
            # Another step later is recorded and ignored.
            later = await store.record(41, "second", _answer("T-2"))
            assert later.status == "already_answered"
            waits = AnswerWaits(c.env.pool)
            got = await waits.wait(inst, "s1", "e-1", 1.0)
            assert got["state"] == "answered"
            assert rules.from_wire(got["answer"]) == _answer()
            # A repeated delivery of the event gets the same stored answer.
            assert await waits.wait(inst, "s1", "e-1", 0.0) == got
            # The audit keeps the digest, never the content.
            rows = await c.env.pool.fetch(
                "SELECT action, detail FROM flow_providers.audit"
                " WHERE action LIKE 'answer%' ORDER BY id"
            )
            assert [r["action"] for r in rows] == ["answered", "answer_ignored"]
            assert rows[0]["detail"]["digest"] == _answer().digest
            assert "T-1" not in str(rows[0]["detail"])

    run(body())


def test_a_run_without_a_waiting_caller_records_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await _accepted(c, config={"path": "no-answer"})
            store = AnswerStore(c.env.pool)
            assert (await store.record(41, "reply", _answer())).status == "no_caller"
            # A run no event started has no caller either.
            assert (await store.record(99, "reply", _answer())).status == "no_caller"
            assert await c.val("SELECT count(*) FROM flow_providers.answers") == 0

    run(body())


def test_the_wait_is_bounded_and_ends_with_the_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await _accepted(c)
            waits = AnswerWaits(c.env.pool, ceiling_s=1.0, step_s=0.05)
            started = time.monotonic()
            assert (await waits.wait(inst, "s1", "e-1", 30.0))["state"] == "pending"
            assert time.monotonic() - started < 2.0  # noqa: PLR2004 - ceiling, not 30 s
            store = AnswerStore(c.env.pool)

            async def end_later() -> None:
                await asyncio.sleep(0.2)
                await store.ended("urn:demo:s1", "e-1", "s1", "failed")

            ending = asyncio.create_task(end_later())
            assert (await waits.wait(inst, "s1", "e-1", 1.0))["state"] == "ended"
            await ending
            # After the end no later answer replaces the fallback.
            assert (await store.record(41, "reply", _answer())).status == "already_answered"

    run(body())


def test_only_the_provider_of_the_subscription_waits(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await _accepted(c)
            waits = AnswerWaits(c.env.pool)
            other = ing.Instance(inst.id, "other", "i9")
            with pytest.raises(ing.NotFoundError):
                await waits.wait(other, "s1", "e-1", 0.0)
            with pytest.raises(ing.NotFoundError):
                await waits.wait(inst, "nope", "e-1", 0.0)
            # An event the subscription never accepted has no answer to wait for.
            with pytest.raises(ing.NotFoundError):
                await waits.wait(inst, "s1", "e-404", 0.0)

    run(body())


def test_a_subscription_without_step_mode_waits_for_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await _accepted(c, config={"answer": {"mode": "ack"}})
            assert (await AnswerWaits(c.env.pool).wait(inst, "s1", "e-1", 1.0)) == {"state": "none"}

    run(body())


def test_waiting_callers_are_bounded(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await _accepted(c)
            registry = Registry()
            waits = AnswerWaits(
                c.env.pool, per_subscription=1, total=5, step_s=0.05, registry=registry
            )
            first = asyncio.create_task(waits.wait(inst, "s1", "e-1", 0.5))
            await asyncio.sleep(0.1)
            assert waits.waiting == 1
            assert (await waits.wait(inst, "s1", "e-1", 0.5))["state"] == "busy"
            assert (await first)["state"] == "pending"
            assert waits.waiting == 0
            text = await registry.render()
            assert 'flow_answer_waits_total{outcome="busy"} 1' in text
            assert 'flow_answer_waits_total{outcome="timeout"} 1' in text
            assert "flow_answer_waiting 0" in text

    run(body())


def test_answers_expire_and_are_purged(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await _accepted(c)
            store = AnswerStore(c.env.pool, keep_s=60)
            await store.record(41, "reply", _answer())
            await c.sql("UPDATE flow_providers.answers SET expires_at = clock_timestamp()")
            waits = AnswerWaits(c.env.pool, ceiling_s=1.0, step_s=0.05)
            assert (await waits.wait(inst, "s1", "e-1", 0.1))["state"] == "pending"
            assert await store.purge() == 1
            assert await c.val("SELECT count(*) FROM flow_providers.answers") == 0

    run(body())


def test_the_ingress_role_reads_answers_and_writes_none() -> None:
    grants = [g for g in ingress_grants("flow_ingress") if "answers" in g]
    assert grants == ["GRANT SELECT ON flow_providers.answers TO flow_ingress"]


def test_the_wait_over_http(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(config=STEP)
            app = create_app(c.ingress, answers=AnswerWaits(c.env.pool, step_s=0.05))
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
                hello = {
                    "provider": "demo",
                    "instance": "i1",
                    "manifest_digest": c.digest,
                    "contract": ["v1alpha"],
                }
                token = (await http.post(PREFIX + "/sessions", json=hello)).json()["token"]
                auth = {"Authorization": "Bearer " + token}
                await http.get(PREFIX + "/subscriptions", headers=auth)
                await c.registry.assign_leases()
                listing = (await http.get(PREFIX + "/subscriptions", headers=auth)).json()
                epoch = listing["subscriptions"][0]["epoch"]
                delivery = {"subscription": "s1", "epoch": epoch, "events": [event("e-1")]}
                await http.post(PREFIX + "/events", json=delivery, headers=auth)
                await c.sql("UPDATE flow_providers.events SET run_id = 41")
                await AnswerStore(c.env.pool).record(41, "reply", _answer())
                params = {"subscription": "s1", "event": "e-1", "wait": "1"}
                got = await http.get(PREFIX + "/answers", params=params, headers=auth)
                assert got.status_code == 200
                assert got.json()["state"] == "answered"
                assert (await http.get(PREFIX + "/answers", params=params)).status_code == 401
                bad = await http.get(
                    PREFIX + "/answers", params={**params, "wait": "x"}, headers=auth
                )
                assert bad.status_code == 400
                missing = await http.get(
                    PREFIX + "/answers", params={"subscription": "s1"}, headers=auth
                )
                assert missing.status_code == 400

    run(body())
