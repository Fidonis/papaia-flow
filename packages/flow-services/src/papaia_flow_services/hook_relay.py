"""``flow-hook-relay``: the way in for senders' webhooks in the add-on (ADR 0207).

The core's reverse proxy gives the host key ``hooks`` a host name of its own
and forwards everything on it to this relay; it knows no paths and no rate
limits. The relay is what the edge of the standalone delivery is there
(ADR 0200): the only member of the add-on's network ``app`` that reaches the
webhook receiver, over the internal network they share and nothing else.

It forwards only ``POST /hooks/{path}`` with a path the receiver can serve,
the query unchanged, and answers everything else with ``404``. A body above
:data:`MAX_BODY` (GW-04) gets ``413`` unread, a sender above
:data:`RATE_PER_S` requests per second (burst :data:`BURST`) gets ``429``.
The sender is the last entry of ``X-Forwarded-For``, which the core's proxy
appends, else the peer (as on the way in of flow-api). Request headers pass
except those of the hop (signature headers differ per sender, the receiver
decides what a run sees); of the answer, status, body and its headers except
those of the hop.

The relay holds no secret and checks no signature: the receiver verifies
every hook and flow-ingress every event.

Environment: ``FLOW_HOOK_EDGE_PORT`` (default 8080),
``FLOW_HOOK_RELAY_UPSTREAM`` (the plain listener of the receiver), optional
``FLOW_HOOK_RELAY_CERT``/``FLOW_HOOK_RELAY_KEY`` (the server certificate of
the suite PKI, ADR 0128). Like the way in of flow-api (betrieb K-03) the
listener follows what the core's proxy speaks: plain HTTP in ``standard``,
also with a certificate handed over; TLS under ``kritis``, which refuses the
relay without the certificate.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services import edge, security_profile, suite_pki

log = logging.getLogger("papaia.flow.hook-relay")

MAX_BODY = 1024 * 1024  # GW-04
RATE_PER_S = 20.0
BURST = 40
SENDERS_MAX = 10_000
CERT_ENV = "FLOW_HOOK_RELAY_CERT"
KEY_ENV = "FLOW_HOOK_RELAY_KEY"
# Above the longest wait of a caller for the answer of its run (ADR 0121: 30 s).
TIMEOUT_S = 35.0
DEFAULT_PORT = 8080
# The path pattern of the receiver (papaia_flow_providers.webhook).
PATH = re.compile(r"[a-z0-9][a-z0-9-]{7,62}")
HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
# httpx hands the body decoded; its encoding and the receiver's own
# server headers do not pass.
NOT_ANSWERED = HOP | {"content-encoding", "server", "date"}

_TEXT = {404: "not found", 413: "too large", 429: "too many requests", 503: "unavailable"}


def _answer(status: int, retry_after: str | None = None) -> JSONResponse:
    headers = {"retry-after": retry_after} if retry_after else None
    return JSONResponse({"status": _TEXT[status]}, status_code=status, headers=headers)


def limiter() -> edge.AuthLimiter:
    """A token bucket per sender (the limiter of flow-api's way in)."""
    return edge.AuthLimiter(rate=RATE_PER_S, burst=BURST, max_clients=SENDERS_MAX)


def tls_of(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    """Certificate and key of the listener: only under ``kritis``."""
    if security_profile.profile_of(env) != security_profile.KRITIS:
        return None, None
    return env.get(CERT_ENV, "").strip() or None, env.get(KEY_ENV, "").strip() or None


@dataclass
class HookRelay:
    """Forwards the hooks to ``upstream`` (the receiver)."""

    upstream: str
    http: httpx.AsyncClient
    limits: edge.AuthLimiter = field(default_factory=limiter)

    async def hook(self, request: Request) -> Response:
        path = request.path_params["path"]
        if not PATH.fullmatch(path):
            return _answer(404)
        wait = self.limits.take(edge.client_address(request.scope))
        if wait is not None:
            return _answer(429, str(wait))
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY):
            return _answer(413)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY:
                return _answer(413)
        headers = [(k, v) for k, v in request.headers.items() if k.lower() not in HOP]
        url = f"{self.upstream.rstrip('/')}/hooks/{path}"
        if request.url.query:
            url += "?" + request.url.query
        try:
            answer = await self.http.post(
                url, content=body, headers=headers, timeout=TIMEOUT_S, follow_redirects=False
            )
        except httpx.HTTPError as exc:
            log.warning("receiver unreachable: %s", type(exc).__name__)
            return _answer(503, "30")
        passed = [(k, v) for k, v in answer.headers.items() if k.lower() not in NOT_ANSWERED]
        response = Response(answer.content, status_code=answer.status_code)
        for key, value in passed:
            response.headers.append(key, value)
        return response

    def app(self) -> Starlette:
        async def fallback(_request: Request, _exc: Exception) -> Response:
            return _answer(404)

        return Starlette(
            routes=[Route("/hooks/{path}", self.hook, methods=["POST"])],
            exception_handlers={404: fallback, 405: fallback},
        )


async def serve(env: Mapping[str, str]) -> None:  # pragma: no cover - process entry point
    async with httpx.AsyncClient(trust_env=False) as http:
        relay = HookRelay(env["FLOW_HOOK_RELAY_UPSTREAM"], http)
        cert, key = tls_of(env)
        config = uvicorn.Config(
            relay.app(),
            host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - see compose
            port=int(env.get("FLOW_HOOK_EDGE_PORT", "") or DEFAULT_PORT),
            lifespan="off",
            log_level="warning",
            proxy_headers=False,
            ssl_certfile=cert,
            ssl_keyfile=key,
            timeout_keep_alive=KEEP_ALIVE_SECONDS,
        )
        server = uvicorn.Server(config)

        def restart() -> None:
            server.should_exit = True

        # New files of the suite PKI: stop and restart with them (ADR 0128).
        pki_watch = suite_pki.start_watch(env, restart)  # noqa: F841 - runs with the loop
        await server.serve()


def main() -> None:  # pragma: no cover - process entry point
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
    security_profile.enforce(os.environ)
    asyncio.run(serve(dict(os.environ)))
