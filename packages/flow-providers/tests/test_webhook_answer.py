"""The receiver of webhooks answers its caller (ADR 0121): a fixed answer at
once (``ack``), or the answer of the run within a bounded wait (``step``),
else the fallback. The event is delivered to Flow first in every case."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_webhook import BODY, PATH, FakeFlow, post, receiver, standard, sub

from papaia_flow_contract import answer as rules
from papaia_flow_contract import signing
from papaia_flow_providers import webhook

KEY = Ed25519PrivateKey.generate()


class AnsweringFlow(FakeFlow):
    def __init__(self, subs: list[dict[str, Any]], states: list[Any]) -> None:
        super().__init__(subs)
        self.states = states
        self.asked: list[tuple[str, str, float]] = []

    async def await_answer(self, subscription: str, event_id: str, wait_s: float) -> Any:
        self.asked.append((subscription, event_id, wait_s))
        state = self.states.pop(0) if self.states else {"state": "pending"}
        if isinstance(state, BaseException):
            raise state
        if callable(state):
            return await state()
        return state


def hook(answer: dict[str, Any] | None, **extra: Any) -> dict[str, Any]:
    config: dict[str, Any] = {"path": PATH, "public_keys": [signing.public_key_text(KEY)]}
    if answer is not None:
        config["answer"] = answer
    return sub({**config, **extra})


def answered(**spec: Any) -> dict[str, Any]:
    return {"state": "answered", "answer": rules.to_wire(rules.build(spec))}


def ready(answer: dict[str, Any] | None, states: list[Any]) -> tuple[AnsweringFlow, Any]:
    flow = AnsweringFlow([hook(answer)], states)
    return flow, receiver(flow)


def test_without_a_declaration_nothing_changes() -> None:
    flow, r = ready(None, [])
    resp = post(r, BODY, standard(private_key=KEY))
    assert (resp.status_code, resp.json()) == (202, {"status": "accepted"})
    assert flow.asked == []


def test_ack_sends_the_declared_fixed_answer_after_flow_took_the_event() -> None:
    declared = {
        "mode": "ack",
        "fallback": {"status": 200, "media_type": "text/plain", "body": "ok"},
    }
    flow, r = ready(declared, [])
    resp = post(r, BODY, standard(private_key=KEY))
    assert (resp.status_code, resp.text) == (200, "ok")
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert len(flow.delivered) == 1
    assert flow.asked == []


def test_step_sends_the_answer_of_the_run() -> None:
    flow, r = ready(
        {"mode": "step", "timeout_s": 8},
        [answered(status=201, body={"ticket": "T-7"}, headers={"content-language": "de"})],
    )
    resp = post(r, BODY, {**standard(private_key=KEY), "x-forwarded-host": "evil.example"})
    assert resp.status_code == 201
    assert resp.json() == {"ticket": "T-7"}
    assert resp.headers["content-language"] == "de"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    # Nothing of the request is reflected.
    assert "evil.example" not in json.dumps(dict(resp.headers))
    ((subscription, event_id, wait_s),) = flow.asked
    assert (subscription, wait_s) == ("sub-1", 8)
    assert event_id == flow.delivered[0][2][0]["id"]


def test_step_without_an_answer_in_time_sends_the_fallback() -> None:
    declared = {"mode": "step", "fallback": {"status": 202, "body": {"status": "received"}}}
    for state in (
        {"state": "pending"},
        {"state": "ended"},
        {"state": "busy"},
        {"state": "none"},
        {"state": "answered", "answer": {"status": 302, "media_type": "text/html", "body": ""}},
        httpx.ConnectError("down"),
        TimeoutError(),
    ):
        _, r = ready(declared, [state])
        resp = post(r, BODY, standard(private_key=KEY))
        assert (resp.status_code, resp.json()) == (202, {"status": "received"}), state


def test_a_repeated_delivery_waits_for_the_same_answer() -> None:
    flow = AnsweringFlow([hook({"mode": "step"})], [answered(body={"n": 1})] * 2)
    flow.answer = "duplicate"
    r = receiver(flow)
    assert post(r, BODY, standard(private_key=KEY)).json() == {"n": 1}
    assert len(flow.asked) == 1


def test_no_wait_when_flow_did_not_take_the_event() -> None:
    flow = AnsweringFlow([hook({"mode": "step"})], [])
    flow.answer = {"status": "rejected"}
    r = receiver(flow)
    assert post(r, BODY, standard(private_key=KEY)).status_code == 503
    assert flow.asked == []


def test_waiting_callers_per_hook_are_bounded() -> None:
    gate = asyncio.Event()
    entered = asyncio.Event()

    async def slow() -> dict[str, Any]:
        entered.set()
        await gate.wait()
        return answered(body={"n": 1})

    flow = AnsweringFlow([hook({"mode": "step"})], [slow, slow])
    r = webhook.WebhookReceiver(flow, clock=lambda: 1_800_000_000.0, waits_per_hook=1)

    async def go() -> list[httpx.Response]:
        await r.refresh()
        transport = httpx.ASGITransport(app=r.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://hooks") as http:
            first = asyncio.create_task(
                http.post(f"/hooks/{PATH}", content=BODY, headers=standard(private_key=KEY))
            )
            await entered.wait()
            assert r.waiting == 1
            second = await http.post(
                f"/hooks/{PATH}", content=BODY, headers=standard(msg_id="m2", private_key=KEY)
            )
            gate.set()
            return [await first, second]

    first, second = asyncio.run(go())
    assert first.json() == {"n": 1}
    # The second caller gets the fallback at once; its event was delivered.
    assert (second.status_code, second.json()) == (202, {"status": "accepted"})
    assert len(flow.delivered) == 2  # noqa: PLR2004
    assert len(flow.asked) == 1


def test_a_broken_declaration_is_not_served() -> None:
    flow = AnsweringFlow([hook({"mode": "step", "timeout_s": 99})], [])
    r = receiver(flow)
    assert r.hooks == {}
    assert "timeout_s" in r.errors["sub-1"]
