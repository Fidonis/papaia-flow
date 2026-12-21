"""A TCP connection through the ``CONNECT`` listener of flow-egress.

A provider network has no route of its own (ADR 0021). Besides the
target-bound forwards of its configuration, flow-egress opens a tunnel to
the hosts of the approved connections bound to the provider (T-06, ADR
0053): the provider asks with ``CONNECT host:port`` on the listener it
names in ``HTTPS_PROXY``. Protocols that are not HTTP (SMTP, IMAP) use the
tunnel as a plain socket; TLS runs inside it and is verified against the
host of the connection, never against the proxy.

Without ``HTTPS_PROXY`` the socket is opened directly (a provider started
outside a delivery, tests).

A driver that dials by itself and takes no socket (asyncpg) gets a
:class:`Relay`: the tunnel is opened first, so a refusal of the way out is
``forbidden`` before the driver starts, and a listener on the loopback
address hands the one connection of the driver to it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
from urllib.parse import urlsplit

from papaia_flow_sdk import ActionFailure

# The answer of flow-egress to CONNECT is a status line and a few headers.
_ANSWER_MAX = 8192


def proxy() -> tuple[str, int] | None:
    """Address of the CONNECT listener from ``HTTPS_PROXY``; None without."""
    value = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not value:
        return None
    parts = urlsplit(value if "://" in value else f"http://{value}")
    if parts.scheme != "http" or not parts.hostname or parts.port is None:
        raise ActionFailure("permanent", "HTTPS_PROXY is http://address:port")
    return parts.hostname, parts.port


def dial(host: str, port: int, timeout: float | None) -> socket.socket:
    """A connected socket to ``host:port``, through flow-egress when a proxy is set."""
    via = proxy()
    if via is None:
        return socket.create_connection((host, port), timeout)
    sock = socket.create_connection(via, timeout)
    try:
        target = f"{host}:{port}"
        sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode("ascii"))
        status, error = _answer(sock)
    except BaseException:
        sock.close()
        raise
    if status == 200:  # noqa: PLR2004
        return sock
    sock.close()
    if status in (403, 407):  # noqa: PLR2004
        reason = error or "the way out refuses the target"
        raise ActionFailure("forbidden", f"{target}: {reason}")
    raise ActionFailure("retryable", f"{target}: the way out answered {status}")


def _answer(sock: socket.socket) -> tuple[int, str]:
    """Status and ``X-Papaia-Error`` of the answer to CONNECT; reads up to
    the empty line and not one byte further, so the tunnel stays untouched."""
    data = b""
    while not data.endswith(b"\r\n\r\n"):
        if len(data) >= _ANSWER_MAX:
            raise ActionFailure("retryable", "the way out sent no complete answer")
        byte = sock.recv(1)
        if not byte:
            raise ActionFailure("retryable", "the way out closed the connection")
        data += byte
    return _parse(data)


Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


async def open_tunnel(host: str, port: int, limit_s: float) -> Streams | None:
    """The streams of a tunnel to ``host:port`` through flow-egress; None
    without a proxy (the caller dials directly)."""
    via = proxy()
    if via is None:
        return None
    target = f"{host}:{port}"
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(*via), limit_s)
    except (OSError, TimeoutError) as exc:
        raise ActionFailure("retryable", f"{target}: the way out is not reachable") from exc
    try:
        writer.write(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode("ascii"))
        await writer.drain()
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), limit_s)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError) as exc:
            raise ActionFailure("retryable", "the way out sent no complete answer") from exc
        if len(head) > _ANSWER_MAX:
            raise ActionFailure("retryable", "the way out sent no complete answer")
        status, error = _parse(head)
    except BaseException:
        writer.close()
        raise
    if status == 200:  # noqa: PLR2004
        return reader, writer
    writer.close()
    if status in (403, 407):  # noqa: PLR2004
        raise ActionFailure("forbidden", f"{target}: {error or 'the way out refuses the target'}")
    raise ActionFailure("retryable", f"{target}: the way out answered {status}")


# Pipes of open relays: the loop holds tasks only weakly.
_PIPES: set[asyncio.Task[None]] = set()


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        with contextlib.suppress(Exception):
            writer.close()


class Relay:
    """A listener on the loopback address that joins its first connection
    to an open tunnel and accepts no other."""

    def __init__(self, tunnel: Streams) -> None:
        self._tunnel: Streams | None = tunnel
        self._server: asyncio.Server | None = None

    @classmethod
    async def start(cls, tunnel: Streams) -> Relay:
        relay = cls(tunnel)
        relay._server = await asyncio.start_server(relay._join, "127.0.0.1", 0)
        return relay

    @property
    def address(self) -> tuple[str, int]:
        assert self._server is not None  # noqa: S101 - set by start
        host, port = self._server.sockets[0].getsockname()[:2]
        return str(host), int(port)

    async def _join(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        tunnel, self._tunnel = self._tunnel, None
        self.stop()
        if tunnel is None:  # a second connection: the tunnel is taken
            writer.close()
            return
        up_reader, up_writer = tunnel
        for task in (
            asyncio.create_task(_pipe(reader, up_writer)),
            asyncio.create_task(_pipe(up_reader, writer)),
        ):
            _PIPES.add(task)
            task.add_done_callback(_PIPES.discard)

    def stop(self) -> None:
        """Stop listening; a joined connection keeps running. An unused
        tunnel is closed."""
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._tunnel is not None:
            self._tunnel[1].close()
            self._tunnel = None


def _parse(data: bytes) -> tuple[int, str]:
    lines = data.decode("latin-1").split("\r\n")
    fields = lines[0].split(" ", 2)
    if len(fields) < 2 or not fields[0].startswith("HTTP/") or not fields[1].isdigit():  # noqa: PLR2004
        raise ActionFailure("retryable", "the way out sent no HTTP answer")
    error = ""
    for line in lines[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "x-papaia-error":
            error = value.strip()[:200]
    return int(fields[1]), error
