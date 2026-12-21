"""The CONNECT tunnel of the mail provider through flow-egress."""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Iterator

import pytest

from papaia_flow_providers import egress_tunnel
from papaia_flow_sdk import ActionFailure


def _proxy(answer: bytes, seen: list[bytes]) -> Iterator[int]:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve() -> None:
        con, _ = server.accept()
        with con:
            data = b""
            while not data.endswith(b"\r\n\r\n"):
                data += con.recv(1)
            seen.append(data)
            con.sendall(answer)
            if answer.startswith(b"HTTP/1.1 200"):
                con.sendall(b"* OK IMAP ready\r\n")

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    yield server.getsockname()[1]
    thread.join(5)
    server.close()


@pytest.fixture
def seen() -> list[bytes]:
    return []


def test_the_tunnel_asks_for_the_target_and_leaves_the_stream_untouched(
    monkeypatch: pytest.MonkeyPatch, seen: list[bytes]
) -> None:
    gen = _proxy(b"HTTP/1.1 200 Connection established\r\n\r\n", seen)
    port = next(gen)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    sock = egress_tunnel.dial("imap.example.com", 993, 5)
    with sock:
        greeting = sock.recv(64)
    next(gen, None)
    assert seen[0].startswith(b"CONNECT imap.example.com:993 HTTP/1.1\r\n")
    assert greeting == b"* OK IMAP ready\r\n"


def test_a_refusal_of_the_way_out_is_forbidden_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, seen: list[bytes]
) -> None:
    gen = _proxy(b"HTTP/1.1 403 Forbidden\r\nX-Papaia-Error: not_approved\r\n\r\n", seen)
    port = next(gen)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    with pytest.raises(ActionFailure) as refused:
        egress_tunnel.dial("smtp.example.com", 587, 5)
    next(gen, None)
    assert refused.value.error_class == "forbidden"
    assert "not_approved" in refused.value.message


def test_without_a_proxy_the_socket_is_direct(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    assert egress_tunnel.proxy() is None


def test_the_async_tunnel_is_refused_as_forbidden(
    monkeypatch: pytest.MonkeyPatch, seen: list[bytes]
) -> None:
    gen = _proxy(b"HTTP/1.1 403 Forbidden\r\nX-Papaia-Error: not_approved\r\n\r\n", seen)
    port = next(gen)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    with pytest.raises(ActionFailure) as refused:
        asyncio.run(egress_tunnel.open_tunnel("db.example.com", 5432, 5))
    next(gen, None)
    assert refused.value.error_class == "forbidden"
    assert "not_approved" in refused.value.message


def test_the_relay_hands_its_first_connection_to_the_tunnel(
    monkeypatch: pytest.MonkeyPatch, seen: list[bytes]
) -> None:
    gen = _proxy(b"HTTP/1.1 200 Connection established\r\n\r\n", seen)
    port = next(gen)
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")

    async def body() -> tuple[bytes, bytes]:
        tunnel = await egress_tunnel.open_tunnel("db.example.com", 5432, 5)
        assert tunnel is not None
        relay = await egress_tunnel.Relay.start(tunnel)
        host, relay_port = relay.address
        reader, writer = await asyncio.open_connection(host, relay_port)
        greeting = await asyncio.wait_for(reader.readexactly(17), 5)
        # The listener is closed once the first connection is joined.
        second = b""
        try:
            r2, w2 = await asyncio.open_connection(host, relay_port)
            second = await asyncio.wait_for(r2.read(1), 5)
            w2.close()
        except OSError:
            pass
        writer.close()
        relay.stop()
        return greeting, second

    greeting, second = asyncio.run(body())
    next(gen, None)
    assert seen[0].startswith(b"CONNECT db.example.com:5432 HTTP/1.1\r\n")
    assert greeting == b"* OK IMAP ready\r\n"
    assert second == b""


def test_without_a_proxy_there_is_no_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    assert asyncio.run(egress_tunnel.open_tunnel("db.example.com", 5432, 5)) is None
