"""``/metrics`` and spans of every Flow process (OP-27, OP-29, B-20; ADR 0081).

No database needed: listener configuration, the HTTP instrumentation of API
and ingress, the step metrics of the worker and the ``traceparent`` the
worker sends to the provider.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_metrics import parse
from trace_contract_support import Collector

from papaia_flow_contract import tracing
from papaia_flow_contract.metrics import Registry
from papaia_flow_engine.retry import Outcome
from papaia_flow_sdk import TELEMETRY
from papaia_flow_services.observability import FreezeWatch, HttpTelemetry, Telemetry
from papaia_flow_services.provider_host import provider_telemetry
from papaia_flow_services.worker import ProviderCaller, RemoteWorker, StepResult

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
PARENT = f"00-{TRACE}-00f067aa0ba902b7-01"
TOKEN = "m" * 40


def _token(tmp_path: Path) -> Path:
    path = tmp_path / "metrics.token"
    path.write_text(TOKEN + "\n")
    return path


def test_metrics_listener_is_off_without_a_port() -> None:
    tel = Telemetry.from_env({}, "flow-api")
    assert tel.server() is None
    assert tel.tracer.exporter is None


def test_a_metrics_port_needs_the_token_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="FLOW_METRICS_TOKEN_FILE"):
        Telemetry.from_env({"FLOW_METRICS_PORT": "9464"}, "flow-api")
    short = tmp_path / "short"
    short.write_text("x")
    with pytest.raises(ValueError, match="32"):
        Telemetry.from_env(
            {"FLOW_METRICS_PORT": "9464", "FLOW_METRICS_TOKEN_FILE": str(short)}, "flow-api"
        )
    tel = Telemetry.from_env(
        {"FLOW_METRICS_PORT": "9464", "FLOW_METRICS_TOKEN_FILE": str(_token(tmp_path))},
        "flow-api",
    )
    server = tel.server()
    assert server is not None
    assert server.config.port == 9464  # noqa: PLR2004


def test_the_otlp_export_follows_the_environment() -> None:
    tel = Telemetry.from_env({"FLOW_OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel:4318"}, "flow-api")
    assert tel.tracer.exporter is not None
    assert tel.tracer.service == "flow-api"


def _app(seen: list[tracing.TraceContext | None]) -> Starlette:
    async def ok(_request: Request) -> Response:
        seen.append(tracing.current())
        return JSONResponse({"ok": True})

    async def boom(_request: Request) -> Response:
        return JSONResponse({"error": "x"}, status_code=503)

    return Starlette(routes=[Route("/ok", ok), Route("/boom", boom)])


def test_http_requests_are_counted_by_code_class_and_traced() -> None:
    collector = Collector()
    exporter = tracing.OtlpExporter(collector.http, "https://otel:4318")
    tel = Telemetry("flow-api", Registry(), tracing.Tracer("flow-api", exporter))
    seen: list[tracing.TraceContext | None] = []
    app = HttpTelemetry(_app(seen), tel)

    async def go() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow") as c:
            await c.get("/ok", headers={"traceparent": PARENT})
            await c.get("/ok", headers={"traceparent": "garbage"})
            await c.get("/boom")
        await tel.tracer.flush()

    asyncio.run(go())
    assert collector.bodies == []  # the use of pages is no trace (ADR 0237)
    samples = parse(asyncio.run(tel.registry.render()))
    assert samples['flow_http_requests_total{code_class="2xx",service="flow-api"}'] == 2  # noqa: PLR2004
    assert samples['flow_http_requests_total{code_class="5xx",service="flow-api"}'] == 1
    assert samples['flow_http_request_seconds_count{service="flow-api"}'] == 3  # noqa: PLR2004
    first, second = seen
    assert first is not None and first.trace_id == TRACE  # continued
    assert second is not None and second.trace_id != TRACE  # invalid header: new trace
    assert tracing.current() is None  # reset after the request


def test_entry_points_count_by_code_and_time_successes_only() -> None:
    # ADR 0110: availability per entry point by status code; latency of
    # successful answers only, so slow failures do not hide in the histogram.
    tel = Telemetry("flow-ingress", Registry(), tracing.Tracer("flow-ingress"))
    app = HttpTelemetry(_app([]), tel)

    async def go() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow") as c:
            await c.get("/ok")
            await c.get("/boom")
            await c.get("/missing")

    asyncio.run(go())
    samples = parse(asyncio.run(tel.registry.render()))
    assert samples['flow_http_responses_total{code="200",service="flow-ingress"}'] == 1
    assert samples['flow_http_responses_total{code="503",service="flow-ingress"}'] == 1
    assert samples['flow_http_responses_total{code="404",service="flow-ingress"}'] == 1
    assert samples['flow_http_success_seconds_count{service="flow-ingress"}'] == 1


class _Control:
    """The worker protocol of flow-control, reduced to what run_step needs."""

    def __init__(self) -> None:
        self.reports: list[dict[str, Any]] = []

    async def post(self, path: str, body: dict[str, Any], limit_s: float = 10.0) -> Any:
        if path == "report":
            self.reports.append(body)
        if path == "heartbeat":
            await asyncio.sleep(3600)
        return None


def _step(traceparent: str | None) -> dict[str, Any]:
    deadline = (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=30)).isoformat()
    step: dict[str, Any] = {
        "proof": "p",
        "call": {
            "type": "files/read@1",
            "config": {"input": {"path": "a.txt"}},
            "run_id": 7,
            "step_id": "read",
            "attempt": 1,
            "idempotency_key": "k-1",
        },
        "deadline": deadline,
        "target": {
            "provider": "files",
            "endpoint": "https://files.provider",
            "reach": "direct",
            "trust": "platform",
            "async_actions": [],
        },
    }
    if traceparent is not None:
        step["traceparent"] = traceparent
    return step


def test_the_worker_counts_steps_and_passes_the_trace_to_the_provider() -> None:
    seen: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"status": "succeeded", "output": {"ok": 1}})

    tel = Telemetry("flow-worker", Registry(), tracing.Tracer("flow-worker"))
    control = _Control()

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as http:
            caller = ProviderCaller(control=control, http=http)  # type: ignore[arg-type]
            worker = RemoteWorker(control, caller, telemetry=tel)  # type: ignore[arg-type]
            await worker.run_step(_step(PARENT))
            await worker.run_step(_step(None))

    asyncio.run(go())
    first, second = (tracing.TraceContext.parse(r.headers.get("traceparent")) for r in seen)
    assert first is not None and first.trace_id == TRACE
    assert first.span_id != PARENT.split("-")[2]  # the span of the step
    assert second is not None and second.trace_id != TRACE
    assert all(json.loads(r.read())["input"] == {"path": "a.txt"} for r in seen)
    samples = parse(asyncio.run(tel.registry.render()))
    key = 'flow_steps_total{outcome="ok",step_type="files/read"}'
    assert samples[key] == 2  # noqa: PLR2004
    assert samples['flow_step_seconds_count{outcome="ok"}'] == 2  # noqa: PLR2004
    assert [r["outcome"] for r in control.reports] == ["ok", "ok"]


def test_a_local_step_type_is_counted_without_a_provider() -> None:
    tel = Telemetry("flow-worker", Registry(), tracing.Tracer("flow-worker"))

    async def notify(_call: dict[str, Any]) -> StepResult:
        return StepResult(Outcome.PERMANENT, {"class": "x"})

    control = _Control()
    worker = RemoteWorker(
        control,  # type: ignore[arg-type]
        ProviderCaller(control=control, http=None),  # type: ignore[arg-type]
        local={"notify": notify},
        telemetry=tel,
    )
    step = _step(None)
    step["call"]["type"] = "notify@1"
    asyncio.run(worker.run_step(step))
    samples = parse(asyncio.run(tel.registry.render()))
    assert samples['flow_steps_total{outcome="permanent",step_type="notify"}'] == 1


def test_a_freeze_is_measured_on_the_monotonic_clock() -> None:
    reg = Registry()
    watch = FreezeWatch(reg)
    assert watch.observe(100.0, 101.2) is None  # a normal tick
    assert watch.observe(200.0, 321.0) == pytest.approx(120.0)  # docker pause, 2 minutes
    samples = parse(asyncio.run(reg.render()))
    assert samples["flow_freeze_seconds"] == pytest.approx(120.0)
    assert samples["flow_freezes_total"] == 1


def test_every_process_has_the_freeze_gauge() -> None:
    tel = Telemetry.from_env({}, "flow-control")
    assert "flow_freeze_seconds" in tel.registry.metrics


def test_the_provider_host_serves_the_sdk_registry(tmp_path: Path) -> None:
    env = {"FLOW_METRICS_PORT": "9464", "FLOW_METRICS_TOKEN_FILE": str(_token(tmp_path))}
    before = TELEMETRY.tracer
    try:
        tel = provider_telemetry(env)
        assert tel.registry is TELEMETRY.registry
        assert "flow_provider_actions_total" in tel.registry.metrics
        assert "flow_freeze_seconds" in tel.registry.metrics
        assert TELEMETRY.tracer is tel.tracer
        assert tel.tracer.service == "flow-provider"  # whichever provider it is
    finally:
        TELEMETRY.tracer = before
