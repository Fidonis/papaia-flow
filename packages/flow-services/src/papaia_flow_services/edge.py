"""The way in from the reverse proxy of the core (FLO-44, generation-12 ingress).

In the stack the core creates the proxy host of Flow from ``integration.nginx``
of the manifest and forwards every path of that host to one port of one
service. flow-api therefore opens a second listener, ``FLOW_API_EDGE_PORT``,
in front of the same application. Only the API, the MCP surfaces,
security.txt and ``/healthz`` pass; ``/readyz``, the metrics and every other
path end there with ``404``, as the proxy fragment of earlier bundles ended
them.

The same listener is the address of flow-api in the platform catalog
(``flow.use``, ``flow.me``, ADR 0203): the personal area calls the routes of
its contract under ``/api/``, and the core's ``doctor`` asks ``/healthz`` of
every catalog address. ``/healthz`` answers the platform kit's form
``healthz.v1`` (``{"status": "ok"}``), checks nothing and names nothing, so
it passes also on the public host.

With the console turned on (``FLOW_CONSOLE_CLIENT_KEY``, ADR 0147) the
listener also passes the console: its pages under ``/`` (the kit's files
under ``/_kit/`` among them), the sign-in under ``/auth/`` and the bundle under
``/assets/``. ``/readyz``, the metrics and every ``/.well-known/`` address but
security.txt still end here. ``GET /auth/login`` needs no session and keeps a
pending sign-in, so ``/auth/`` is limited per client address
(:class:`AuthLimiter`): the core's proxy cannot be told a limit. The address
is the last entry of ``X-Forwarded-For``, the one the core's proxy appended;
earlier entries come from the caller and are not trusted. A refused request is
``FLOW-API-RATE-LIMITED`` (429) with ``Retry-After``.

With the grant page forwarded to the holder of the delegation key
(``FLOW_DELEGATION_UPSTREAM``, :mod:`papaia_flow_services.delegation_forward`)
its two paths, ``/delegation`` and ``/auth/delegation/callback``, pass as
well, also without the console, and are limited per client address like
``/auth/``: each start keeps a pending grant.

Transport (betrieb K-03): the core's proxy forwards add-on ingress with plain
HTTP, and the core hands the suite PKI (``PAPAIA_PKI_DIR``) to every add-on
in every profile. The listener therefore follows what the proxy speaks, not
whether a certificate is present: in the profile ``standard`` it serves plain
HTTP on the app network; under ``kritis`` it takes the server certificate of
flow-api (``FLOW_API_EDGE_CERT``/``_KEY``), and the profile refuses the
listener without them (:mod:`papaia_flow_services.security_profile`). The
main listener (``FLOW_API_PORT``) keeps Flow's own certificate and is
unchanged.
"""

from __future__ import annotations

import json
import math
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import Any

from papaia_flow_services import delegation_page, security_profile

PORT_ENV = "FLOW_API_EDGE_PORT"
CERT_ENV = "FLOW_API_EDGE_CERT"
KEY_ENV = "FLOW_API_EDGE_KEY"
PREFIXES = ("/api/", "/mcp/")
# /healthz: liveness in the kit form healthz.v1, for the core's doctor (ADR 0203).
EXACT = frozenset({"/.well-known/security.txt", "/healthz"})
# Never passed, also with the console: readiness with its checks and the metrics.
NOT_PUBLIC = frozenset({"/readyz", "/metrics"})
WELL_KNOWN = "/.well-known/"
AUTH_PREFIX = "/auth/"
# The grant page at the holder of the delegation key (ADR 0139, ADR 0172).
DELEGATION_PATHS = frozenset({delegation_page.PATH, delegation_page.CALLBACK_PATH})
CONSOLE_KEY_ENV = "FLOW_CONSOLE_CLIENT_KEY"
NOT_SERVED = "FLOW-EDGE-NOT-SERVED"
RATE_LIMITED = "FLOW-API-RATE-LIMITED"
# Sign-in requests per client address (docs/operations/console.md).
AUTH_RATE_PER_S = 10
AUTH_BURST = 20
AUTH_MAX_CLIENTS = 10_000
_ADDRESS_MAX = 64
# RFC 6455: policy violation.
WS_POLICY = 1008
_MAX_PORT = 65535

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
App = Callable[[Scope, Receive, Send], Awaitable[None]]


def console_on(env: Mapping[str, str]) -> bool:
    """Whether flow-api serves the console (its client key is set, ADR 0147)."""
    return bool(env.get(CONSOLE_KEY_ENV, "").strip())


def _plain(path: str) -> bool:
    """No dot segment and no empty segment but the last."""
    segments = path.split("/")[1:]
    if any(s in (".", "..") for s in segments):
        return False
    return "" not in segments[:-1]


