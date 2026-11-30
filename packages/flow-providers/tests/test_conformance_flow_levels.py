"""Conformance levels with a Flow side: async, back_channel, stream (AR-60, AR-61, AR-63, GW-53).

Each level passes a correct provider and finds one fault per faulty variant.
The providers reach the in-memory Flow side through an ASGI transport.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import time
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from papaia_flow_contract.signing import SigningAuth, SigningKeys
from papaia_flow_sdk import FlowClient, StaleLeaseError, badprovider, conformance
from papaia_flow_sdk.conformance import Report, Target, run_suite
from papaia_flow_sdk.flow_stub import SUBSCRIPTION, FlowStub

FLOW_URL = "http://flow.test"
TARGET = Target(action="echo", input={"value": "v-{n}"}, invalid_input={"nothing": 1}, wait_s=3)


def _flow_http(flow: FlowStub) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url=FLOW_URL)


async def _with_provider(
    flow: FlowStub,
    app: Starlette,
    levels: list[str],
    background: Callable[[httpx.AsyncClient], Coroutine[Any, Any, None]] | None = None,
    target: Target = TARGET,
) -> Report:
    async with _flow_http(flow) as fhttp:
        task = asyncio.create_task(background(fhttp)) if background else None
        transport = httpx.ASGITransport(app=app)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
                return await run_suite(http, target, levels, flow, FLOW_URL)
        finally:
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


# -- async ---------------------------------------------------------------------------------


def _async_app(flow: FlowStub, fault: str = "") -> Starlette:
    seen: dict[str, dict[str, Any]] = {}
    pending: set[asyncio.Task[None]] = set()

    async def deliver(callback: dict[str, Any], value: Any) -> None:
        await asyncio.sleep(0.05)
        async with _flow_http(flow) as fhttp:
            for _ in range(2 if fault == "double_callback" else 1):
                await fhttp.post(
                    callback["url"].removeprefix(FLOW_URL),
                    json={"status": "succeeded", "output": {"value": value}},
                    headers={"Authorization": "Bearer " + callback["token"]},
                )

    async def echo(request: Request) -> JSONResponse:
        call = await request.json()
        key = call["idempotency_key"]
        if key in seen:
            return JSONResponse(seen[key], 202)
        answer = {"status": "accepted", "execution_id": call["execution_id"]}
        if fault == "sync":
            return JSONResponse({"status": "succeeded", "output": {}, "execution_id": "e"})
        seen[key] = answer
        if fault != "no_callback":
            task = asyncio.create_task(deliver(call["callback"], call["input"]))
            pending.add(task)
            task.add_done_callback(pending.discard)
        return JSONResponse(answer, 202)

    return Starlette(routes=[Route("/v1/actions/echo", echo, methods=["POST"])])


@pytest.mark.parametrize(
    ("fault", "failed"),
    [
        ("", set()),
        ("sync", {"async_accepted", "async_callback", "async_single_answer"}),
        ("no_callback", {"async_callback", "async_single_answer"}),
        ("double_callback", {"async_single_answer"}),
    ],
)
def test_async_level(fault: str, failed: set[str]) -> None:
    async def go() -> Report:
        flow = FlowStub()
        return await _with_provider(flow, _async_app(flow, fault), ["async"])

    report = asyncio.run(go())
    assert report.failed() == failed, report.results


def test_flow_levels_without_flow_side_fail() -> None:
    async def go() -> Report:
        transport = httpx.ASGITransport(app=badprovider.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, TARGET, ["async", "stream"])

    report = asyncio.run(go())
    assert not report.passed
    assert all("--flow-listen" in r.detail for r in report.results)


# -- back channel ---------------------------------------------------------------------------


def _edge(fault: str = "") -> Callable[[httpx.AsyncClient], Coroutine[Any, Any, None]]:
    async def loop(fhttp: httpx.AsyncClient) -> None:
        client = FlowClient(fhttp, "edge", "dev-1", "sha256:" + "0" * 64)
        await client.open()
        auth = {"Authorization": f"Bearer {client.token}"}
        while True:
            r = await fhttp.get("/provider/v1/actions", params={"max": 5, "wait": 1}, headers=auth)
            for job in r.json()["jobs"]:
                data = job["call"]["input"]
                if isinstance(data, dict) and "value" in data:
                    answer: dict[str, Any] = {"status": "succeeded", "output": data}
                else:
                    cls = "permanent" if fault == "wrong_class" else "invalid_input"
                    answer = {"status": "failed", "error": {"class": cls}}
                await fhttp.post(
                    f"/provider/v1/actions/{job['id']}/result", json=answer, headers=auth
                )

    return loop


@pytest.mark.parametrize(
    ("fault", "failed"), [("", set()), ("wrong_class", {"back_channel_invalid"})]
)
def test_back_channel_level(fault: str, failed: set[str]) -> None:
    async def go() -> Report:
        flow = FlowStub()
        return await _with_provider(flow, Starlette(), ["back_channel"], _edge(fault))

    report = asyncio.run(go())
    assert report.failed() == failed, report.results


def test_back_channel_without_session_fails() -> None:
    async def go() -> Report:
        flow = FlowStub()
        return await _with_provider(
            flow, Starlette(), ["back_channel"], target=Target(action="echo", wait_s=0.2)
        )

    assert asyncio.run(go()).failed() == {
        "back_channel_session",
        "back_channel_job",
        "back_channel_invalid",
    }


# -- stream ---------------------------------------------------------------------------------


def _streamer(fault: str = "") -> Callable[[httpx.AsyncClient], Coroutine[Any, Any, None]]:
    async def loop(fhttp: httpx.AsyncClient) -> None:
        async def no_wait(_: float) -> None:
            await asyncio.sleep(0.05)

        client = FlowClient(fhttp, "stream", "i-1", "sha256:" + "0" * 64, sleep=no_wait)
        await client.open()
        listing = await client.subscriptions()
        epoch = listing["subscriptions"][0]["epoch"]
        counter = itertools.count()

        async def heartbeat() -> None:
            nonlocal epoch
            revision = listing["revision"]
            while True:
                fresh = await client.subscriptions(wait_s=0.2, revision=revision)
                revision = fresh["revision"]
                if fault != "ignore_epoch":
                    epoch = fresh["subscriptions"][0]["epoch"]

        beat = asyncio.create_task(heartbeat())
        try:
            while True:
                n = next(counter)
                event = {
                    "specversion": "1.0",
                    "id": f"e-{n}",
                    "source": "urn:conformance",
                    "type": "x.demo.tick.v1",
                    "data": {"n": n},
                }
                if fault == "drop_on_429":
                    await fhttp.post(
                        "/provider/v1/events",
                        json={"subscription": SUBSCRIPTION, "epoch": epoch, "events": [event]},
                        headers={"Authorization": f"Bearer {client.token}"},
                    )
                else:
                    with contextlib.suppress(StaleLeaseError):
                        await client.deliver(SUBSCRIPTION, epoch, [event])
                await asyncio.sleep(0.05)
        finally:
            beat.cancel()

    return loop


@pytest.mark.parametrize(
    ("fault", "failed"),
    [
        ("", set()),
        ("drop_on_429", {"stream_backpressure"}),
        ("ignore_epoch", {"stream_takeover"}),
    ],
)
def test_stream_level(fault: str, failed: set[str]) -> None:
    async def go() -> Report:
        flow = FlowStub(trigger="tick", heartbeat_interval_s=0.3, retry_after_s=0)
        return await _with_provider(flow, Starlette(), ["stream"], _streamer(fault))

    report = asyncio.run(go())
    assert report.failed() == failed, report.results


def test_stub_refuses_wrong_tokens_and_unknown_jobs() -> None:
    async def go() -> None:
        flow = FlowStub(provider="p1")
        async with _flow_http(flow) as fhttp:
            assert (
                await fhttp.post("/provider/v1/sessions", json={"provider": "p2"})
            ).status_code == 400
            for path in ("/provider/v1/subscriptions", "/provider/v1/actions"):
                assert (await fhttp.get(path)).status_code == 401
            assert (await fhttp.post("/provider/v1/events", json={})).status_code == 401
            assert (await fhttp.post("/provider/v1/actions/x/result", json={})).status_code == 401
            cb, _ = flow.open_callback()
            r = await fhttp.post(
                f"/provider/v1/callbacks/{cb}", json={}, headers={"Authorization": "Bearer no"}
            )
            assert r.status_code == 403
            client = FlowClient(fhttp, "p1", "i", "sha256:" + "0" * 64)
            await client.open()
            auth = {"Authorization": f"Bearer {client.token}"}
            assert (
                await fhttp.post("/provider/v1/actions/x/result", json={}, headers=auth)
            ).status_code == 404
            bad = await fhttp.post("/provider/v1/events", json={"events": 1}, headers=auth)
            assert bad.status_code == 400

    asyncio.run(go())


def test_cli_requires_the_flow_side_for_flow_levels() -> None:

    with pytest.raises(SystemExit) as exc:
        conformance.main(["http://127.0.0.1:9", "--level", "stream"])
    assert exc.value.code == 2  # noqa: PLR2004


# -- signatures of the in-memory Flow side (SE-91, P-28, T-39) ----------------------------


def test_stub_checks_signature_window_and_replay() -> None:
    secret = b"s" * 32
    flow = FlowStub(provider="demo", signing=SigningKeys(secrets=(secret,)))
    body = {"provider": "demo", "instance": "i1", "contracts": ["v1alpha"]}

    async def go() -> None:
        signed = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=flow.app()),
            base_url=FLOW_URL,
            auth=SigningAuth(secret=secret),
        )
        async with signed, _flow_http(flow) as plain:
            ok = await signed.post("/provider/v1/sessions", json=body)
            assert ok.status_code == 201
            assert (await plain.post("/provider/v1/sessions", json=body)).status_code == 401
            # The same message again: replay.
            again = await plain.post(
                "/provider/v1/sessions",
                content=ok.request.content,
                headers={k: v for k, v in ok.request.headers.items() if k.startswith("webhook-")},
            )
            assert again.status_code == 401
            # Outside the time window.
            stale = httpx.AsyncClient(
                transport=httpx.ASGITransport(app=flow.app()),
                base_url=FLOW_URL,
                auth=SigningAuth(secret=secret, clock=lambda: time.time() - 3600),
            )
            async with stale:
                assert (await stale.post("/provider/v1/sessions", json=body)).status_code == 401
        assert flow.signature_failures == ["missing", "replay", "timestamp"]

    asyncio.run(go())
