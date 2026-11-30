"""SIEM export of the governance chain (OP-73, OP-74, SE-61, SE-70; ADR 0082).

``flow-control`` reads the chain as an outbox and sends each entry, as an event
of the versioned schema ``flow.governance.event/1``, to every configured sink:

* ``tcp+tls://host:port``: syslog, RFC 5424 messages over TLS with octet
  counting (RFC 5425, RFC 6587), facility 13 (log audit);
* ``https://host/path``: one ``POST`` per batch, ``{"events": [...]}``, with a
  bearer token from a file; any 2xx is the receipt.

Plain transports are refused. In the add-on bundle ``flow-control`` has no
route out of its internal networks; ``FLOW_SIEM_PROXY`` then names the
``CONNECT`` listener of ``flow-egress`` that is reserved for it (ADR 0098).
TLS runs end to end through that tunnel and is checked against the name of
the target, so the proxy sees ciphertext only.

Each sink has its own position; it moves only
after the sink has taken the batch, so an entry is sent at least once and in
order, and a receiver that is down holds up neither the chain nor another sink.
Persons appear only as keyed pseudonyms, the default of SE-70; every event is
checked against the schema before it leaves.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import socket
import ssl
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import asyncpg
import httpx
from jsonschema import Draft202012Validator

from papaia_flow_contract.metrics import load_token
from papaia_flow_services.governance import Pseudonyms, pseudonymised

log = logging.getLogger("papaia_flow_services.siem")

SCHEMA_ID = "flow.governance.event/1"
SCHEMA_FILE = "siem-event.v1.schema.json"
ENV_TARGET = "FLOW_SIEM_TARGET"
ENV_CA = "FLOW_SIEM_CA"
ENV_CERT = "FLOW_SIEM_CLIENT_CERT"
ENV_KEY = "FLOW_SIEM_CLIENT_KEY"
ENV_TOKEN = "FLOW_SIEM_TOKEN_FILE"  # noqa: S105 - name of a variable, no value
ENV_PROXY = "FLOW_SIEM_PROXY"
APP_NAME = "papaia-flow"
MSGID = "governance"
PRI = 13 * 8 + 6  # facility log audit, severity informational
BATCH = 200
TIMEOUT_S = 10.0
_HOST = re.compile(r"[^\x21-\x7e]")


class SchemaRefusedError(ValueError):
    """An event does not pass ``flow.governance.event/1``; it is not sent."""


class DeliveryError(RuntimeError):
    """The sink did not take the batch; the position stays."""


@cache
def _validator() -> Draft202012Validator:
    text = resources.files("papaia_flow_services.documents").joinpath(SCHEMA_FILE).read_text()
    return Draft202012Validator(json.loads(text))


def validate(event: Mapping[str, Any]) -> None:
    error = next(iter(_validator().iter_errors(dict(event))), None)
    if error is not None:
        where = "/".join(str(p) for p in error.absolute_path) or "event"
        # The path only: the value may be the very name that must not leave.
        raise SchemaRefusedError(f"{where}: {error.validator}")


def event_of(row: Mapping[str, Any], pseudonyms: Pseudonyms) -> dict[str, Any]:
    entry = pseudonymised(row["body"], pseudonyms)
    return {
        "schema": SCHEMA_ID,
        "seq": row["seq"],
        "at": entry["at"],
        "action": entry["action"],
        "object_kind": entry["object_kind"],
        "object": entry["object"],
        "actor": entry["actor"],
        "detail": entry.get("detail") or {},
        "hash": bytes(row["hash"]).hex(),
        "prev_hash": bytes(row["prev_hash"]).hex(),
    }


# -- targets ------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    kind: str  # syslog | https
    url: str
    host: str
    port: int


def parse_targets(text: str) -> list[Target]:
    targets: list[Target] = []
    for raw in (part.strip() for part in text.split(",")):
        if not raw:
            continue
        parts = urlsplit(raw)
        if parts.scheme == "tcp+tls" and parts.hostname and parts.port:
            targets.append(Target("syslog", raw, parts.hostname, parts.port))
        elif parts.scheme == "https" and parts.hostname:
            targets.append(Target("https", raw, parts.hostname, parts.port or 443))
        else:
            raise ValueError(f"{ENV_TARGET}: only tcp+tls://host:port and https:// are allowed")
    kinds = [t.kind for t in targets]
    if len(set(kinds)) != len(kinds):
        raise ValueError(f"{ENV_TARGET}: each kind of sink once")
    return targets


def hostport(target: Target) -> str:
    """``host:port`` of a target, as flow-egress lists it."""
    return f"{target.host}:{target.port}".lower()


@dataclass(frozen=True)
class Proxy:
    """An HTTP ``CONNECT`` proxy on an internal network (flow-egress)."""

    host: str
    port: int

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


def parse_proxy(text: str) -> Proxy | None:
    """``http://host:port`` without credentials, path or query; None when empty."""
    raw = text.strip()
    if not raw:
        return None
    parts = urlsplit(raw)
    if (
        parts.scheme != "http"
        or not parts.hostname
        or not parts.port
        or parts.username is not None
        or parts.path not in ("", "/")
        or parts.query
        or parts.fragment
    ):
        raise ValueError(f"{ENV_PROXY}: only http://host:port of the CONNECT listener")
    return Proxy(parts.hostname, parts.port)


