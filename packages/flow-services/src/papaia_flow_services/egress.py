"""``flow-egress``: the only exit of provider networks (OP-86, SE-33; ADR 0021).

Two mechanisms, both per provider and bound to the provider's network:

* HTTP ``CONNECT`` on port 3128 for the hosts in the provider's ``connect``
  list;
* target-bound TCP forwards: one listening port per approved connection,
  always to exactly one target (raw protocols such as SQL, SMB, SFTP, MQTT,
  Modbus TCP, IMAP). No UDP.

Besides the static ``connect`` list, a provider may reach the hosts of the
approved connections bound to it (T-06, SE-23, ADR 0053): flow-control
publishes them as ``{"<provider>": ["host:port", ...]}`` in a file (second
argument); it is read again when it changes. A missing or broken file adds
nothing (fail closed).

A *channel* is the same ``CONNECT`` listener for a Flow process without a
route of its own (ADR 0098): ``channels.siem`` serves ``flow-control``'s
SIEM export on a network that only ``flow-control`` and ``flow-egress``
share. Its targets come only from the environment of ``flow-egress``
(``targets_env``, the URLs of ``FLOW_SIEM_TARGET``), never from the file of
flow-control, so a process that asks for a way out cannot widen it. The
subnet of a channel is blocked as a target like a provider subnet.

The provider is recognised by the local address a connection arrives on:
the proxy has one address per provider network and binds each listener to
that address only. Every target is resolved once, every address is checked
against the blocked ranges, and the connection is pinned to the checked
address (no second lookup, no DNS rebinding). One JSON line per connection
goes to stdout with target, correlation id and byte counts, never contents.

Two rules of the platform sit on top (FLO-56-A2, OPS-23-A4; ADR 0131):

* *Protected hosts* (``FLOW_PROTECTED_HOSTS``, the list the platform keeps)
  win over every list above. A target that is listed, by name or by an
  address it resolves to, is refused before every connection with the class
  ``protected_host``; a list that cannot be read refuses everything.
* With an *upstream exit* (``FLOW_EGRESS_UPSTREAM``, ``host:port`` of the exit
  of the platform) flow-egress has no route to the outside and opens no
  target itself: after its own checks it asks that exit for a tunnel
  (``CONNECT``) to the name, for ``CONNECT`` requests and forwards alike.
  The exit compares the name with its own allow list, resolves it and pins
  the address; a name that does not resolve on the internal network of
  flow-egress is judged there. Its refusal reaches the caller as ``403``
  with the header ``X-Papaia-Error``.

The addresses of the add-on bundle derive from one base (OPS-22): its
configuration writes ``{subnet_base}`` and names the variable that holds the
base (``subnet_base_env``); without a valid base flow-egress does not start
(:mod:`papaia_flow_services.subnet_base`).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import re
import socket
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from papaia_flow_contract.metrics import LabelRefusedError, Registry
from papaia_flow_services import protected_hosts, security_profile, subnet_base
from papaia_flow_services.observability import Telemetry
from papaia_flow_services.protected_hosts import ProtectedHostsFile
from papaia_flow_services.siem import hostport, parse_targets

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]
Dial = Callable[[str, int], Awaitable[Streams]]

ALWAYS_BLOCKED: tuple[Network, ...] = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local incl. metadata services
        "0.0.0.0/8",
        "::1/128",
        "fe80::/10",
        "fc00::/7",
        "::ffff:0:0/96",  # IPv4-mapped
    )
)
CONNECT_PORT = 3128
HEAD_TIMEOUT_S = 10.0
UPSTREAM_TIMEOUT_S = 5.0
CHUNK = 65536
UPSTREAM_ENV = "FLOW_EGRESS_UPSTREAM"
_UPSTREAM = re.compile(r"^([a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?):([0-9]{1,5})$")
_CORRELATION = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
_PORT_MAX = 65535


class RefusedError(PermissionError):
    """A target refused with a class the caller is told (``X-Papaia-Error``)."""

    def __init__(self, error_class: str, reason: str, entry: str = "") -> None:
        super().__init__(reason)
        self.error_class = error_class
        self.entry = entry


def upstream_of(env: Mapping[str, str]) -> tuple[str, int] | None:
    """``host:port`` of the exit every connection is tunnelled through, from
    ``FLOW_EGRESS_UPSTREAM``; ``None`` when flow-egress is the exit itself."""
    text = env.get(UPSTREAM_ENV, "").strip().lower()
    if not text:
        return None
    match = _UPSTREAM.fullmatch(text)
    if match is None or not 0 < int(match.group(3)) <= _PORT_MAX:
        raise ValueError(f"{UPSTREAM_ENV} must be host:port")
    return match.group(1), int(match.group(3))


def _correlation(head: bytes = b"") -> str:
    """The correlation id a caller sent with its request, else a new one."""
    for line in head.decode("latin-1").split("\r\n")[1:]:
        name, _, value = line.partition(":")
        if name.strip().lower() == "x-papaia-correlation-id" and _CORRELATION.fullmatch(
            value.strip()
        ):
            return value.strip()
    return str(uuid.uuid4())


def log(**fields: Any) -> None:
    fields["ts"] = round(time.time(), 3)
    print(json.dumps(fields, sort_keys=True), flush=True)  # noqa: T201


class ConnectionTargets:
    """Hosts of approved connections per provider, from the file of flow-control."""

    def __init__(self, path: Path | None, check_s: float = 1.0) -> None:
        self.path = path
        self.check_s = check_s
        self._targets: dict[str, frozenset[str]] = {}
        self._raw: bytes | None = None
        self._checked = -float("inf")

    def of(self, provider: str, now: float | None = None) -> frozenset[str]:
        now = time.monotonic() if now is None else now
        if self.path is not None and now - self._checked >= self.check_s:
            self._checked = now
            self._reload()
        return self._targets.get(provider, frozenset())

    def _reload(self) -> None:
        # Compared by content, not by modification time: two writes within one
        # tick of the file system clock carry the same time, and a withdrawn
        # connection must close the way at the next check all the same.
        assert self.path is not None  # noqa: S101 - checked by the caller
        try:
            raw = self.path.read_bytes()
        except OSError:
            self._targets, self._raw = {}, None
            return
        if raw == self._raw:
            return
        self._raw = raw
        try:
            data = json.loads(raw.decode("utf-8"))
            self._targets = {
                str(p): frozenset(str(t).lower() for t in hosts) for p, hosts in data.items()
            }
        except (ValueError, AttributeError, TypeError):
            self._targets = {}


def channel_targets(config: dict[str, Any], env: dict[str, str]) -> dict[str, frozenset[str]]:
    """``host:port`` per channel from the variable its ``targets_env`` names
    (URLs as in ``FLOW_SIEM_TARGET``: ``tcp+tls://`` and ``https://`` only)."""
    out: dict[str, frozenset[str]] = {}
    for name, spec in config.get("channels", {}).items():
        text = env.get(str(spec.get("targets_env", "")), "")
        out[str(name)] = frozenset(hostport(t) for t in parse_targets(text))
    return out


class Egress:
    def __init__(  # noqa: PLR0913 - configuration of the one exit
        self,
        config: dict[str, Any],
        blocked: Iterable[Network] = ALWAYS_BLOCKED,
        *,
        targets: Path | None = None,
        targets_check_s: float = 1.0,
        registry: Registry | None = None,
        channels: dict[str, frozenset[str]] | None = None,
        protected: ProtectedHostsFile | None = None,
        upstream: tuple[str, int] | None = None,
        dial: Dial = asyncio.open_connection,
    ) -> None:
        self.config = config
        self.channels = channels or {}
        self.protected = protected or ProtectedHostsFile(None)
        self.upstream = upstream
        self.dial = dial
        # OP-27: connections per provider by verdict; never the target.
        self.verdicts = (registry or Registry()).counter(
            "flow_egress_connections_total",
            "Connections through flow-egress, by provider and verdict.",
            ["provider", "outcome"],
        )
        self.blocked = (
            [*blocked]
            + [ipaddress.ip_network(n) for n in config.get("provider_subnets", [])]
            + [
                ipaddress.ip_network(spec["subnet"])
                for spec in config.get("channels", {}).values()
                if spec.get("subnet")
            ]
        )
        self.servers: list[asyncio.Server] = []
        self.targets = ConnectionTargets(targets, targets_check_s)

    @property
    def via(self) -> str:
        return "direct" if self.upstream is None else "upstream"

    def _count(self, provider: str, verdict: str) -> None:
        with contextlib.suppress(LabelRefusedError):
            self.verdicts.inc(provider=provider, outcome=verdict)

    def _protected(self, host: str, addrs: Iterable[str] = ()) -> None:
        entry = self.protected.current().match(host, addrs)
        if entry is not None:
            raise RefusedError(
                protected_hosts.ERROR_CLASS, f"{host} is a protected source system", entry
            )

    async def resolve_checked(self, host: str, port: int) -> str:
        """Resolve once; refuse a protected host and any blocked address;
        return the pinned address, an IPv4 one when there is one. With an
        upstream exit a name that does not resolve here gives ``""``: that
        exit resolves and judges it."""
        self._protected(host)
        try:
            addrs = [str(ipaddress.ip_address(host))]  # a literal needs no lookup
        except ValueError:
            loop = asyncio.get_running_loop()
            try:
                infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except OSError:
                if self.upstream is None:
                    raise
                return ""
            # IPv4 first: the networks of a delivery may carry no IPv6, and
            # a host with both kinds of address must still be reachable.
            addrs = sorted(
                {str(info[4][0]) for info in infos},
                key=lambda a: (ipaddress.ip_address(a).version, a),
            )
        if not addrs:
            raise PermissionError(f"{host} does not resolve")
        for addr in addrs:
            ip = ipaddress.ip_address(addr)
            if any(ip in net for net in self.blocked):
                raise PermissionError(f"{host} resolves to blocked address {addr}")
        self._protected(host, addrs)
        return addrs[0]

    async def _tunnel(self, host: str, port: int, correlation: str) -> Streams:
        """A tunnel to ``host:port`` through the upstream exit."""
        assert self.upstream is not None  # noqa: S101 - checked by the caller
        reader, writer = await asyncio.open_connection(*self.upstream)
        try:
            target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            writer.write(
                f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n"
                f"X-Papaia-Correlation-Id: {correlation}\r\n\r\n".encode("latin-1")
            )
            await writer.drain()
            try:
                head = await reader.readuntil(b"\r\n\r\n")
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
                raise ConnectionError("the upstream exit sent no answer") from exc
            lines = head.decode("latin-1").split("\r\n")
            status = lines[0].split(" ", 2)[1:2]
            if status == ["200"]:
                return reader, writer
            if status != ["403"]:
                raise ConnectionError("the upstream exit could not open the tunnel")
            code = "refused"
            for line in lines[1:]:
                name, _, value = line.partition(":")
                if name.strip().lower() == "x-papaia-error" and _ERROR_CODE.fullmatch(
                    value.strip()
                ):
                    code = value.strip()
            raise RefusedError(code, f"the upstream exit refused {host}: {code}")
        except BaseException:
            writer.close()
            raise

    async def _open(self, host: str, ip: str, port: int, correlation: str) -> Streams:
        if self.upstream is None:
            return await asyncio.wait_for(self.dial(ip, port), UPSTREAM_TIMEOUT_S)
        return await asyncio.wait_for(self._tunnel(host, port, correlation), UPSTREAM_TIMEOUT_S)

    def _deny(self, exc: OSError, meta: dict[str, Any]) -> bytes:
        """Log and count a refusal; the answer for a ``CONNECT`` caller."""
        extra: dict[str, Any] = {}
        answer = b"HTTP/1.1 403 Forbidden\r\n\r\n"
        if isinstance(exc, RefusedError):
            extra["error_class"] = exc.error_class
            if exc.entry:
                extra["entry"] = exc.entry
            if exc.error_class == protected_hosts.ERROR_CLASS:
                extra["event"] = protected_hosts.EVENT
            answer = f"HTTP/1.1 403 Forbidden\r\nX-Papaia-Error: {exc.error_class}\r\n\r\n".encode()
        log(verdict="denied", reason=str(exc), **extra, **meta)
        self._count(meta["provider"], "denied")
        return answer

    @staticmethod
    async def pipe(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter, counter: list[int]
    ) -> None:
        try:
            while data := await reader.read(CHUNK):
                counter[0] += len(data)
                writer.write(data)
                await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()

    async def splice(
        self,
        client_r: asyncio.StreamReader,
        client_w: asyncio.StreamWriter,
        ip: str,
        port: int,
        meta: dict[str, Any],
        *,
        host: str,
        greeting: bytes = b"",
    ) -> None:
        try:
            up_r, up_w = await self._open(host, ip, port, meta["correlation_id"])
        except RefusedError as exc:  # the upstream exit refused the target
            answer = self._deny(exc, meta)
            if greeting:
                client_w.write(answer)
            client_w.close()
            return
        except (OSError, TimeoutError) as exc:
            log(verdict="upstream_failed", error=type(exc).__name__, **meta)
            self._count(meta["provider"], "upstream_failed")
            if greeting:
                client_w.write(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            client_w.close()
            return
        log(verdict="allowed", **meta)
        self._count(meta["provider"], "allowed")
        if greeting:
            client_w.write(greeting)
            await client_w.drain()
        up, down = [0], [0]
        await asyncio.gather(self.pipe(client_r, up_w, up), self.pipe(up_r, client_w, down))
        log(verdict="closed", bytes_out=up[0], bytes_in=down[0], pinned_ip=ip, **meta)
        self._count(meta["provider"], "closed")

    def forward_handler(self, provider: str, fwd: dict[str, Any]) -> Handler:
        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            meta = {
                "provider": provider,
                "connection": fwd["connection"],
                "mode": "forward",
                "target": f"{fwd['host']}:{fwd['port']}",
                "peer": w.get_extra_info("peername")[0],
                "via": self.via,
                "correlation_id": _correlation(),
            }
            try:
                ip = await self.resolve_checked(fwd["host"], int(fwd["port"]))
            except OSError as exc:  # PermissionError is an OSError
                self._deny(exc, meta)
                w.close()
                return
            await self.splice(r, w, ip, int(fwd["port"]), meta, host=str(fwd["host"]))

        return handle

    def connect_handler(
        self, provider: str, allowed: set[str] | frozenset[str], *, approved: bool = True
    ) -> Handler:
        async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            peer = w.get_extra_info("peername")[0]
            try:
                head = await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT_S)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
                w.close()
                return
            parts = head.split(b"\r\n", 1)[0].decode("latin-1").split()
            if len(parts) != 3 or parts[0] != "CONNECT":  # noqa: PLR2004
                log(verdict="denied", provider=provider, peer=peer, reason="method")
                self._count(provider, "denied")
                w.write(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                w.close()
                return
            target = parts[1].lower()
            host, _, port_s = target.rpartition(":")
            meta = {
                "provider": provider,
                "mode": "connect",
                "target": target,
                "peer": peer,
                "via": self.via,
                "correlation_id": _correlation(head),
            }
            listed = target in allowed or (approved and target in self.targets.of(provider))
            if not listed or not port_s.isdigit():
                log(verdict="denied", reason="not in target list", **meta)
                self._count(provider, "denied")
                w.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")
                w.close()
                return
            try:
                ip = await self.resolve_checked(host, int(port_s))
            except OSError as exc:
                w.write(self._deny(exc, meta))
                w.close()
                return
            await self.splice(
                r,
                w,
                ip,
                int(port_s),
                meta,
                host=host,
                greeting=b"HTTP/1.1 200 Connection established\r\n\r\n",
            )

        return handle

    async def start(self) -> None:
        for provider, spec in self.config["providers"].items():
            listen = spec["listen"]
            allowed = {f"{c['host']}:{c['port']}".lower() for c in spec.get("connect", [])}
            port = int(spec.get("connect_port", CONNECT_PORT))
            self.servers.append(
                await asyncio.start_server(self.connect_handler(provider, allowed), listen, port)
            )
            for fwd in spec.get("forwards", []):
                self.servers.append(
                    await asyncio.start_server(
                        self.forward_handler(provider, fwd), listen, int(fwd["listen_port"])
                    )
                )
            log(
                event="listening",
                provider=provider,
                listen=listen,
                connect=sorted(allowed),
                forwards={
                    str(f["listen_port"]): f"{f['host']}:{f['port']}"
                    for f in spec.get("forwards", [])
                },
            )

        for name, spec in self.config.get("channels", {}).items():
            allowed_c = self.channels.get(name, frozenset())
            if not allowed_c:
                continue  # nothing to reach: no listener
            self.servers.append(
                await asyncio.start_server(
                    self.connect_handler(name, allowed_c, approved=False),
                    spec["listen"],
                    int(spec.get("connect_port", CONNECT_PORT)),
                )
            )
            log(event="listening", channel=name, listen=spec["listen"], connect=sorted(allowed_c))

    async def close(self) -> None:
        for server in self.servers:
            server.close()
            await server.wait_closed()
        self.servers.clear()


_PROVIDER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def named_providers(config: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    """The configuration with every provider under the name it has in this
    installation. An entry with ``name_env`` is a leg whose provider the
    operator names (the link bridge of an add-on, ADR 0118): it listens under
    the name in that variable and not at all while the variable is empty."""
    providers: dict[str, Any] = {}
    renamed: list[tuple[str, str, Any]] = []
    for key, spec in config.get("providers", {}).items():
        variable = spec.get("name_env")
        if variable is None:
            providers[key] = spec
        elif env.get(variable, "").strip():
            renamed.append((variable, env[variable].strip(), spec))
    for variable, name, spec in renamed:
        if not _PROVIDER_NAME.fullmatch(name) or name in providers:
            raise ValueError(f"{variable}={name!r} is no free provider name")
        providers[name] = spec
    return {**config, "providers": providers}


def load_config(path: Path, env: Mapping[str, str]) -> dict[str, Any]:
    """The configuration file with the subnet base of ``env`` resolved."""
    config = json.loads(path.read_text("utf-8"))
    if not isinstance(config, dict):
        raise ValueError(f"{path}: the configuration is no object")
    return subnet_base.resolve(config, env)


async def _run(
    config: dict[str, Any], targets: Path | None
) -> None:  # pragma: no cover - process entry point
    env = dict(os.environ)
    telemetry = Telemetry.from_env(env, "flow-egress")
    egress = Egress(
        named_providers(config, env),
        targets=targets,
        registry=telemetry.registry,
        channels=channel_targets(config, env),
        protected=protected_hosts.from_env(env),
        upstream=upstream_of(env),
    )
    log(event="exit", via=egress.via, protected_hosts=egress.protected.path is not None)
    await egress.start()
    async with telemetry.running():
        await asyncio.gather(*(s.serve_forever() for s in egress.servers))


def main() -> None:  # pragma: no cover - process entry point
    security_profile.enforce(os.environ)
    try:
        config = load_config(Path(sys.argv[1]), os.environ)
    except subnet_base.SubnetBaseError as exc:
        sys.exit(f"flow-egress: {exc}")
    asyncio.run(_run(config, Path(sys.argv[2]) if len(sys.argv) > 2 else None))  # noqa: PLR2004
