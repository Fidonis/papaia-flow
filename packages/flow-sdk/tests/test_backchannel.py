"""Back channel of the SDK (AR-61): a provider without inbound connections
passes the conformance level ``back_channel`` through :class:`BackChannel`."""

from __future__ import annotations

import asyncio
import contextlib

import httpx
from starlette.applications import Starlette
from test_provider import provider

from papaia_flow_sdk import FlowClient
from papaia_flow_sdk.backchannel import BackChannel
from papaia_flow_sdk.conformance import Report, Target, run_suite
from papaia_flow_sdk.flow_stub import FlowStub

FLOW_URL = "http://flow.test"


def test_back_channel_level_passes() -> None:
    async def go() -> Report:
        flow = FlowStub()
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url=FLOW_URL)
        client = FlowClient(http, "demo", "edge-1", "sha256:" + "0" * 64)
        stop = asyncio.Event()
        channel = BackChannel(client, provider.app(), wait_s=0.2)
        task = asyncio.create_task(channel.run(stop))
        try:
            transport = httpx.ASGITransport(app=Starlette())
            async with httpx.AsyncClient(transport=transport, base_url="http://edge") as edge:
                target = Target(
                    action="echo", input={"value": "v-{n}"}, invalid_input={"value": 5}, wait_s=5
                )
                return await run_suite(edge, target, ["back_channel"], flow, FLOW_URL)
        finally:
            stop.set()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, 5.0)

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]
    assert len(report.results) == 3
