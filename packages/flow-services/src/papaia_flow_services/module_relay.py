"""``flow-module-relay``: the Flow API for other modules of the suite (ADR 0127, ADR 0162).

Other modules (papaia Studio, the assistant, the personal area) call Flow as
the signed-in person: their gateway exchanges the person's token for the
audience ``flow`` and calls the relay, the only member of the shared module
network that reaches flow-api. The relay forwards exactly the routes of
:data:`papaia_flow_services.relay_routes.ROUTES` (published as
``contract/relay-routes.yaml``, FL-22) and answers every other path with
``404``: no other API route, no MCP surface, no probe, no metrics and no
command listener of flow-control are reachable through it.

Before forwarding it refuses what flow-api would refuse anyway, so a module
learns nothing else: a request without a bearer token that reads as a JWT
gets ``401``; a token whose authorised party (``azp``) is not named for the
route, or a token of a service account (no ``sid``, or ``client_id``), gets
``403`` (FLO-36-A3). The relay holds no key and checks no signature: flow-api
verifies the token (issuer, audience ``flow``, person) and applies its own
permissions per person, so a forged claim never gets further than flow-api's
``401``.

Only the request headers a call needs pass (authorization, content type,
idempotency key, request and correlation id, languages and the origin label
``X-Papaia-Origin-Label``, one plain line); the body is limited to
:data:`MAX_BODY` bytes. Of the answer, status, body and the headers
``content-type``, ``cache-control``, ``retry-after`` and ``www-authenticate``
pass.

Environment: ``FLOW_RELAY_PORT`` (default 8080), ``FLOW_RELAY_UPSTREAM``
(https base of flow-api), ``FLOW_RELAY_UPSTREAM_CA`` (CA of its certificate),
optional ``FLOW_RELAY_CERT``/``FLOW_RELAY_KEY`` (TLS of the listener, from
the suite PKI when ``PAPAIA_PKI_DIR`` is set, ADR 0128; the profile
``kritis`` refuses the relay without them).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_services import relay_routes, security_profile, suite_pki
from papaia_flow_services.relay_routes import ORIGIN_HEADER, PARAMETERS, RelayRoute

log = logging.getLogger("papaia.flow.relay")

MAX_BODY = 1024 * 1024
TIMEOUT_S = 30.0
DEFAULT_PORT = 8080
TOKEN_MAX = 16 * 1024
# Request headers a call of another module needs; everything else stays out.
PASSED_REQUEST = (
    "authorization",
    "content-type",
    "accept",
    "accept-language",
    "idempotency-key",
    "x-request-id",
    "x-papaia-correlation-id",
)
PASSED_ANSWER = ("content-type", "cache-control", "retry-after", "www-authenticate")


def _problem(status: int, code: str, detail: str) -> JSONResponse:
    headers = {"www-authenticate": "Bearer"} if status == 401 else None  # noqa: PLR2004
    return JSONResponse(
        {"type": f"urn:papaia:flow:error:{code}", "status": status, "code": code, "detail": detail},
        status_code=status,
        media_type="application/problem+json",
        headers=headers,
    )


def _not_here() -> JSONResponse:
    return _problem(404, "FLOW-RELAY-NOT-FORWARDED", "the relay forwards only the module routes")


def _claims(authorization: str | None) -> dict[str, Any] | None:
    """The claims of a bearer token that reads as a JWT, unverified; None
    for anything else. Used to refuse only, never to allow."""
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) > TOKEN_MAX:
        return None
    parts = token.split(".")
    if len(parts) != 3:  # noqa: PLR2004
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return claims if isinstance(claims, dict) else None


def refusal(route: RelayRoute, authorization: str | None) -> JSONResponse | None:
    """401 without a person token, 403 for a client not named for ``route``
    or a service account; None when the call may go on to flow-api."""
    claims = _claims(authorization)
    if claims is None or not isinstance(claims.get("sub"), str) or not claims["sub"]:
        return _problem(401, "FLOW-RELAY-UNAUTHENTICATED", "a person token is required")
    azp = claims.get("azp")
    if not isinstance(azp, str) or azp not in route.callers:
        return _problem(403, "FLOW-RELAY-CLIENT-REFUSED", "this client may not call this route")
    if "client_id" in claims or not isinstance(claims.get("sid"), str) or not claims["sid"]:
        return _problem(403, "FLOW-RELAY-PERSON-ONLY", "only persons call Flow through the relay")
    return None


@dataclass
class ModuleRelay:
    """Forwards the module routes to ``upstream`` (flow-api)."""

    upstream: str
    http: httpx.AsyncClient

    async def _forward(self, request: Request, path: str) -> Response:
        body = await request.body()
        if len(body) > MAX_BODY:
            return _problem(413, "FLOW-RELAY-TOO-LARGE", f"at most {MAX_BODY} bytes")
        headers = {h: request.headers[h] for h in PASSED_REQUEST if h in request.headers}
        if ORIGIN_HEADER in request.headers:
            label = relay_routes.origin_label(request.headers[ORIGIN_HEADER])
            if label is None:
                return _problem(400, "FLOW-RELAY-INVALID-ORIGIN", "the origin label is one line")
            headers[ORIGIN_HEADER] = label
        try:
            answer = await self.http.request(
                request.method,
                self.upstream.rstrip("/") + path,
                content=body if request.method == "POST" else None,
                headers=headers,
                timeout=TIMEOUT_S,
                follow_redirects=False,
            )
        except httpx.HTTPError as exc:
            log.warning("flow-api unreachable: %s", type(exc).__name__)
            return _problem(503, "FLOW-RELAY-UNAVAILABLE", "flow-api is not reachable")
        passed = {h: answer.headers[h] for h in PASSED_ANSWER if h in answer.headers}
        return Response(answer.content, status_code=answer.status_code, headers=passed)

    def _endpoint(self, route: RelayRoute) -> Any:
        async def endpoint(request: Request) -> Response:
            params = request.path_params
            if any(not PARAMETERS[k].fullmatch(str(v)) for k, v in params.items()):
                return _not_here()
            query = tuple(sorted(request.query_params.multi_items()))
            if query not in (route.queries or ((),)):
                return _not_here()
            refused = refusal(route, request.headers.get("authorization"))
            if refused is not None:
                return refused
            path = route.full_path.format(**params)
            if query:
                path += "?" + "&".join(f"{k}={v}" for k, v in query)
            return await self._forward(request, path)

        return endpoint

    def app(self) -> Starlette:
        async def fallback(_request: Request, _exc: Exception) -> Response:
            return _not_here()

        # Fixed paths before templated ones (/me/tasks/summary before /tasks/{task}).
        ordered = sorted(relay_routes.ROUTES, key=lambda r: "{" in r.path)
        return Starlette(
            routes=[Route(r.full_path, self._endpoint(r), methods=[r.method]) for r in ordered],
            exception_handlers={404: fallback, 405: fallback},
        )


def upstream_client(env: Mapping[str, str]) -> httpx.AsyncClient:
    """TLS to flow-api, verified against the CA of its certificate."""
    context = ssl.create_default_context(cafile=env["FLOW_RELAY_UPSTREAM_CA"])
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return httpx.AsyncClient(verify=context)


async def serve(env: Mapping[str, str]) -> None:  # pragma: no cover - process entry point
    async with upstream_client(env) as http:
        relay = ModuleRelay(env["FLOW_RELAY_UPSTREAM"], http)
        cert = env.get("FLOW_RELAY_CERT", "").strip()
        key = env.get("FLOW_RELAY_KEY", "").strip()
        config = uvicorn.Config(
            relay.app(),
            host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - see compose
            port=int(env.get("FLOW_RELAY_PORT", "") or DEFAULT_PORT),
            lifespan="off",
            log_level="warning",
            ssl_certfile=cert or None,
            ssl_keyfile=key or None,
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
