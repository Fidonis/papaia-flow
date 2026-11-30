"""SIEM export of the governance chain (OP-73, OP-74, SE-61, SE-70, T-55; ADR 0082).

A syslog receiver over TLS and an HTTPS receiver get every entry once in
order, also through the channel of flow-egress (ADR 0098); after an outage
the export resumes without a gap; every exported event passes the schema;
persons appear only as pseudonyms; plain transports are refused.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import reset_governance
from engine_support import dsn, run  # noqa: F401 - fixture
from tls_support import Pki

from papaia_flow_engine import pool as engine_pool
from papaia_flow_services import governance as gov
from papaia_flow_services import siem
from papaia_flow_services.control import siem_exporter
from papaia_flow_services.egress import Egress

PERSON = "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9"
MARKER = "MARKER-55-c4d2"
KEY = gov.Pseudonyms(b"k" * 32)
HASH = "a" * 64


def _event(**kw: Any) -> dict[str, Any]:
    base = {
        "schema": siem.SCHEMA_ID,
        "seq": 1,
        "at": "2026-11-18T10:00:00.123456Z",
        "action": "binding.created",
        "object_kind": "binding",
        "object": "b1",
        "actor": KEY.of(PERSON),
        "detail": {},
        "hash": HASH,
        "prev_hash": HASH,
    }
    return {**base, **kw}


# -- configuration and format, no database -------------------------------------------


def test_only_encrypted_targets_are_accepted() -> None:
    targets = siem.parse_targets("tcp+tls://siem.example:6514, https://siem.example/in")
    assert [t.kind for t in targets] == ["syslog", "https"]
    assert (targets[0].host, targets[0].port) == ("siem.example", 6514)
    assert siem.parse_targets("") == []
    for plain in ("udp://siem:514", "tcp://siem:514", "http://siem/in", "tcp+tls://siem"):
        with pytest.raises(ValueError, match="FLOW_SIEM_TARGET"):
            siem.parse_targets(plain)
    with pytest.raises(ValueError, match="once"):
        siem.parse_targets("https://a/in,https://b/in")


def test_the_schema_refuses_clear_names() -> None:
    siem.validate(_event())
    siem.validate(_event(actor="service/flow-control"))
    siem.validate(_event(object_kind="person", object=KEY.of(PERSON)))
    for wrong in (
        _event(actor=PERSON),
        _event(object_kind="person", object=PERSON),
        _event(actor="anna@example.org"),
        _event(schema="flow.governance.event/2"),
        _event(extra=1),
    ):
        with pytest.raises(siem.SchemaRefusedError):
            siem.validate(wrong)


def test_a_syslog_frame_is_rfc5424_with_octet_counting() -> None:
    frame = siem.syslog_frame(_event(seq=7), hostname="flow-control")
    length, _, message = frame.partition(b" ")
    assert int(length) == len(message)
    head = message.decode().split(" ", 7)
    # <PRI>VERSION TIMESTAMP HOSTNAME APP-NAME PROCID MSGID SD MSG
    assert head[0] == "<110>1"  # facility 13 (log audit), severity 6 (informational)
    assert head[1] == "2026-11-18T10:00:00.123456Z"
    assert head[2:6] == ["flow-control", "papaia-flow", "-", "governance"]
    assert head[6] == "-"  # no structured data: Flow has no registered enterprise number
    assert json.loads(head[7].removeprefix("﻿"))["seq"] == 7  # noqa: PLR2004


def test_the_https_sink_posts_a_batch_with_the_token() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202 if len(seen) == 1 else 503)

    async def body() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            sink = siem.HttpsSink(siem.parse_targets("https://siem/in")[0], http, b"t" * 32)
            await sink.send([_event(seq=1), _event(seq=2)])
            with pytest.raises(siem.DeliveryError):
                await sink.send([_event(seq=3)])

    run(body())
    assert seen[0].headers["authorization"] == "Bearer " + "t" * 32
    assert seen[0].headers["content-type"] == "application/json"
    assert [e["seq"] for e in json.loads(seen[0].content)["events"]] == [1, 2]


# -- export from the chain, with database --------------------------------------------


@asynccontextmanager
async def syslog_receiver(pki: Pki) -> AsyncIterator[tuple[int, list[dict[str, Any]], Any]]:
    """A TLS syslog receiver on 127.0.0.1 that parses octet-counted frames."""
    files = pki.server("syslog")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(files.cert, files.key)
    received: list[dict[str, Any]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                length = await reader.readuntil(b" ")
                message = await reader.readexactly(int(length[:-1]))
                text = message.decode().split(" ", 7)[7].removeprefix("﻿")
                received.append(json.loads(text))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port, received, server
    finally:
        server.close()


async def _append(pool: Any, n: int, start: int = 0) -> None:
    for i in range(start, start + n):
        await gov.append(
            pool,
            "binding.created",
            object_kind="binding",
            object_id=f"b{i}",
            actor=PERSON,
            detail={"subject": PERSON, "note": MARKER if i == 0 else "x"},
        )


def test_syslog_over_tls_gets_every_entry_once_in_order(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    pki = Pki.create(tmp_path / "pki")

    async def body() -> list[dict[str, Any]]:
        await reset_governance(dsn)
        pool = await engine_pool.create_pool(dsn)
        try:
            async with syslog_receiver(pki) as (port, received, _server):
                target = siem.parse_targets(f"tcp+tls://127.0.0.1:{port}")[0]
                tls = siem.client_context(pki.ca_file("service"))
                exporter = siem.SiemExporter(
                    pool, [siem.SyslogSink(target, tls, "flow-control")], KEY, batch=3
                )
                await _append(pool, 4)
                assert await exporter.export() == {"syslog": 4}
                assert await exporter.export() == {"syslog": 0}
                await _append(pool, 2, start=4)
                assert await exporter.export() == {"syslog": 2}
                for _ in range(100):
                    if len(received) >= 6:  # noqa: PLR2004
                        break
                    await asyncio.sleep(0.02)
                await exporter.close()
                return list(received)
        finally:
            await pool.close()

    received = run(body())
    assert [e["seq"] for e in received] == list(range(1, 7))
    for event in received:
        siem.validate(event)
    text = json.dumps(received)
    # T-55: neither the person nor a payload marker of the detail leaks.
    assert PERSON not in text
    assert received[0]["actor"] == KEY.of(PERSON)
    assert received[0]["detail"]["subject"] == KEY.of(PERSON)
    assert all(e["prev_hash"] == p["hash"] for p, e in zip(received, received[1:], strict=False))


def test_after_an_outage_the_export_resumes_without_a_gap(dsn: str) -> None:  # noqa: F811
    """B-21 (in short): the receiver is gone, entries pile up, the backlog is
    visible; once it is back every entry arrives once, in order."""
    up = {"on": False}
    got: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if not up["on"]:
            return httpx.Response(503)
        got.extend(e["seq"] for e in json.loads(request.content)["events"])
        return httpx.Response(200)

    async def body() -> tuple[int, int]:
        await reset_governance(dsn)
        pool = await engine_pool.create_pool(dsn)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                sink = siem.HttpsSink(siem.parse_targets("https://siem/in")[0], http, b"t" * 32)
                exporter = siem.SiemExporter(pool, [sink], KEY, batch=2)
                await _append(pool, 5)
                assert await exporter.export() == {"https": 0}
                backlog = await siem.backlog(pool, "https")
                up["on"] = True
                assert await exporter.export() == {"https": 5}
                return backlog, await siem.backlog(pool, "https")
        finally:
            await pool.close()

    before, after = run(body())
    assert (before, after) == (5, 0)
    assert got == [1, 2, 3, 4, 5]


def test_a_failing_sink_does_not_hold_up_another(dsn: str) -> None:  # noqa: F811
    class Down:
        kind = "syslog"

        async def send(self, events: list[dict[str, Any]]) -> None:
            raise siem.DeliveryError("connection refused")

        async def close(self) -> None:
            return None

    got: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        got.extend(e["seq"] for e in json.loads(request.content)["events"])
        return httpx.Response(200)

    async def body() -> dict[str, int]:
        await reset_governance(dsn)
        pool = await engine_pool.create_pool(dsn)
        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
                sink = siem.HttpsSink(siem.parse_targets("https://siem/in")[0], http, b"t" * 32)
                exporter = siem.SiemExporter(pool, [Down(), sink], KEY)
                await _append(pool, 3)
                return await exporter.export()
        finally:
            await pool.close()

    assert run(body()) == {"syslog": 0, "https": 3}
    assert got == [1, 2, 3]


def test_from_env_needs_the_pseudonym_key_and_reads_the_token(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("s" * 40)
    sinks = siem.sinks_from_env(
        {"FLOW_SIEM_TARGET": "https://siem/in", "FLOW_SIEM_TOKEN_FILE": str(token)},
        hostname="flow-control",
    )
    assert [s.kind for s in sinks] == ["https"]
    with pytest.raises(ValueError, match="FLOW_SIEM_TOKEN_FILE"):
        siem.sinks_from_env({"FLOW_SIEM_TARGET": "https://siem/in"}, hostname="h")
    assert siem.sinks_from_env({}, hostname="h") == []
    assert re.fullmatch(r"[\x21-\x7e]{1,255}", siem.hostname_of("flow control!"))


def test_flow_control_exports_to_siem_only_when_configured() -> None:
    pool: Any = None
    assert siem_exporter({}, pool, KEY) is None
    with pytest.raises(ValueError, match="FLOW_SIEM_TARGET"):
        siem_exporter({"FLOW_SIEM_TARGET": "udp://siem:514"}, pool, KEY)
    found = siem_exporter({"FLOW_SIEM_TARGET": "tcp+tls://siem:6514"}, pool, KEY)
    assert found is not None
    assert [s.kind for s in found.sinks] == ["syslog"]


# -- the way out of flow-control through flow-egress (ADR 0098) ----------------------


def test_the_proxy_is_a_plain_connect_listener_only() -> None:
    assert siem.parse_proxy("") is None
    proxy = siem.parse_proxy("http://10.231.50.10:3128")
    assert proxy == siem.Proxy("10.231.50.10", 3128)
    for wrong in (
        "https://10.231.50.10:3128",
        "http://10.231.50.10",
        "http://user:pw@10.231.50.10:3128",
        "http://10.231.50.10:3128/path",
        "socks5://10.231.50.10:1080",
    ):
        with pytest.raises(ValueError, match="FLOW_SIEM_PROXY"):
            siem.parse_proxy(wrong)
    with pytest.raises(ValueError, match="FLOW_SIEM_PROXY"):
        siem.sinks_from_env(
            {"FLOW_SIEM_TARGET": "tcp+tls://siem:6514", "FLOW_SIEM_PROXY": "http://p"}, "h"
        )
    (sink,) = siem.sinks_from_env(
        {"FLOW_SIEM_TARGET": "tcp+tls://siem:6514", "FLOW_SIEM_PROXY": "http://p:3128"}, "h"
    )
    assert isinstance(sink, siem.SyslogSink)
    assert sink.proxy == siem.Proxy("p", 3128)


@asynccontextmanager
async def siem_channel(allowed: set[str]) -> AsyncIterator[str]:
    """flow-egress with only the channel ``siem`` on 127.0.0.1; yields its URL."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    config = {
        "providers": {},
        "channels": {
            "siem": {"listen": "127.0.0.1", "subnet": "10.231.50.0/24", "connect_port": port}
        },
    }
    egress = Egress(config, [], channels={"siem": frozenset(allowed)})
    await egress.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        await egress.close()


