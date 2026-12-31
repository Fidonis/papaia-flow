"""``flow-module-relay``: Flow for other modules of the suite (ADR 0127, ADR 0162, ADR 0221).

Other modules (papaia Studio, the assistant, the personal area) call Flow as
the signed-in person: their gateway exchanges the person's token for the
audience ``flow`` and calls the relay, the only member of the shared module
network that reaches flow-api. The relay forwards exactly the routes of
:data:`papaia_flow_services.relay_routes.ROUTES` (published as
``contract/relay-routes.yaml``, FL-22) and answers every other path with
``404``: no other API route, no probe of flow-api, no metrics and no command
listener of flow-control are reachable through it. Of the MCP surfaces only
``POST /mcp/use`` passes, the address of the catalog entry ``flow.use`` (ADR
0221). The surface answers plain JSON, so the relay needs no stream. Any other
method there gets ``405`` from the relay, as from flow-api: a client of the
Streamable HTTP transport reads that as "no stream here", a ``404`` as a fault.
``GET /healthz`` is answered by the relay itself, in the platform kit's form
``healthz.v1`` (``{"status": "ok"}``), for the core's ``doctor``, which asks
it at the address of the catalog entry ``flow.runs`` (ADR 0203).

Before forwarding it refuses what flow-api would refuse anyway, so a module
learns nothing else: a request without a bearer token that reads as a JWT
gets ``401``; a token whose authorised party (``azp``) is not named for the
route, or a token of a service account (no ``sid``, or ``client_id``), gets
``403`` (FLO-36-A3). ``/mcp/use`` names no clients: a token without the
audience ``papaia-flow-use`` gets ``403`` there, also one for ``flow``, which
flow-api itself would take. The relay holds no key and checks no signature:
flow-api verifies the token (issuer, audience, person) and applies its own
permissions per person, so a forged claim never gets further than flow-api's
``401``.

Without a connection to flow-api the relay answers ``503
FLOW-RELAY-NOT-SENT``: nothing was sent, so no run began. ``503
FLOW-RELAY-UNAVAILABLE`` says that the call broke off after the connection was
made; whether flow-api acted on it is not known.

Only the request headers a call needs pass (authorization, content type,
idempotency key, request and correlation id, languages and the origin label
``X-Papaia-Origin-Label``, one plain line); the body is limited to
:data:`MAX_BODY` bytes (``/mcp/use``: the limit of the surface itself, and no
origin label passes there). Of the answer, status, body and the headers
``content-type``, ``cache-control``, ``retry-after`` and ``www-authenticate``
pass.

Environment: ``FLOW_RELAY_PORT`` (default 8080), ``FLOW_RELAY_UPSTREAM``
(https base of flow-api), ``FLOW_RELAY_UPSTREAM_CA`` (CA of its certificate),
optional ``FLOW_RELAY_CERT``/``FLOW_RELAY_KEY`` (the server certificate of
the suite PKI, ADR 0128).

Transport (ADR 0203): the listener speaks what the platform catalog names
for ``flow.runs``. The core hands the suite PKI to every add-on in every
profile, but writes the address as ``http`` in ``standard`` and as
``https`` under ``kritis`` only. The relay therefore serves plain HTTP in
``standard``, also with a certificate handed over, and TLS under ``kritis``,
where the profile refuses it without one (:func:`listener_tls`), as the way
in of flow-api does.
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

from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS
from papaia_flow_services import relay_routes, security_profile, suite_pki
from papaia_flow_services.relay_routes import ORIGIN_HEADER, PARAMETERS, RelayRoute

log = logging.getLogger("papaia.flow.relay")

MAX_BODY = 1024 * 1024
# The limit of flow-api's MCP surface (mcp.BODY_MAX_BYTES), so that the relay
# takes what the surface takes.
MCP_MAX_BODY = MAX_BODY + 64 * 1024
TIMEOUT_S = 30.0
DEFAULT_PORT = 8080
HEALTHZ = "/healthz"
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


def listener_tls(env: Mapping[str, str]) -> tuple[str | None, str | None]:
    """Certificate and key of the listener: only under ``kritis``; in
    ``standard`` the catalog names the relay with ``http``. Set together or
    not at all; a wrong setting stops the start (ValueError)."""
    cert = env.get("FLOW_RELAY_CERT", "").strip() or None
    key = env.get("FLOW_RELAY_KEY", "").strip() or None
    if (cert is None) != (key is None):
        raise ValueError("FLOW_RELAY_CERT and FLOW_RELAY_KEY are set together or not at all")
    try:
        profile = security_profile.profile_of(env)
    except security_profile.ProfileError as exc:
        raise ValueError(str(exc)) from exc
    if profile != security_profile.KRITIS:
        return None, None
    return cert, key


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
    (or a token without its audience) or a service account; None when the call
    may go on to flow-api."""
    claims = _claims(authorization)
    if claims is None or not isinstance(claims.get("sub"), str) or not claims["sub"]:
        return _problem(401, "FLOW-RELAY-UNAUTHENTICATED", "a person token is required")
    if route.audience:
        aud = claims.get("aud")
        if route.audience not in (aud if isinstance(aud, list) else [aud]):
            return _problem(
                403,
                "FLOW-RELAY-AUDIENCE",
                f"the token is not for {route.audience}; the client needs a confirmed pairing",
            )
    elif not isinstance(azp := claims.get("azp"), str) or azp not in route.callers:
        return _problem(403, "FLOW-RELAY-CLIENT-REFUSED", "this client may not call this route")
    if "client_id" in claims or not isinstance(claims.get("sid"), str) or not claims["sid"]:
        return _problem(403, "FLOW-RELAY-PERSON-ONLY", "only persons call Flow through the relay")
    return None


