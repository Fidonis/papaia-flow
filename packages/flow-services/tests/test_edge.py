"""The way in from the reverse proxy of the core (FLO-44, generation-12 ingress).

The core's proxy forwards every path of the Flow host to the listener of
``FLOW_API_EDGE_PORT``. Only the API, the MCP surfaces, security.txt and
``/healthz`` pass; readiness, metrics and every other path end there with
404, as the proxy fragment of earlier bundles did. The same listener is the
catalog address of ``flow.use`` and ``flow.me`` (ADR 0184).
"""

from __future__ import annotations

import asyncio
from collections.abc import MutableMapping
from typing import Any

import httpx
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from papaia_flow_services import edge, health, security_profile


def _inner() -> Starlette:
    async def echo(request: Request) -> PlainTextResponse:
        return PlainTextResponse(f"inner {request.url.path}")

    return Starlette(routes=[Route("/{path:path}", echo, methods=["GET", "POST"])])


def _get(path: str, method: str = "GET") -> httpx.Response:
    async def call() -> httpx.Response:
        transport = httpx.ASGITransport(app=edge.EdgeFilter(_inner()))
        async with httpx.AsyncClient(transport=transport, base_url="http://flow-api") as client:
            return await client.request(method, path)

    return asyncio.run(call())


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/runs",
        "/api/v1/me/tasks",
        "/mcp/use",
        "/mcp/author/",
        "/.well-known/security.txt",
    ],
)
def test_api_mcp_and_security_txt_pass(path: str) -> None:
    answer = _get(path)
    assert answer.status_code == 200  # noqa: PLR2004
    assert answer.text == f"inner {path}"


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/healthz/",
        "/readyz",
        "/metrics",
        "/api",
        "/mcp",
        "/apix/v1",
        "/api/../readyz",
        "/api//v1/runs",
        "/.well-known/openid-configuration",
        "/internal/lifecycle",
    ],
)
def test_every_other_path_ends_at_the_edge(path: str) -> None:
    answer = _get(path)
    assert answer.status_code == 404  # noqa: PLR2004
    assert answer.json()["code"] == "FLOW-EDGE-NOT-SERVED"
    assert answer.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/me/settings",
        "/api/v1/me/data/summary",
        "/api/v1/me/data/export",
        "/api/v1/me/data/notifications/erase",
        "/api/v1/me/delegations",
    ],
)
def test_the_routes_of_the_personal_area_pass(path: str) -> None:
    # flow.me names this listener (ADR 0184): the area calls these routes here.
    assert edge.served(path)
    assert _get(path).text == f"inner {path}"


def test_healthz_passes_for_the_doctor_of_the_core() -> None:
    # Every catalog address answers /healthz in the kit form (ADR 0184); the
    # inner application gives the body, the edge only lets it through.
    assert edge.served("/healthz")
    assert edge.served("/healthz", console=True)
    assert _get("/healthz").text == "inner /healthz"
    assert not edge.served("/readyz", console=True)
    assert not edge.served("/metrics", console=True)


@pytest.mark.parametrize("console", [False, True])
def test_healthz_answers_the_kit_form_without_a_token(console: bool) -> None:
    # flow-api's own /healthz behind the edge: healthz.v1 and nothing else.
    async def call(path: str) -> httpx.Response:
        app = edge.EdgeFilter(Starlette(routes=health.health_routes()), console=console)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://flow-api") as client:
            return await client.get(path)

    answer = asyncio.run(call("/healthz"))
    assert answer.status_code == 200  # noqa: PLR2004
    assert answer.json() == {"status": "ok"}
    assert answer.headers["cache-control"] == "no-store"
    assert asyncio.run(call("/readyz")).status_code == 404  # noqa: PLR2004


@pytest.mark.parametrize("path", ["/api/v1/..", "/mcp/.", "/api/v1/runs/../../healthz"])
def test_a_dot_segment_is_refused(path: str) -> None:
    # The server hands the decoded path to the filter; %2e%2e arrives as "..".
    assert not edge.served(path)


def test_a_websocket_is_closed() -> None:
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "websocket.connect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    scope: MutableMapping[str, Any] = {"type": "websocket", "path": "/mcp/use", "headers": []}
    asyncio.run(edge.EdgeFilter(_inner())(scope, receive, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_no_edge_listener_without_a_port() -> None:
    assert edge.listener_from({}) is None
    assert edge.listener_from({edge.PORT_ENV: " "}) is None


TLS_PAIR = {edge.CERT_ENV: "/tls/tls.crt", edge.KEY_ENV: "/tls/tls.key"}


def test_the_listener_reads_port_and_tls() -> None:
    plain = edge.listener_from({edge.PORT_ENV: "8080", "FLOW_API_PORT": "8444"})
    assert plain == edge.EdgeListener(port=8080, cert=None, key=None)
    kritis = {"FLOW_SECURITY_PROFILE": "kritis", edge.PORT_ENV: "8080", **TLS_PAIR}
    tls = edge.listener_from(kritis)
    assert tls == edge.EdgeListener(port=8080, cert="/tls/tls.crt", key="/tls/tls.key")


@pytest.mark.parametrize("profile", ["", "standard"])
def test_standard_serves_plain_http_even_with_the_suite_pki(profile: str) -> None:
    # The core's proxy forwards add-on ingress with plain HTTP (CORE-021), and
    # the core sets PAPAIA_PKI_DIR in every profile: in standard the way in
    # must speak HTTP, or the proxy cannot reach Flow (FLO-44-A1).
    env = {"FLOW_SECURITY_PROFILE": profile, edge.PORT_ENV: "8080", **TLS_PAIR}
    assert edge.listener_from(env) == edge.EdgeListener(port=8080, cert=None, key=None)


def test_an_unknown_profile_stops_the_start_of_the_way_in() -> None:
    env = {"FLOW_SECURITY_PROFILE": "lax", edge.PORT_ENV: "8080", **TLS_PAIR}
    with pytest.raises(ValueError, match="FLOW_SECURITY_PROFILE"):
        edge.listener_from(env)


@pytest.mark.parametrize(
    "env",
    [
        {edge.PORT_ENV: "0"},
        {edge.PORT_ENV: "65536"},
        {edge.PORT_ENV: "80a"},
        {edge.PORT_ENV: "-1"},
        {edge.PORT_ENV: "8444", "FLOW_API_PORT": "8444"},
        {edge.PORT_ENV: "8080", edge.CERT_ENV: "/tls/tls.crt"},
        {edge.PORT_ENV: "8080", edge.KEY_ENV: "/tls/tls.key"},
    ],
)
def test_a_wrong_setting_stops_the_start(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=edge.PORT_ENV + "|" + edge.CERT_ENV):
        edge.listener_from(env)


def test_kritis_refuses_the_way_in_without_tls() -> None:
    kritis = {"FLOW_SECURITY_PROFILE": "kritis", "FLOW_API_PORT": "8444"}
    plain = {**kritis, "FLOW_API_RATE_PER_S": "20", edge.PORT_ENV: "8080"}
    found = [f.variable for f in security_profile.findings(plain)]
    assert found == [edge.CERT_ENV]
    with pytest.raises(security_profile.ProfileError, match=edge.CERT_ENV):
        security_profile.enforce(plain)
    hardened = {**plain, edge.CERT_ENV: "/tls/tls.crt", edge.KEY_ENV: "/tls/tls.key"}
    assert security_profile.findings(hardened) == []
    # Without the way in (standalone, its own edge) nothing is asked for.
    assert security_profile.findings({**kritis, "FLOW_API_RATE_PER_S": "20"}) == []