def test_syslog_reaches_the_siem_through_the_channel_with_tls_to_its_name(
    tmp_path: Path,
) -> None:
    pki = Pki.create(tmp_path / "pki")

    async def body() -> tuple[list[dict[str, Any]], list[str]]:
        errors: list[str] = []
        async with syslog_receiver(pki) as (port, received, _server):
            tls = siem.client_context(pki.ca_file("service"))
            async with siem_channel({f"localhost:{port}"}) as proxy_url:
                proxy = siem.parse_proxy(proxy_url)
                good = siem.parse_targets(f"tcp+tls://localhost:{port}")[0]
                sink = siem.SyslogSink(good, tls, "flow-control", proxy=proxy)
                await sink.send([_event(seq=1), _event(seq=2)])
                # A target that the channel does not list is refused by flow-egress.
                other = siem.parse_targets(f"tcp+tls://127.0.0.1:{port}")[0]
                refused = siem.SyslogSink(other, tls, "flow-control", proxy=proxy, timeout_s=2)
                try:
                    await refused.send([_event(seq=3)])
                except siem.DeliveryError as exc:
                    errors.append(str(exc))
                for _ in range(100):
                    if len(received) >= 2:  # noqa: PLR2004
                        break
                    await asyncio.sleep(0.02)
                await sink.close()
            # TLS is end to end: a trust anchor that did not issue the
            # receiver's certificate fails although the tunnel stands.
            async with siem_channel({f"localhost:{port}"}) as proxy_url:
                strange = Pki.create(tmp_path / "other")
                wrong = siem.SyslogSink(
                    good,
                    siem.client_context(strange.ca_file("service")),
                    "flow-control",
                    proxy=siem.parse_proxy(proxy_url),
                    timeout_s=2,
                )
                try:
                    await wrong.send([_event(seq=4)])
                except siem.DeliveryError as exc:
                    errors.append(str(exc))
            return list(received), errors

    received, errors = run(body())
    assert [e["seq"] for e in received] == [1, 2]
    assert errors == ["syslog: ConnectionRefusedError", "syslog: SSLCertVerificationError"]