async def open_tunnel(
    proxy: Proxy, target: Target, timeout_s: float
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """A TCP stream to ``target`` through ``CONNECT`` of the proxy; TLS is
    started on it afterwards by the caller."""
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(proxy.host, proxy.port), timeout_s
    )
    try:
        where = hostport(target)
        writer.write(f"CONNECT {where} HTTP/1.1\r\nHost: {where}\r\n\r\n".encode("ascii"))
        await asyncio.wait_for(writer.drain(), timeout_s)
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout_s)
    except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        writer.close()
        raise
    status = head.split(b"\r\n", 1)[0].split()
    if len(status) < 2 or status[1] != b"200":  # noqa: PLR2004
        writer.close()
        code = status[1].decode("ascii", "replace") if len(status) > 1 else "none"
        raise ConnectionRefusedError(f"proxy refused the tunnel: {code}")
    return reader, writer


def hostname_of(name: str) -> str:
    """HOSTNAME of RFC 5424: printable US-ASCII, at most 255 characters."""
    return (_HOST.sub("-", name) or "-")[:255]


def client_context(
    ca: Path | None = None, cert: Path | None = None, key: Path | None = None
) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=str(ca) if ca else None)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if ca is not None:
        # The configured file is the trust anchor, also an intermediate CA.
        ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    if cert is not None and key is not None:
        ctx.load_cert_chain(cert, key)
    return ctx


# -- sinks --------------------------------------------------------------------------


class Sink(Protocol):
    kind: str

    async def send(self, events: list[dict[str, Any]]) -> None: ...

    async def close(self) -> None: ...


def syslog_frame(event: Mapping[str, Any], hostname: str) -> bytes:
    """One RFC 5424 message with the event as MSG, framed by octet counting."""
    msg = json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    message = (
        f"<{PRI}>1 {event['at']} {hostname_of(hostname)} {APP_NAME} - {MSGID} - ﻿{msg}"
    ).encode()
    return str(len(message)).encode() + b" " + message