@dataclass
class ModuleRelay:
    """Forwards the module routes to ``upstream`` (flow-api)."""

    upstream: str
    http: httpx.AsyncClient

    async def _forward(self, request: Request, route: RelayRoute, path: str) -> Response:
        tools = route is relay_routes.MCP_USE
        body = await request.body()
        limit = MCP_MAX_BODY if tools else MAX_BODY
        if len(body) > limit:
            return _problem(413, "FLOW-RELAY-TOO-LARGE", f"at most {limit} bytes")
        headers = {h: request.headers[h] for h in PASSED_REQUEST if h in request.headers}
        if not tools and ORIGIN_HEADER in request.headers:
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
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # No connection was made, so flow-api got nothing: the caller may
            # treat the call as never made. Every other failure below may
            # have come after flow-api began to act on it.
            log.warning("no connection to flow-api: %s", type(exc).__name__)
            return _problem(503, "FLOW-RELAY-NOT-SENT", "no connection to flow-api, nothing sent")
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
            return await self._forward(request, route, path)

        return endpoint

    def app(self) -> Starlette:
        async def fallback(_request: Request, _exc: Exception) -> Response:
            return _not_here()

        async def other_method(request: Request, _exc: Exception) -> Response:
            if request.url.path != relay_routes.MCP_USE.full_path:
                return _not_here()
            answer = _problem(405, "FLOW-RELAY-METHOD", "the tools are called with POST")
            answer.headers["allow"] = relay_routes.MCP_USE.method
            return answer

        async def healthz(_request: Request) -> Response:
            # The relay's own liveness; never forwarded, names nothing.
            return JSONResponse({"status": "ok"}, headers={"cache-control": "no-store"})

        # Fixed paths before templated ones (/me/tasks/summary before /tasks/{task}).
        ordered = sorted(relay_routes.ROUTES, key=lambda r: "{" in r.path)
        return Starlette(
            routes=[
                Route(HEALTHZ, healthz, methods=["GET"]),
                *(Route(r.full_path, self._endpoint(r), methods=[r.method]) for r in ordered),
            ],
            exception_handlers={404: fallback, 405: other_method},
        )


def upstream_client(env: Mapping[str, str]) -> httpx.AsyncClient:
    """TLS to flow-api, verified against the CA of its certificate."""
    context = ssl.create_default_context(cafile=env["FLOW_RELAY_UPSTREAM_CA"])
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return httpx.AsyncClient(verify=context)


async def serve(env: Mapping[str, str]) -> None:  # pragma: no cover - process entry point
    async with upstream_client(env) as http:
        relay = ModuleRelay(env["FLOW_RELAY_UPSTREAM"], http)
        cert, key = listener_tls(env)
        config = uvicorn.Config(
            relay.app(),
            host=env.get("FLOW_LISTEN_HOST", "0.0.0.0"),  # noqa: S104 - see compose
            port=int(env.get("FLOW_RELAY_PORT", "") or DEFAULT_PORT),
            lifespan="off",
            log_level="warning",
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
