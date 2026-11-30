"""Trace context and span export (OP-29, B-20; ADR 0081).

W3C Trace Context for ``traceparent``; spans leave the process only when an
OTLP endpoint is configured (default off) and carry no payload.
"""

from __future__ import annotations

import asyncio
import json
import re
import ssl
from pathlib import Path
from typing import Any

import httpx
import pytest
from tls_support import Pki

from papaia_flow_contract import tracing as t

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"


def test_traceparent_round_trip() -> None:
    ctx = t.TraceContext.parse(f"00-{TRACE}-{SPAN}-01")
    assert ctx is not None
    assert (ctx.trace_id, ctx.span_id, ctx.sampled) == (TRACE, SPAN, True)
    assert ctx.header == f"00-{TRACE}-{SPAN}-01"


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        f"00-{'0' * 32}-{SPAN}-01",  # all-zero trace id
        f"00-{TRACE}-{'0' * 16}-01",  # all-zero span id
        f"ff-{TRACE}-{SPAN}-01",  # forbidden version
        f"00-{TRACE.upper()}-{SPAN}-01",  # upper case
        f"00-{TRACE}-{SPAN}-01-extra",
        "garbage",
    ],
)
def test_invalid_traceparent_is_ignored(value: str | None) -> None:
    assert t.TraceContext.parse(value) is None


def test_a_child_keeps_the_trace_and_gets_a_new_span() -> None:
    root = t.TraceContext.new()
    child = root.child()
    assert child.trace_id == root.trace_id
    assert child.span_id != root.span_id
    assert t.TraceContext.parse(child.header) == child


def test_continue_or_start() -> None:
    given = t.TraceContext.continue_or_start(f"00-{TRACE}-{SPAN}-01")
    assert given.trace_id == TRACE
    assert given.span_id != SPAN  # the span of this hop, child of the caller's
    fresh = t.TraceContext.continue_or_start("nonsense")
    assert fresh.trace_id != TRACE


class Collector:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/traces"
        assert request.headers["content-type"] == "application/json"
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, json={})


def _tracer(collector: Collector, **kw: Any) -> t.Tracer:
    http = httpx.AsyncClient(transport=httpx.MockTransport(collector.handler))
    exporter = t.OtlpExporter(http, "https://otel.example.org:4318", **kw)
    return t.Tracer("flow-worker", exporter)


def test_spans_are_exported_as_otlp_json() -> None:
    collector = Collector()
    tracer = _tracer(collector)
    parent = t.TraceContext.parse(f"00-{TRACE}-{SPAN}-01")
    assert parent is not None
    with tracer.span(
        "flow.step", parent, kind=t.CLIENT, attributes={"flow.step_type": "http"}
    ) as span:
        span.set("flow.outcome", "ok")
    asyncio.run(tracer.flush())
    (body,) = collector.bodies
    (resource,) = body["resourceSpans"]
    assert {"key": "service.name", "value": {"stringValue": "flow-worker"}} in resource["resource"][
        "attributes"
    ]
    (scope,) = resource["scopeSpans"]
    (exported,) = scope["spans"]
    assert exported["traceId"] == TRACE
    assert exported["parentSpanId"] == SPAN
    assert exported["name"] == "flow.step"
    assert exported["kind"] == t.CLIENT
    assert int(exported["endTimeUnixNano"]) >= int(exported["startTimeUnixNano"])
    assert {"key": "flow.outcome", "value": {"stringValue": "ok"}} in exported["attributes"]


def test_a_failed_span_carries_the_error_status() -> None:
    collector = Collector()
    tracer = _tracer(collector)
    with pytest.raises(RuntimeError), tracer.span("flow.step", None):
        raise RuntimeError("boom")
    asyncio.run(tracer.flush())
    (span,) = collector.bodies[0]["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert span["status"]["code"] == t.STATUS_ERROR
    # Only the class of the error, never its text (it may carry payload).
    assert "boom" not in json.dumps(span)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("flow.input", "x"),  # not an allowed key
        ("flow.step_type", "Rechnung von Herrn Maier"),  # free text
        ("flow.workflow", "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9"),  # person id
        ("flow.run_id", 1.5),
    ],
)
def test_attributes_carry_no_payload_or_person(key: str, value: Any) -> None:
    tracer = t.Tracer("flow-api", None)
    with pytest.raises(t.AttributeRefusedError), tracer.span("x", None) as span:
        span.set(key, value)


def test_without_an_endpoint_nothing_leaves_the_process() -> None:
    tracer = t.Tracer("flow-api", None)
    with tracer.span("x", None) as span:
        assert t.TraceContext.parse(span.context.header) == span.context
    assert asyncio.run(tracer.flush()) == 0


def test_the_endpoint_must_use_tls() -> None:
    http = httpx.AsyncClient()
    with pytest.raises(ValueError, match="https"):
        t.OtlpExporter(http, "http://otel.example.org:4318")
    asyncio.run(http.aclose())


def test_from_env_is_off_by_default() -> None:
    assert t.from_env({}, "flow-api").exporter is None
    on = t.from_env({"FLOW_OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel:4318"}, "flow-api")
    assert on.exporter is not None


def test_the_export_trusts_the_configured_ca_and_no_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0098: a collector with a certificate of the operator's CA is
    reached with FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE; a proxy of the
    environment (a provider's HTTPS_PROXY) is not used."""
    pki = Pki.create(tmp_path)
    files = pki.server("collector")
    paths: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = int(re.search(rb"(?i)content-length: (\d+)", head)[1])  # type: ignore[index]
        await reader.readexactly(length)
        paths.append(head.split(b" ")[1])
        writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    async def export(env: dict[str, str]) -> int:
        tracer = t.from_env(env, "provider-files")
        with tracer.span("x", None):
            pass
        assert tracer.exporter is not None
        try:
            return await tracer.flush()
        finally:
            await tracer.exporter.http.aclose()

    async def body() -> tuple[int, int]:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(files.cert, files.key)
        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
        port = server.sockets[0].getsockname()[1]
        endpoint = {"FLOW_OTEL_EXPORTER_OTLP_ENDPOINT": f"https://localhost:{port}"}
        try:
            trusted = await export(
                {**endpoint, "FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE": str(pki.ca_file("service"))}
            )
            untrusted = await export(endpoint)
        finally:
            server.close()
        return trusted, untrusted

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    assert asyncio.run(body()) == (1, 0)
    assert paths == [b"/v1/traces"]
    with pytest.raises(FileNotFoundError):
        t.from_env(
            {
                "FLOW_OTEL_EXPORTER_OTLP_ENDPOINT": "https://otel:4318",
                "FLOW_OTEL_EXPORTER_OTLP_CERTIFICATE": str(tmp_path / "missing.pem"),
            },
            "flow-api",
        )


def test_a_full_queue_drops_spans_instead_of_blocking() -> None:
    collector = Collector()
    tracer = _tracer(collector, max_queue=2)
    for _ in range(5):
        with tracer.span("x", None):
            pass
    assert tracer.exporter is not None
    assert tracer.exporter.dropped == 3  # noqa: PLR2004
    assert asyncio.run(tracer.flush()) == 2  # noqa: PLR2004


def test_an_unreachable_collector_loses_the_batch_but_not_the_process() -> None:
    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    http = httpx.AsyncClient(transport=httpx.MockTransport(down))
    tracer = t.Tracer("flow-api", t.OtlpExporter(http, "https://otel:4318"))
    with tracer.span("x", None):
        pass
    assert asyncio.run(tracer.flush()) == 0
    assert tracer.exporter is not None
    assert tracer.exporter.failed == 1
