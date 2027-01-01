"""Trace context and span export (OP-29, B-20; ADR 0081, ADR 0237).

W3C Trace Context for ``traceparent``; spans leave the process only when an
OTLP endpoint is configured (default off) and carry no payload.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import ssl
import traceback
from pathlib import Path
from typing import Any

import httpx
import pytest
from tls_support import Pki
from trace_contract_support import Collector, conforming, quality

from papaia_flow_contract import tracing as t

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"
PARENT = t.TraceContext(TRACE, SPAN)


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


def _tracer(collector: Collector, **kw: Any) -> t.Tracer:
    exporter = t.OtlpExporter(collector.http, "https://otel.example.org:4318", modes=quality, **kw)
    return t.Tracer("flow-worker", exporter)


def test_spans_are_exported_as_otlp_json() -> None:
    collector = Collector()
    tracer = _tracer(collector)
    with tracer.span(t.STEP, PARENT, t.CLIENT, {"flow.step_type": "http"}) as span:
        span.end("failed", "rate_limited")
    asyncio.run(tracer.flush())
    (exported,) = conforming(collector.bodies)
    assert exported["service"] == "flow-worker"
    assert exported["traceId"] == TRACE
    assert exported["parentSpanId"] == SPAN
    assert exported["name"] == "flow.step"
    assert exported["kind"] == t.CLIENT
    assert exported["status"]["code"] == t.STATUS_ERROR
    assert exported["attributes"] == {
        "papaia.mode": "quality",
        "papaia.outcome": "failed",
        "error.type": "rate_limited",
        "flow.step_type": "http",
    }


@pytest.mark.parametrize(
    ("error", "outcome"),
    [(RuntimeError("boom"), "failed"), (asyncio.CancelledError("boom"), "stopped")],
)
def test_an_error_is_recorded_by_its_class(error: BaseException, outcome: str) -> None:
    collector = Collector()
    tracer = _tracer(collector)
    with pytest.raises(type(error)), tracer.span(t.STEP, PARENT):
        raise error
    asyncio.run(tracer.flush())
    (span,) = conforming(collector.bodies)
    assert span["attributes"]["papaia.outcome"] == outcome
    assert span["attributes"]["error.type"] == type(error).__name__
    # Only the class of the error, never its text (it may carry payload).
    assert "boom" not in collector.text


@pytest.mark.parametrize(
    "value",
    [
        "Rechnung von Herrn Maier",  # free text
        "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9",  # person id
        "p-0123456789abcdef0",  # pseudonym
        "https://example.org",
        "invoice\n",
        "a" * 64,
        "",
        None,
        5,
    ],
)
def test_tel_06_a_value_that_is_no_code_is_sent_as_other(value: object) -> None:
    with t.Tracer("flow-api").span(t.STEP, PARENT) as span:
        span.set("flow.workflow", value)
    assert span.attributes["flow.workflow"] == "other"


def test_numbers_out_of_bounds_are_left_out_and_unknown_fields_refused() -> None:
    with t.Tracer("flow-api").span(t.STEP, PARENT) as span:
        for value in (0, 10_001, True, 1.5, "1", None):
            span.set("flow.attempt", value)
        assert span.attributes == {}
        for key in ("flow.input", "flow.run_id", "flow.folder", "gen_ai.input.messages"):
            with pytest.raises(t.AttributeRefusedError):
                span.set(key, "x")


def test_tel_03_only_spans_of_a_run_leave_the_process() -> None:
    collector = Collector()
    tracer = _tracer(collector)
    with tracer.span(t.ACTION, None):  # a delivery or a test run
        pass
    with pytest.raises(ValueError, match="trace contract"), tracer.span("flow.http", PARENT):
        pass
    assert asyncio.run(tracer.flush()) == 0
    assert collector.bodies == []


def test_without_an_endpoint_nothing_leaves_the_process() -> None:
    tracer = t.Tracer("flow-api", None)
    with tracer.span(t.STEP, PARENT) as span:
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
        tracer = t.from_env(env, "flow-provider")
        with tracer.span(t.STEP, PARENT):
            pass
        assert tracer.exporter is not None
        tracer.exporter.modes = quality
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


SECRET = "s3cr3t-" + "x" * 32


def test_the_secret_signs_in_and_is_never_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR 0237: the collector asks for HTTP Basic. Every library logs at
    DEBUG here, over a real connection."""
    pki = Pki.create(tmp_path)
    files = pki.server("collector")
    secret = tmp_path / "secret"
    secret.write_text(SECRET + "\n", encoding="ascii")
    heads: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        heads.append(await reader.readuntil(b"\r\n\r\n"))
        writer.write(b"HTTP/1.1 401 Unauthorized\r\ncontent-length: 0\r\nconnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    async def body() -> t.Tracer:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(files.cert, files.key)
        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
        port = server.sockets[0].getsockname()[1]
        env = {
            t.ENV_ENDPOINT: f"https://localhost:{port}",
            t.ENV_CERTIFICATE: str(pki.ca_file("service")),
            t.ENV_SECRET: str(secret),
        }
        tracer = t.from_env(env, "flow-worker")
        assert tracer.exporter is not None
        tracer.exporter.modes = quality
        with tracer.span(t.STEP, PARENT):
            pass
        assert await tracer.flush() == 0
        await tracer.exporter.http.aclose()
        server.close()
        return tracer

    with caplog.at_level(logging.DEBUG):
        tracer = asyncio.run(body())
    sent = base64.b64encode(f"flow:{SECRET}".encode()).decode()
    (head,) = heads
    assert f"authorization: basic {sent}".lower().encode() in head.lower()
    assert "span export refused: 401" in caplog.text
    for text in (caplog.text, repr(tracer), str([r.__dict__ for r in caplog.records])):
        assert SECRET not in text
        assert sent not in text


@pytest.mark.parametrize(
    ("variable", "content"),
    [
        (t.ENV_SECRET, None),  # not there: the collector was removed
        (t.ENV_SECRET, "short-secret"),
        (t.ENV_SECRET, "two words " * 5),
        (t.ENV_SECRET, "ä" * 40),
        (t.ENV_CERTIFICATE, None),
        (t.ENV_CERTIFICATE, "no certificate"),
    ],
)
def test_an_unusable_file_of_the_collector_switches_only_the_export_off(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, variable: str, content: str | None
) -> None:
    """ADR 0237: Flow starts without its collector and says once why it sends
    nothing."""
    file = tmp_path / "file"
    if content is not None:
        file.write_text(content, encoding="utf-8")
    with caplog.at_level(logging.DEBUG):
        tracer = t.from_env(
            {t.ENV_ENDPOINT: "https://otel:4318", variable: str(file)}, "flow-worker"
        )
    assert tracer.exporter is None
    (line,) = [r.getMessage() for r in caplog.records if r.name == "papaia.flow.tracing"]
    assert line.startswith(f"span export is off: {variable}")
    assert content is None or content not in caplog.text


def test_a_secret_in_the_address_refuses_the_start(tmp_path: Path) -> None:
    for endpoint in (f"https://flow:{SECRET}@otel:4318", f"https://{SECRET}@otel:4318"):
        with pytest.raises(ValueError, match=t.ENV_SECRET) as caught:
            t.from_env({t.ENV_ENDPOINT: endpoint}, "flow-api")
        assert SECRET not in str(caught.value)
    file = tmp_path / "secret"
    env = {t.ENV_ENDPOINT: "https://otel:4318", t.ENV_SECRET: str(file)}
    # An empty file: the collector asks for no sign-in.
    file.write_text("", encoding="ascii")
    plain = t.from_env(env, "flow-api").exporter
    assert plain is not None and "authorization" not in plain.http.headers
    # Without an endpoint nothing is sent and the file is not read.
    assert t.from_env({t.ENV_SECRET: "/missing"}, "flow-api").exporter is None


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://otel:4318?token=ZEBRA7731",
        "https://otel:4318/?",
        "https://otel:4318/#ZEBRA7731",
        "https://otel:ZEBRA7731",
        "https://[ZEBRA7731",
        "http://ZEBRA7731",
    ],
)
def test_an_endpoint_that_is_refused_is_not_repeated(endpoint: str) -> None:
    with pytest.raises(ValueError, match="OTLP endpoint") as caught:
        t.from_env({t.ENV_ENDPOINT: endpoint}, "flow-api")
    shown = "".join(traceback.format_exception(caught.value))
    assert "ZEBRA7731" not in shown.replace(repr(endpoint), "")


