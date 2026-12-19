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
"""

from __future__ import annotations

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