def served(path: str, *, console: bool = False, delegation: bool = False) -> bool:
    """Whether the edge passes ``path`` (decoded, as the server hands it on).
    A dot segment or an empty segment never passes."""
    if path in EXACT or (delegation and path in DELEGATION_PATHS):
        return True
    if path.startswith(PREFIXES):
        return _plain(path)
    if not console or not path.startswith("/"):
        return False
    if path in NOT_PUBLIC or path.startswith(WELL_KNOWN):
        return False
    return _plain(path)


class AuthLimiter:
    """A token bucket per client address for ``/auth/``; the oldest of
    ``max_clients`` addresses gives way, so the table stays bounded."""

    def __init__(
        self,
        *,
        rate: float = AUTH_RATE_PER_S,
        burst: int = AUTH_BURST,
        max_clients: int = AUTH_MAX_CLIENTS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rate = rate
        self.burst = burst
        self.max_clients = max_clients
        self.clock = clock
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._buckets)

    def take(self, address: str) -> int | None:
        """``None`` when the request may pass, else the seconds to wait."""
        now = self.clock()
        tokens, seen = self._buckets.pop(address, (float(self.burst), now))
        tokens = min(float(self.burst), tokens + (now - seen) * self.rate)
        allowed = tokens >= 1.0
        if allowed:
            tokens -= 1.0
        self._buckets[address] = (tokens, now)
        while len(self._buckets) > self.max_clients:
            self._buckets.popitem(last=False)
        if allowed:
            return None
        return max(1, math.ceil((1.0 - tokens) / self.rate))


def client_address(scope: Scope) -> str:
    """The last entry of ``X-Forwarded-For`` (appended by the core's proxy),
    else the peer of the connection."""
    forwarded = [
        bytes(value)
        for name, value in scope.get("headers") or []
        if name.lower() == b"x-forwarded-for"
    ]
    if forwarded:
        # Of several headers the last one is the proxy's own.
        last = forwarded[-1].decode("latin-1").rsplit(",", 1)[-1].strip()
        if last:
            return last[:_ADDRESS_MAX]
    client = scope.get("client")
    return str(client[0]) if client else "-"


def _problem(code: str, status: int, detail: str) -> bytes:
    return json.dumps(
        {
            "type": f"urn:papaia:flow:error:{code}",
            "status": status,
            "code": code,
            "detail": detail,
        }
    ).encode()


_BODY = _problem(
    NOT_SERVED, 404, "the Flow host serves the console, the API and the MCP surfaces only"
)
_LIMITED = _problem(RATE_LIMITED, 429, "too many sign-in requests from this address")


async def _answer(send: Send, status: int, body: bytes, *extra: tuple[bytes, bytes]) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/problem+json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
                *extra,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


class EdgeFilter:
    """ASGI wrapper of the application behind the way in from the proxy."""

    def __init__(
        self,
        app: App,
        *,
        console: bool = False,
        delegation: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.app = app
        self.console = console
        self.delegation = delegation
        self.limiter = AuthLimiter(clock=clock)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope.get("type")
        if kind == "websocket":
            # No surface of Flow speaks websocket; the proxy host has it off.
            await send({"type": "websocket.close", "code": WS_POLICY})
            return
        if kind == "http":
            path = str(scope.get("path", ""))
            if not served(path, console=self.console, delegation=self.delegation):
                await _answer(send, 404, _BODY)
                return
            if (self.console and path.startswith(AUTH_PREFIX)) or (
                self.delegation and path in DELEGATION_PATHS
            ):
                wait = self.limiter.take(client_address(scope))
                if wait is not None:
                    await _answer(send, 429, _LIMITED, (b"retry-after", str(wait).encode()))
                    return
        await self.app(scope, receive, send)


@dataclass(frozen=True)
class EdgeListener:
    port: int
    cert: str | None
    key: str | None


def listener_from(env: Mapping[str, str]) -> EdgeListener | None:
    """The listener of ``FLOW_API_EDGE_PORT``; ``None`` when unset (standalone:
    the delivery's own edge reaches the main listener). TLS only under
    ``kritis``; in ``standard`` a handed-over certificate is not used, since
    the core's proxy forwards plain HTTP. A wrong setting stops the start
    (ValueError) and is never corrected."""
    text = env.get(PORT_ENV, "").strip()
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= _MAX_PORT:
        raise ValueError(f"{PORT_ENV} must be a port from 1 to {_MAX_PORT}, not {text!r}")
    port = int(text)
    if env.get("FLOW_API_PORT", "").strip() == text:
        raise ValueError(f"{PORT_ENV} must differ from FLOW_API_PORT")
    cert = env.get(CERT_ENV, "").strip() or None
    key = env.get(KEY_ENV, "").strip() or None
    if (cert is None) != (key is None):
        raise ValueError(f"{CERT_ENV} and {KEY_ENV} are set together or not at all")
    try:
        profile = security_profile.profile_of(env)
    except security_profile.ProfileError as exc:
        raise ValueError(str(exc)) from exc
    if profile != security_profile.KRITIS:
        return EdgeListener(port=port, cert=None, key=None)
    return EdgeListener(port=port, cert=cert, key=key)