@dataclass
class SyslogSink:
    """Syslog over TLS (RFC 5425). The connection stays open between batches
    and is opened again after an error."""

    target: Target
    tls: ssl.SSLContext
    hostname: str
    timeout_s: float = TIMEOUT_S
    proxy: Proxy | None = None
    kind: str = "syslog"
    _writer: asyncio.StreamWriter | None = field(default=None, repr=False)

    async def _connect(self) -> asyncio.StreamWriter:
        if self._writer is not None and not self._writer.is_closing():
            return self._writer
        if self.proxy is None:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    self.target.host,
                    self.target.port,
                    ssl=self.tls,
                    server_hostname=self.target.host,
                ),
                self.timeout_s,
            )
        else:
            _, writer = await open_tunnel(self.proxy, self.target, self.timeout_s)
            try:
                # TLS end to end, checked against the target's own name.
                await asyncio.wait_for(
                    writer.start_tls(self.tls, server_hostname=self.target.host),
                    self.timeout_s,
                )
            except BaseException:
                writer.close()
                raise
        self._writer = writer
        return writer

    async def send(self, events: list[dict[str, Any]]) -> None:
        try:
            writer = await self._connect()
            writer.write(b"".join(syslog_frame(e, self.hostname) for e in events))
            await asyncio.wait_for(writer.drain(), self.timeout_s)
        except (
            OSError,
            ssl.SSLError,
            TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as exc:
            await self.close()
            raise DeliveryError(f"syslog: {type(exc).__name__}") from exc

    async def close(self) -> None:
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()
            with contextlib.suppress(OSError, ssl.SSLError, TimeoutError):
                await asyncio.wait_for(writer.wait_closed(), self.timeout_s)


@dataclass
class HttpsSink:
    target: Target
    http: httpx.AsyncClient
    token: bytes
    timeout_s: float = TIMEOUT_S
    kind: str = "https"

    async def send(self, events: list[dict[str, Any]]) -> None:
        try:
            answer = await self.http.post(
                self.target.url,
                content=json.dumps({"events": events}, ensure_ascii=False).encode(),
                headers={
                    "authorization": "Bearer " + self.token.decode(),
                    "content-type": "application/json",
                },
                timeout=self.timeout_s,
            )
        except httpx.HTTPError as exc:
            raise DeliveryError(f"https: {type(exc).__name__}") from exc
        if not answer.is_success:
            raise DeliveryError(f"https: status {answer.status_code}")

    async def close(self) -> None:
        await self.http.aclose()


def sinks_from_env(env: Mapping[str, str], hostname: str | None = None) -> list[Sink]:
    targets = parse_targets(env.get(ENV_TARGET, ""))
    if not targets:
        return []
    ca = Path(env[ENV_CA]) if env.get(ENV_CA) else None
    cert = Path(env[ENV_CERT]) if env.get(ENV_CERT) else None
    key = Path(env[ENV_KEY]) if env.get(ENV_KEY) else None
    tls = client_context(ca, cert, key)
    proxy = parse_proxy(env.get(ENV_PROXY, ""))
    sinks: list[Sink] = []
    for target in targets:
        if target.kind == "syslog":
            sinks.append(SyslogSink(target, tls, hostname or socket.gethostname(), proxy=proxy))
            continue
        token_file = env.get(ENV_TOKEN, "").strip()
        if not token_file:
            raise ValueError(f"an https sink needs {ENV_TOKEN}")
        # httpx tunnels https through CONNECT; TLS stays end to end.
        http = httpx.AsyncClient(
            verify=tls,
            follow_redirects=False,
            trust_env=False,
            proxy=proxy.url if proxy is not None else None,
        )
        sinks.append(HttpsSink(target, http, load_token(Path(token_file))))
    return sinks


# -- export -------------------------------------------------------------------------


async def backlog(pool: asyncpg.Pool, sink: str) -> int:
    count: int = await pool.fetchval(
        "SELECT count(*) FROM flow_gov.chain WHERE seq >"
        " coalesce((SELECT seq FROM flow_gov.siem_position WHERE sink = $1), 0)",
        sink,
    )
    return count


@dataclass
class SiemExporter:
    pool: asyncpg.Pool
    sinks: Sequence[Sink]
    pseudonyms: Pseudonyms
    batch: int = BATCH
    rounds: int = 50  # per call, so that one call does not run for ever

    async def export(self) -> dict[str, int]:
        """Sends what each sink has not taken yet; returns the count per sink."""
        sent: dict[str, int] = {}
        for sink in self.sinks:
            sent[sink.kind] = await self._export(sink)
        return sent

    async def _export(self, sink: Sink) -> int:
        count = 0
        for _ in range(self.rounds):
            async with self.pool.acquire() as con:
                await con.execute(
                    "INSERT INTO flow_gov.siem_position (sink) VALUES ($1)"
                    " ON CONFLICT (sink) DO NOTHING",
                    sink.kind,
                )
                position = await con.fetchval(
                    "SELECT seq FROM flow_gov.siem_position WHERE sink = $1", sink.kind
                )
                rows = await con.fetch(
                    "SELECT seq, body, prev_hash, hash FROM flow_gov.chain"
                    " WHERE seq > $1 ORDER BY seq LIMIT $2",
                    position,
                    self.batch,
                )
            if not rows:
                return count
            events = [event_of(r, self.pseudonyms) for r in rows]
            for event in events:
                validate(event)
            try:
                await sink.send(events)
            except DeliveryError as exc:
                # The backlog metric and its alert show the outage (B-21).
                log.warning("siem export to %s failed: %s", sink.kind, exc)
                return count
            # Only this leader writes the position; the condition guards
            # against a second exporter all the same.
            await self.pool.execute(
                "UPDATE flow_gov.siem_position SET seq = $2 WHERE sink = $1 AND seq = $3",
                sink.kind,
                rows[-1]["seq"],
                position,
            )
            count += len(rows)
        return count

    async def close(self) -> None:
        for sink in self.sinks:
            await sink.close()