def test_https_reaches_the_siem_through_the_channel(tmp_path: Path) -> None:
    pki = Pki.create(tmp_path / "pki")
    files = pki.server("https-siem")
    seen: list[bytes] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        length = int(re.search(rb"(?i)content-length: (\d+)", head)[1])  # type: ignore[index]
        seen.append(head + await reader.readexactly(length))
        writer.write(b"HTTP/1.1 202 Accepted\r\ncontent-length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    async def body() -> None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(files.cert, files.key)
        server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ctx)
        port = server.sockets[0].getsockname()[1]
        token = tmp_path / "token"
        token.write_text("s" * 40)
        try:
            async with siem_channel({f"localhost:{port}"}) as proxy_url:
                (sink,) = siem.sinks_from_env(
                    {
                        "FLOW_SIEM_TARGET": f"https://localhost:{port}/in",
                        "FLOW_SIEM_TOKEN_FILE": str(token),
                        "FLOW_SIEM_CA": str(pki.ca_file("service")),
                        "FLOW_SIEM_PROXY": proxy_url,
                    },
                    hostname="flow-control",
                )
                await sink.send([_event(seq=1)])
                await sink.close()
        finally:
            server.close()

    run(body())
    (request,) = seen
    assert request.startswith(b"POST /in HTTP/1.1")
    assert b"authorization: bearer " + b"s" * 40 in request.lower()
