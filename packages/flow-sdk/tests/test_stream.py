"""Stream bridge of the SDK (AR-52 to AR-55, AR-63, AR-64, GW-56): a stream
trigger written with the decorators passes the conformance level ``stream``,
restarts from the confirmed marker, compacts at the source and holds the
source while the buffer is full."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette

from papaia_flow_sdk import FlowClient
from papaia_flow_sdk.conformance import Report, Target, run_suite
from papaia_flow_sdk.flow_stub import FlowStub
from papaia_flow_sdk.provider import Item, Provider, Subscription
from papaia_flow_sdk.stream import StreamBridge

FLOW_URL = "http://flow.test"

ticker = Provider("ticker", vendor="example")


@dataclass
class TickConfig:
    every_ms: int = 20
    limit: int | None = None


@dataclass
class Tick:
    n: int


@ticker.stream_trigger(event_type="example.ticker.tick.v1", title="Tick")
async def tick(sub: Subscription[TickConfig]) -> AsyncIterator[Item[Tick]]:
    start = int(sub.position or 0)
    for n in itertools.count(start + 1):
        if sub.config.limit is not None and n > sub.config.limit:
            return
        yield Item(Tick(n), id=f"tick-{n}", position=str(n))
        await asyncio.sleep(sub.config.every_ms / 1000)


meter = Provider("meter", vendor="example")
READINGS: list[float] = []


@dataclass
class MeterConfig:
    topic: str


@meter.stream_trigger(event_type="example.meter.reading.v1", compaction=True, event_id_choice=True)
async def reading(sub: Subscription[MeterConfig]) -> AsyncIterator[Item[dict[str, Any]]]:
    for value in READINGS:
        yield Item({"topic": sub.config.topic, "value": value}, key=sub.config.topic)


def _client(flow: FlowStub, instance: str = "i-1") -> FlowClient:
    async def short(_s: float) -> None:
        await asyncio.sleep(0.02)

    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url=FLOW_URL)
    return FlowClient(http, "ticker", instance, "sha256:" + "0" * 64, sleep=short)


async def _bridge(
    flow: FlowStub, provider: Provider, until: Any, buffer_dir: Path | None = None
) -> StreamBridge:
    bridge = StreamBridge(provider, _client(flow), buffer_dir=buffer_dir, max_wait_s=0.3)
    stop = asyncio.Event()
    task = asyncio.create_task(bridge.run(stop))
    try:
        assert await flow.until(until, 5.0)
    finally:
        stop.set()
        flow.take_over()  # wakes the long poll
        await asyncio.wait_for(task, 5.0)
    return bridge


def test_stream_trigger_passes_the_stream_level() -> None:
    async def go() -> Report:
        flow = FlowStub(trigger="tick", heartbeat_interval_s=0.3, retry_after_s=0)
        stop = asyncio.Event()
        bridge = StreamBridge(ticker, _client(flow), max_wait_s=0.3)
        task = asyncio.create_task(bridge.run(stop))
        try:
            transport = httpx.ASGITransport(app=Starlette())
            async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
                return await run_suite(http, Target(wait_s=5), ["stream"], flow, FLOW_URL)
        finally:
            stop.set()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, 5.0)

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]
    assert {r.name for r in report.results} >= {"stream_backpressure", "stream_takeover"}


def test_restart_from_the_confirmed_marker() -> None:
    async def go() -> None:
        flow = FlowStub(
            trigger="tick", trigger_config={"every_ms": 1, "limit": 30}, heartbeat_interval_s=0.3
        )
        await _bridge(flow, ticker, lambda: int(flow.position or 0) >= 10)
        assert flow.position is not None
        first = int(flow.position)
        # A new instance after a hard abort: it reads the marker from the lease.
        await _bridge(flow, ticker, lambda: flow.position == "30")
        ids = [eid for d in flow.deliveries for eid in d.ids if d.status == 200]
        accepted = sorted(int(i.split("-")[1]) for i in flow.accepted)
        assert accepted == list(range(1, 31))  # nothing lost
        # The second instance started after the marker, not at the beginning.
        assert ids.count("tick-1") == 1 and first >= 10

    asyncio.run(go())


def test_compaction_and_assigned_ids_at_the_source() -> None:
    READINGS[:] = [20.0, 20.1, 20.2, 21.0, 21.05, 30.0]

    async def go() -> None:
        flow = FlowStub(
            trigger="reading",
            trigger_config={
                "topic": "hall/1",
                "filter": {"deadband": 0.5},
                "value_path": "value",
                "event_id": "content_hash",
            },
            heartbeat_interval_s=0.3,
        )
        await _bridge(flow, meter, lambda: len(flow.accepted) >= 3)
        values = sorted(e["data"]["value"] for _, e in flow.accepted.values())
        assert values == [20.0, 21.0, 30.0]
        assert all(i.startswith("sha256:") for i in flow.accepted)

    asyncio.run(go())


def test_disk_buffer_holds_events_while_flow_refuses(tmp_path: Path) -> None:
    async def go() -> None:
        flow = FlowStub(
            trigger="tick",
            trigger_config={"every_ms": 1, "limit": 20},
            heartbeat_interval_s=0.3,
            retry_after_s=0,
            throttle=1000,
        )
        bridge = StreamBridge(ticker, _client(flow), buffer_dir=tmp_path, max_wait_s=0.3)
        stop = asyncio.Event()
        task = asyncio.create_task(bridge.run(stop))
        assert await flow.until(lambda: "conformance" in bridge.running, 3.0)
        run = bridge.running["conformance"]
        assert await flow.until(lambda: len(run.buffer) == 20, 3.0)
        assert (tmp_path / "conformance.sqlite").exists() and not flow.accepted
        flow.throttle = 0
        assert await flow.until(lambda: len(flow.accepted) == 20, 5.0)
        stop.set()
        flow.take_over()
        await asyncio.wait_for(task, 5.0)

    asyncio.run(go())


def test_invalid_subscription_config_is_reported_not_run() -> None:
    async def go() -> StreamBridge:
        flow = FlowStub(trigger="tick", trigger_config={"every_ms": "soon"})
        bridge = StreamBridge(ticker, _client(flow), max_wait_s=0.2)
        await bridge.client.open()
        await bridge.heartbeat()
        return bridge

    bridge = asyncio.run(go())
    assert "conformance" in bridge.errors and not bridge.running
