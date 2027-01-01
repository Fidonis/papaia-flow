"""Metrics and spans of a provider (OP-27, OP-29, OP-87; ADR 0081).

The provider continues the trace of the worker's ``traceparent`` and counts
its actions by outcome and its events by delivery outcome, with the same
label rules as Flow's own services.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

import httpx
import pytest
from trace_contract_support import Collector, conforming

from papaia_flow_contract_core import tracing
from papaia_flow_contract_core.metrics import Registry
from papaia_flow_sdk import (
    ActionFailure,
    Buffer,
    BufferFullError,
    FlowClient,
    ProviderTelemetry,
    provider_app,
)
from papaia_flow_sdk.badprovider import MANIFEST

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
PARENT = f"00-{TRACE}-00f067aa0ba902b7-01"


def _call(key: str, data: Any) -> dict[str, Any]:
    return {
        "execution_id": "e-" + key,
        "idempotency_key": key,
        "deadline": (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=10)).isoformat(),
        "input": data,
    }


def test_an_action_continues_the_trace_and_is_counted() -> None:
    collector = Collector()
    exporter = tracing.OtlpExporter(collector.http, "https://otel:4318")
    tel = ProviderTelemetry(Registry(), tracing.Tracer("flow-provider", exporter))

    async def echo(data: Any, _call: dict[str, Any]) -> Any:
        if data.get("fail"):
            raise ActionFailure(data["fail"], "no")
        return {"echo": data}

    app = provider_app(MANIFEST, actions={"echo": echo}, telemetry=tel)

    async def go() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://p") as c:
            for key, data in (("a", {"x": 1}), ("b", {"fail": "forbidden"})):
                r = await c.post(
                    "/v1/actions/echo",
                    json=_call(key, data),
                    headers={
                        "Idempotency-Key": key,
                        "traceparent": PARENT,
                        "x-papaia-flow-own-trace": "1",
                    },
                )
                assert r.status_code == 200  # noqa: PLR2004
            # No mark: it may be the trace of a caller. No trace: a delivery or
            # a test run. Neither is exported, both are answered.
            unmarked: list[dict[str, str]] = [
                {"traceparent": PARENT},
                {"traceparent": PARENT, "x-papaia-flow-own-trace": "0"},
                {},
            ]
            for n, headers in enumerate(unmarked):
                r = await c.post(
                    "/v1/actions/echo",
                    json=_call(f"c{n}", {}),
                    headers={"Idempotency-Key": f"c{n}", **headers},
                )
                assert r.status_code == 200  # noqa: PLR2004
        await tel.tracer.flush()

    asyncio.run(go())
    lines = tel.registry.metrics["flow_provider_actions_total"].lines()
    assert 'flow_provider_actions_total{action="echo",outcome="succeeded"} 4' in lines
    assert 'flow_provider_actions_total{action="echo",outcome="forbidden"} 1' in lines
    spans = conforming(collector.bodies)
    assert {s["traceId"] for s in spans} == {TRACE}
    assert {s["parentSpanId"] for s in spans} == {PARENT.split("-")[2]}
    assert {s["service"] for s in spans} == {"flow-provider"}
    common = {"papaia.mode": "quality", "flow.provider": "reference", "flow.action": "echo"}
    assert [s["attributes"] for s in spans] == [
        {**common, "papaia.outcome": "ok"},
        {**common, "papaia.outcome": "refused", "error.type": "forbidden"},
    ]


def test_events_are_counted_delivered_throttled_and_refused_by_a_full_buffer() -> None:
    tel = ProviderTelemetry(Registry(), tracing.Tracer("provider-bad"))
    answers = iter([429, 200])

    def flow(request: httpx.Request) -> httpx.Response:
        status = next(answers)
        if status == 429:  # noqa: PLR2004
            return httpx.Response(429, headers={"retry-after": "1"})
        return httpx.Response(
            200,
            json={
                "results": [{"id": "1", "status": "accepted"}, {"id": "2", "status": "duplicate"}]
            },
        )

    async def no_sleep(_s: float) -> None:
        return None

    async def go() -> None:
        http = httpx.AsyncClient(transport=httpx.MockTransport(flow), base_url="http://flow")
        client = FlowClient(http, "bad", "i1", "sha256:" + "0" * 64, sleep=no_sleep, telemetry=tel)
        client.token = "t"
        await client.deliver("s1", 1, [{"id": "1"}, {"id": "2"}])
        await http.aclose()

    asyncio.run(go())
    buffer = Buffer(max_events=1, telemetry=tel)
    buffer.add({"id": "3"})
    with pytest.raises(BufferFullError):
        buffer.add({"id": "4"})
    lines = tel.registry.metrics["flow_provider_events_total"].lines()
    assert 'flow_provider_events_total{outcome="throttled"} 2' in lines
    assert 'flow_provider_events_total{outcome="accepted"} 1' in lines
    assert 'flow_provider_events_total{outcome="duplicate"} 1' in lines
    assert 'flow_provider_events_total{outcome="buffer_full"} 1' in lines