def test_a_request_holds_at_most_256_spans() -> None:
    collector = Collector()
    tracer = _tracer(collector)
    for _ in range(600):
        with tracer.span(t.STEP, PARENT):
            pass
    assert asyncio.run(tracer.flush()) == 600  # noqa: PLR2004
    sizes = [len(conforming([body])) for body in collector.bodies]
    assert sizes == [256, 256, 88]


@pytest.mark.parametrize("status", [400, 401, 413, 503])
def test_a_refused_batch_is_lost_and_the_next_one_is_sent(status: int) -> None:
    answers = [status, 200]
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _request: httpx.Response(answers.pop(0)))
    )
    tracer = t.Tracer("flow-worker", t.OtlpExporter(http, "https://otel:4318", modes=quality))
    for sent in (0, 1):
        with tracer.span(t.STEP, PARENT):
            pass
        assert asyncio.run(tracer.flush()) == sent


def test_a_full_queue_drops_spans_instead_of_blocking() -> None:
    collector = Collector()
    tracer = _tracer(collector, max_queue=2)
    for _ in range(5):
        with tracer.span(t.STEP, PARENT):
            pass
    assert tracer.exporter is not None
    assert tracer.exporter.dropped == 3  # noqa: PLR2004
    assert asyncio.run(tracer.flush()) == 2  # noqa: PLR2004


def test_an_unreachable_collector_loses_the_batch_but_not_the_process() -> None:
    def down(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    http = httpx.AsyncClient(transport=httpx.MockTransport(down))
    tracer = t.Tracer("flow-api", t.OtlpExporter(http, "https://otel:4318", modes=quality))
    with tracer.span(t.STEP, PARENT):
        pass
    assert asyncio.run(tracer.flush()) == 0
    assert tracer.exporter is not None
    assert tracer.exporter.failed == 1
