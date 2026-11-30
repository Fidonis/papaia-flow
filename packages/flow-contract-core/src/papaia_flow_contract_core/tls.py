"""mTLS for the Flow services and providers (SE-91 (a), OP-13, B-16; ADR 0034).

* :func:`server_context`: TLS 1.3, client certificate required, trusted is
  exactly one intermediate (``VERIFY_X509_PARTIAL_CHAIN``): the worker
  intermediate on the worker protocol, the provider intermediate at the
  provider endpoints. A certificate of the other kind fails the handshake.
* :class:`MTLSProtocol`: uvicorn's HTTP protocol that passes the verified
  client certificate to the application as the ASGI ``tls`` extension.
* :class:`RequirePeer`: checks on every request that the peer is of the
  expected kind, not revoked and not expired, and puts the :class:`Peer`
  into ``request.state.peer``. Revocation is read from a local file, so it
  holds while ``flow-control`` is unreachable; it is checked per request, so
  it also ends long-lived connections.
"""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.protocols.http.h11_impl import H11Protocol

from papaia_flow_contract_core.pki import DOMAIN


@dataclass(frozen=True)
class Peer:
    """Identity of a client certificate: ``provider/<id>``, ``worker/<pool>/<id>``
    or ``service/<id>`` (a Flow service towards ``flow-control``, ADR 0044)."""

    kind: str
    id: str
    pool: str | None
    serial: int
    not_after: float

    @property
    def identity(self) -> str:
        if self.kind == "worker":
            return f"worker/{self.pool}/{self.id}"
        return f"{self.kind}/{self.id}"


def peer_from(cert: dict[str, Any]) -> Peer | None:
    """Peer of a certificate as ``SSLObject.getpeercert()`` returns it."""
    names = [v for k, v in cert.get("subjectAltName", ()) if k == "DNS"]
    if len(names) != 1:
        return None
    labels = names[0].split(".")
    serial = int(cert.get("serialNumber", "0"), 16)
    not_after = parsedate_to_datetime(cert["notAfter"]).timestamp() if "notAfter" in cert else 0
    suffix = DOMAIN.split(".")
    if labels[-len(suffix) :] != suffix:
        return None
    head = labels[: -len(suffix)]
    if len(head) == 2 and head[1] == "provider":  # noqa: PLR2004
        return Peer("provider", head[0].replace("-", "_"), None, serial, not_after)
    if len(head) == 2 and head[1] == "service":  # noqa: PLR2004
        return Peer("service", head[0], None, serial, not_after)
    if len(head) == 3 and head[2] == "worker":  # noqa: PLR2004
        return Peer("worker", head[0], head[1], serial, not_after)
    return None


def server_context(certfile: Path, keyfile: Path, client_ca: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(certfile, keyfile)
    ctx.load_verify_locations(client_ca)
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    return ctx


def client_context(certfile: Path, keyfile: Path, server_ca: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(certfile, keyfile)
    ctx.load_verify_locations(server_ca)
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN | ssl.VERIFY_X509_STRICT
    ctx.check_hostname = True
    return ctx


class MTLSProtocol(H11Protocol):
    """Passes the verified client certificate as the ASGI ``tls`` extension."""

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        ssl_object = transport.get_extra_info("ssl_object")
        if ssl_object is None:
            return
        der = ssl_object.getpeercert(binary_form=True)
        extension = {
            "tls_version": None,
            "client_cert_chain": [ssl.DER_cert_to_PEM_cert(der)] if der else [],
            "client_cert_name": None,
            "client_cert_error": None,
            "papaia.peer": ssl_object.getpeercert(),
        }
        app = self.app

        async def with_tls(scope: Scope, receive: Receive, send: Send) -> None:
            scope.setdefault("extensions", {})["tls"] = extension
            await app(scope, receive, send)

        self.app = with_tls


class Revocations:
    """Revoked serials from a file (one hexadecimal serial per line).

    The file is read again when its modification time changes, at most once
    per ``check_s``. A file that cannot be read keeps the last list; a list
    that was never read rejects everything (fail closed).
    """

    def __init__(self, path: Path | None, check_s: float = 1.0) -> None:
        self.path = path
        self.check_s = check_s
        self._serials: set[int] | None = set() if path is None else None
        self._mtime: int | None = None
        self._checked = 0.0

    def revoked(self, serial: int, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.path is not None and now - self._checked >= self.check_s:
            self._checked = now
            try:
                mtime = os.stat(self.path).st_mtime_ns
                if mtime != self._mtime:
                    text = self.path.read_text("ascii")
                    self._serials = {int(line, 16) for line in text.split() if line}
                    self._mtime = mtime
            except (OSError, ValueError):
                pass
        if self._serials is None:
            return True
        return serial in self._serials


def _problem(status: int, reason: str) -> list[dict[str, Any]]:
    body = json.dumps({"reason": reason}).encode()
    return [
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        },
        {"type": "http.response.body", "body": body},
    ]


class RequirePeer:
    """ASGI middleware: only peers of ``kind`` that are valid now (B-16, T-64)."""

    def __init__(
        self,
        app: ASGIApp,
        kind: str,
        revocations: Revocations,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.app = app
        self.kind = kind
        self.revocations = revocations
        self.clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        tls = scope.get("extensions", {}).get("tls") or {}
        cert = tls.get("papaia.peer") or {}
        peer = peer_from(cert)
        reason = None
        if peer is None or peer.kind != self.kind:
            reason = "wrong_identity"
        elif peer.not_after <= self.clock():
            reason = "certificate_expired"
        elif self.revocations.revoked(peer.serial):
            reason = "certificate_revoked"
        if reason is not None:
            for message in _problem(403, reason):
                await send(message)
            return
        scope.setdefault("state", {})["peer"] = peer
        await self.app(scope, receive, send)
