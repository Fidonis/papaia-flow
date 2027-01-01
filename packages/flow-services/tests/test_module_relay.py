"""The relay of the Flow API for other modules (ADR 0127, FLOW-P01)."""

from __future__ import annotations

import asyncio
import base64
import functools
import json
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from papaia_flow_services import mcp, names, relay_routes, security_profile
from papaia_flow_services.module_relay import MAX_BODY, MCP_MAX_BODY, ModuleRelay, listener_tls
from papaia_flow_services.relay_routes import ASSISTANT, ME, MESSENGER, STUDIO

UPSTREAM = "https://flow-api:8444"
ROOT = Path(__file__).resolve().parents[3]


def _part(data: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def bearer(azp: str | None = STUDIO, **claims: Any) -> dict[str, str]:
    """A token as the relay sees it: it reads the claims, flow-api verifies
    the signature. A person token carries ``sub`` and ``sid``; a claim set to
    None is left out."""
    merged = {"sub": "ben", "sid": "s-1", "azp": azp} | claims
    body = {k: v for k, v in merged.items() if v is not None}
    token = f"{_part({'alg': 'RS256', 'kid': 'k1'})}.{_part(body)}.c2ln"
    return {"Authorization": f"Bearer {token}"}


def _sync(fn: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(fn(*args, **kwargs))

    return run


class Upstream:
    """flow-api as the relay sees it: records what arrives."""

    def __init__(self) -> None:
        self.seen: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if request.url.path == "/api/v1/runs":
            return httpx.Response(
                201,
                json={"run_id": 7, "state": "running"},
                headers={"content-type": "application/json", "x-internal": "no"},
            )
        if request.url.path.endswith("/signals"):
            return httpx.Response(200, json={"workflow": "leave", "signal": "s", "woken": 1})
        return httpx.Response(
            401, json={"code": "FLOW-API-UNAUTHENTICATED"}, headers={"www-authenticate": "Bearer"}
        )


async def _call(method: str, path: str, **kwargs: Any) -> tuple[httpx.Response, Upstream]:
    upstream = Upstream()
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream.handle)) as inner:
        relay = ModuleRelay(UPSTREAM, inner)
        transport = httpx.ASGITransport(app=relay.app())
        async with httpx.AsyncClient(transport=transport, base_url="http://relay") as client:
            answer = await client.request(method, path, **kwargs)
    return answer, upstream


@_sync
async def test_a_start_reaches_flow_api_with_the_token_and_only_the_needed_headers() -> None:
    body = {"workflow": "leave-request", "input": {"days": 3}}
    answer, upstream = await _call(
        "POST",
        "/api/v1/runs",
        content=json.dumps(body),
        headers={
            **bearer(),
            "Content-Type": "application/json",
            "X-Request-Id": "req-1",
            "X-Forwarded-User": "someone",
            "Cookie": "a=b",
        },
    )
    assert answer.status_code == 201  # noqa: PLR2004
    assert answer.json() == {"run_id": 7, "state": "running"}
    assert "x-internal" not in answer.headers
    (sent,) = upstream.seen
    assert str(sent.url) == UPSTREAM + "/api/v1/runs"
    assert json.loads(sent.content) == body
    assert sent.headers["authorization"] == bearer()["Authorization"]
    assert sent.headers["x-request-id"] == "req-1"
    assert "x-forwarded-user" not in sent.headers
    assert "cookie" not in sent.headers


@_sync
async def test_a_signal_reaches_the_workflow_of_the_path() -> None:
    body = {"signal": "leave-approved", "correlation": "req-7", "payload": {}}
    answer, upstream = await _call(
        "POST", "/api/v1/workflows/leave-request/signals", json=body, headers=bearer()
    )
    assert answer.json()["woken"] == 1
    assert upstream.seen[0].url.path == "/api/v1/workflows/leave-request/signals"


@_sync
async def test_flow_apis_refusal_passes_unchanged() -> None:
    answer, _ = await _call("GET", "/api/v1/runs/12", headers=bearer())
    assert answer.status_code == 401  # noqa: PLR2004
    assert answer.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/metrics"),
        ("GET", "/readyz"),
        ("POST", "/healthz"),
        ("GET", "/healthz/x"),
        ("POST", "/mcp/build"),
        ("POST", "/mcp/me"),
        ("POST", "/mcp/use/x"),
        ("POST", "/mcp/use?x=1"),
        ("POST", "/api/v1/mcp/use"),
        ("PUT", "/api/v1/runs"),
        ("GET", "/api/v1/runs"),
        ("DELETE", "/api/v1/runs/12"),
        ("POST", "/api/v1/runs/12/cancel"),
        ("POST", "/api/v1/workflows"),
        ("POST", "/api/v1/access/delegations"),
        ("GET", "/api/v1/me/settings"),
        ("POST", "/internal/commands"),
        ("GET", "/api/v1/runs/12%2F..%2Fadmin"),
        ("POST", "/api/v1/workflows/a%2Fb/signals"),
        ("GET", "/api/v1/tasks/x1"),
        ("POST", "/api/v1/tasks/12/cancel"),
        ("GET", "/api/v1/approvals/12"),
        ("GET", "/api/v1/workflows?startable=true&channel=mail"),
        ("GET", "/api/v1/me/tasks?all=true"),
        ("GET", "/api/v1/me/notifications"),
    ],
)
@_sync
async def test_nothing_else_is_forwarded(method: str, path: str) -> None:
    answer, upstream = await _call(method, path, headers=bearer())
    assert answer.status_code == 404  # noqa: PLR2004
    assert answer.json()["code"] == "FLOW-RELAY-NOT-FORWARDED"
    assert upstream.seen == []


@_sync
async def test_a_body_beyond_the_limit_is_refused() -> None:
    answer, upstream = await _call(
        "POST", "/api/v1/runs", content=b"x" * (MAX_BODY + 1), headers=bearer()
    )
    assert answer.status_code == 413  # noqa: PLR2004
    assert upstream.seen == []


async def _start_through(inner: httpx.AsyncClient, upstream: str = UPSTREAM) -> httpx.Response:
    transport = httpx.ASGITransport(app=ModuleRelay(upstream, inner).app())
    async with httpx.AsyncClient(transport=transport, base_url="http://relay") as client:
        return await client.post("/api/v1/runs", json={"workflow": "x"}, headers=bearer())


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (httpx.ConnectError, "FLOW-RELAY-NOT-SENT"),
        (httpx.ConnectTimeout, "FLOW-RELAY-NOT-SENT"),
        # From here on flow-api may have received the call and acted on it.
        (httpx.ReadTimeout, "FLOW-RELAY-UNAVAILABLE"),
        (httpx.WriteTimeout, "FLOW-RELAY-UNAVAILABLE"),
        (httpx.ReadError, "FLOW-RELAY-UNAVAILABLE"),
        (httpx.WriteError, "FLOW-RELAY-UNAVAILABLE"),
        (httpx.RemoteProtocolError, "FLOW-RELAY-UNAVAILABLE"),
        (httpx.PoolTimeout, "FLOW-RELAY-UNAVAILABLE"),
    ],
)
@_sync
async def test_the_relay_tells_a_call_it_never_sent_from_one_that_broke_off(
    error: type[httpx.TransportError], code: str
) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error("down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as inner:
        answer = await _start_through(inner)
    assert (answer.status_code, answer.json()["code"]) == (503, code)


@_sync
async def test_only_a_refused_connection_counts_as_not_sent() -> None:
    """On real sockets: nobody listens, then somebody who reads the call and hangs up."""
    received: list[bytes] = []

    async def reads_and_leaves(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.read(16))
        writer.close()

    server = await asyncio.start_server(reads_and_leaves, "127.0.0.1", 0)
    address = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    async with httpx.AsyncClient(trust_env=False) as inner:
        broken = await _start_through(inner, address)
    server.close()
    await server.wait_closed()
    async with httpx.AsyncClient(trust_env=False) as inner:
        refused = await _start_through(inner, address)
    assert broken.json()["code"] == "FLOW-RELAY-UNAVAILABLE"
    assert received and received[0].startswith(b"POST")
    assert refused.json()["code"] == "FLOW-RELAY-NOT-SENT"


@_sync
async def test_healthz_is_answered_by_the_relay_in_the_kit_form() -> None:
    # The core's doctor asks /healthz at the catalog address of flow.runs
    # (ADR 0203): healthz.v1, no token needed, nothing forwarded.
    answer, upstream = await _call("GET", "/healthz")
    assert answer.status_code == 200  # noqa: PLR2004
    assert answer.json() == {"status": "ok"}
    assert answer.headers["cache-control"] == "no-store"
    assert upstream.seen == []


TLS_PAIR = {"FLOW_RELAY_CERT": "/tls/tls.crt", "FLOW_RELAY_KEY": "/tls/tls.key"}


@pytest.mark.parametrize("profile", ["", "standard"])
def test_standard_serves_plain_http_even_with_the_suite_pki(profile: str) -> None:
    # The catalog names flow.runs with http in standard; the core hands the
    # suite PKI over in every profile (ADR 0203).
    assert listener_tls({"FLOW_SECURITY_PROFILE": profile, **TLS_PAIR}) == (None, None)
    assert listener_tls({"FLOW_SECURITY_PROFILE": profile}) == (None, None)


def test_kritis_serves_the_certificate_of_the_suite_pki() -> None:
    env = {"FLOW_SECURITY_PROFILE": "kritis", **TLS_PAIR}
    assert listener_tls(env) == ("/tls/tls.crt", "/tls/tls.key")


@pytest.mark.parametrize(
    "env",
    [
        {"FLOW_RELAY_CERT": "/tls/tls.crt"},
        {"FLOW_RELAY_KEY": "/tls/tls.key"},
        {"FLOW_SECURITY_PROFILE": "lax", **TLS_PAIR},
    ],
)
def test_a_wrong_listener_setting_stops_the_start(env: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="FLOW_RELAY_CERT|FLOW_SECURITY_PROFILE"):
        listener_tls(env)


def test_kritis_refuses_a_relay_without_tls() -> None:
    env = {
        "FLOW_SECURITY_PROFILE": "kritis",
        "FLOW_RELAY_UPSTREAM": UPSTREAM,
        "FLOW_RELAY_UPSTREAM_CA": "/run/flow/api-ca.pem",
    }
    with pytest.raises(security_profile.ProfileError, match="FLOW_RELAY_CERT"):
        security_profile.enforce(env)
    security_profile.enforce({**env, "FLOW_RELAY_CERT": "/c.pem", "FLOW_RELAY_KEY": "/k.pem"})
    with pytest.raises(security_profile.ProfileError, match="FLOW_RELAY_UPSTREAM"):
        security_profile.enforce(
            {
                **env,
                "FLOW_RELAY_UPSTREAM": "http://flow-api:8444",
                "FLOW_RELAY_CERT": "/c",
                "FLOW_RELAY_KEY": "/k",
            }  # fmt: skip
        )


# -- the published list of routes and who may call them (FL-22, FLO-36-A3) -----------


def _contract() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((ROOT / "contract/relay-routes.yaml").read_text())
    return loaded


def test_the_contract_lists_exactly_the_routes_of_the_relay() -> None:
    contract = _contract()
    assert contract["format"] == "papaia.flow.relay-routes/1"
    assert contract["identity"] == "person"
    published = {
        (
            r["method"],
            r["path"],
            tuple(sorted((r.get("query") or {}).items())),
            r.get("audience", ""),
            *sorted(r.get("callers") or ()),
        )
        for r in contract["routes"]
    }
    # A route with more than one query string is one line per query.
    relayed = {
        (r.method, r.full_path, query, r.audience, *sorted(r.callers))
        for r in relay_routes.ROUTES
        for query in (r.queries or ((),))
    }
    assert published == relayed
    # A route names its callers or an audience, never both and never neither.
    assert all(bool(r.callers) != bool(r.audience) for r in relay_routes.ROUTES)
    assert [r for r in relay_routes.ROUTES if r.audience] == [relay_routes.MCP_USE]


def test_the_allowlist_names_every_caller_of_the_contract_and_no_other() -> None:
    allow = json.loads((ROOT / "security/azp-allowlist.json").read_text())
    assert allow["format"] == "papaia.flow.azp-allowlist/1"
    assert set(allow["relay"]) == relay_routes.clients() == {STUDIO, ASSISTANT, ME, MESSENGER}
    named = {c for r in _contract()["routes"] for c in r.get("callers") or ()}
    assert named == set(allow["relay"])


def test_the_messenger_is_named_for_starts_and_signals_only() -> None:
    """ADR 0232 and its addendum."""
    named = {(r.method, r.path) for r in relay_routes.ROUTES if MESSENGER in r.callers}
    assert named == {("POST", "/runs"), ("POST", "/workflows/{name}/signals")}


def test_the_contract_states_what_a_client_may_send_as_a_signal() -> None:
    """ADR 0238: the published limits are those flow-api applies, for callers
    of the route only, and no other route has limits."""
    limited = [r for r in _contract()["routes"] if "limits" in r]
    (route,) = limited
    assert route["path"] == "/api/v1/workflows/{name}/signals"
    assert set(route["limits"]) <= set(route["callers"])
    assert {
        client: {
            "signals": sorted(rule.names or ()),
            "run_id": "required" if rule.run_id_required else "optional",
            "payload": "any" if rule.payload else "none",
        }
        for client, rule in relay_routes.SIGNAL_RULES.items()
    } == route["limits"]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/workflows?channel=conversation&startable=true"),
        ("GET", "/api/v1/workflows?channel=studio&startable=true"),
        ("GET", "/api/v1/workflows/leave/input-schema"),
        ("GET", "/api/v1/runs/7"),
        ("GET", "/api/v1/me/tasks"),
        ("GET", "/api/v1/me/tasks/summary"),
        ("GET", "/api/v1/tasks/12"),
        ("POST", "/api/v1/tasks/12/decision"),
        ("POST", "/api/v1/tasks/12/form"),
        ("GET", "/api/v1/studio-apps/purchase-app/workflows"),
        ("GET", "/api/v1/catalog-operations/studio.api/assign_entry/workflows"),
        ("GET", "/api/v1/me/workflow-requests"),
        ("GET", "/api/v1/workflow-requests/3"),
    ],
)
@_sync
async def test_the_messenger_is_refused_on_every_other_route(method: str, path: str) -> None:
    """ADR 0232: written out, so that a route added to its callers shows here.
    The same client reaches flow-api with the start of a run."""
    headers = bearer(MESSENGER)
    answer, upstream = await _call(method, path, headers=headers)
    assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-RELAY-CLIENT-REFUSED")
    assert upstream.seen == []
    started, upstream = await _call("POST", "/api/v1/runs", json={}, headers=headers)
    assert (started.status_code, len(upstream.seen)) == (201, 1)


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
@_sync
async def test_the_signals_route_has_one_method(method: str) -> None:
    path = "/api/v1/workflows/leave/signals"
    answer, upstream = await _call(method, path, headers=bearer(MESSENGER))
    assert (answer.status_code, answer.json()["code"]) == (404, "FLOW-RELAY-NOT-FORWARDED")
    assert upstream.seen == []


def _example(path: str) -> str:
    return (
        path.replace("{task}", "12")
        .replace("{run_id}", "7")
        .replace("{name}", "leave")
        .replace("{app}", "purchase-app")
        .replace("{entry}", "studio.api")
        .replace("{operation}", "assign_entry")
        .replace("{request}", "3")
    )


ROUTE_CASES = [
    (r, pairs, caller)
    for r in relay_routes.ROUTES
    if r.callers
    for pairs in (r.queries or ((),))
    for caller in sorted(relay_routes.clients())
]


@pytest.mark.parametrize(
    ("route", "pairs", "caller"),
    ROUTE_CASES,
    ids=[f"{r.method} {r.path} {dict(q)} {c}" for r, q, c in ROUTE_CASES],
)
@_sync
async def test_every_listed_route_behaves_as_published(
    route: relay_routes.RelayRoute, pairs: tuple[tuple[str, str], ...], caller: str
) -> None:
    """A listed caller reaches flow-api on the same path; any other module
    client gets 403 and nothing reaches flow-api."""
    query = "&".join(f"{k}={v}" for k, v in pairs)
    path = _example(route.full_path) + (f"?{query}" if query else "")
    kwargs: dict[str, Any] = {"headers": bearer(caller)}
    if route.method == "POST":
        kwargs["json"] = {}
    answer, upstream = await _call(route.method, path, **kwargs)
    if caller in route.callers:
        (sent,) = upstream.seen
        assert sent.method == route.method
        assert sent.url.raw_path.decode() == path
    else:
        assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-RELAY-CLIENT-REFUSED")
        assert upstream.seen == []


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Basic YTpi"},
        {"Authorization": "Bearer "},
        {"Authorization": "Bearer not-a-token"},
        {"Authorization": "Bearer a.%%%.c"},
        {"Authorization": f"Bearer {_part({'alg': 'none'})}.{_part(['x'])}.c2ln"},
    ],
)
@_sync
async def test_a_call_without_a_person_token_is_unauthenticated(headers: dict[str, str]) -> None:
    answer, upstream = await _call("GET", "/api/v1/me/tasks", headers=headers)
    assert answer.status_code == 401  # noqa: PLR2004
    assert answer.headers["www-authenticate"] == "Bearer"
    assert answer.json()["code"] == "FLOW-RELAY-UNAUTHENTICATED"
    assert upstream.seen == []


@pytest.mark.parametrize(
    "token",
    [
        bearer("papaia-data-ui"),  # a module client not in the list
        bearer("flow-console"),  # Flow's own console never comes this way
        bearer(None),  # no authorised party
        bearer("svc-flow-demo", sid=None, client_id="svc-flow-demo"),  # a service account
        bearer(STUDIO, sid=None),  # a person client without a session
    ],
)
@_sync
async def test_a_client_not_listed_or_a_service_account_is_refused(token: dict[str, str]) -> None:
    answer, upstream = await _call("GET", "/api/v1/me/tasks", headers=token)
    assert answer.status_code == 403  # noqa: PLR2004
    assert answer.json()["code"] in {"FLOW-RELAY-CLIENT-REFUSED", "FLOW-RELAY-PERSON-ONLY"}
    assert upstream.seen == []


@pytest.mark.parametrize(
    "claims", [{"sid": None}, {"sid": ""}, {"sid": None, "client_id": MESSENGER}]
)
@_sync
async def test_the_messenger_starts_only_with_the_session_of_a_person(
    claims: dict[str, Any],
) -> None:
    """ADR 0232: a token exchanged from an offline session names it."""
    path = "/api/v1/runs"
    answer, upstream = await _call("POST", path, json={}, headers=bearer(MESSENGER, **claims))
    assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-RELAY-PERSON-ONLY")
    assert upstream.seen == []


@_sync
async def test_every_starter_starts_a_run_by_the_same_rule() -> None:
    """FLO-36-A6: no module-specific path in Flow; every start is
    forwarded exactly like Studio's."""
    body = {"workflow": "leave-request", "input": {"days": 2}}
    for caller in (STUDIO, ASSISTANT, MESSENGER):
        answer, upstream = await _call("POST", "/api/v1/runs", json=body, headers=bearer(caller))
        assert answer.status_code == 201  # noqa: PLR2004
        assert upstream.seen[0].url.path == "/api/v1/runs"


@_sync
async def test_the_origin_label_passes_as_one_plain_line_only() -> None:
    label = {"X-Papaia-Origin-Label": "Studio / Urlaubsantrag"}
    _, upstream = await _call("POST", "/api/v1/runs", json={}, headers=bearer() | label)
    assert upstream.seen[0].headers["x-papaia-origin-label"] == "Studio / Urlaubsantrag"
    bad = {"X-Papaia-Origin-Label": "x" * 200}
    answer, upstream = await _call("POST", "/api/v1/runs", json={}, headers=bearer() | bad)
    assert (answer.status_code, answer.json()["code"]) == (400, "FLOW-RELAY-INVALID-ORIGIN")
    assert upstream.seen == []


def test_the_origin_label_rule() -> None:
    assert relay_routes.origin_label(None) is None
    assert relay_routes.origin_label(" Studio / App ") == "Studio / App"
    assert relay_routes.origin_label("a\nb") is None
    assert relay_routes.origin_label("") is None
    assert relay_routes.callers_of("POST", "/tasks/{task}/decision") == {STUDIO}
    assert relay_routes.callers_of("DELETE", "/runs/{run_id}") == frozenset()


@_sync
async def test_studio_lists_the_workflows_it_may_start_by_the_same_rule() -> None:
    """``channel=studio`` (FL-22): the listing of startable workflows passes
    for Studio and the assistant like the conversation listing; another
    channel or an extra parameter is not forwarded."""
    path = "/api/v1/workflows?channel=studio&startable=true"
    for caller in (STUDIO, ASSISTANT):
        answer, upstream = await _call("GET", path, headers=bearer(caller))
        (sent,) = upstream.seen
        assert sent.url.raw_path.decode() == "/api/v1/workflows?channel=studio&startable=true"
    refused, upstream = await _call("GET", path, headers=bearer(ME))
    assert (refused.status_code, upstream.seen) == (403, [])
    for other in (
        "/api/v1/workflows?channel=mail&startable=true",
        "/api/v1/workflows?channel=studio",
        "/api/v1/workflows?channel=studio&startable=true&limit=5",
    ):
        answer, upstream = await _call("GET", other, headers=bearer(STUDIO))
        assert (answer.status_code, upstream.seen) == (404, []), other


# -- the tools of the catalog entry flow.use (ADR 0221) ------------------------------

RPC = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.mark.parametrize("azp", [ASSISTANT, ME, "papaia-work", "librechat", "paired-later", None])
@pytest.mark.parametrize("aud", [names.USE, ["account", names.USE]])
@_sync
async def test_the_tools_pass_for_every_client_with_the_audience(
    azp: str | None, aud: str | list[str]
) -> None:
    headers = bearer(azp, aud=aud) | {
        "Accept": "application/json, text/event-stream",
        "Idempotency-Key": "k-1",
        "X-Papaia-Origin-Label": "Studio / App",
        "Cookie": "a=b",
    }
    _, upstream = await _call("POST", "/mcp/use", json=RPC, headers=headers)
    (sent,) = upstream.seen
    assert (sent.method, str(sent.url)) == ("POST", f"{UPSTREAM}/mcp/use")
    assert json.loads(sent.content) == RPC
    assert sent.headers["authorization"] == headers["Authorization"]
    assert sent.headers["accept"] == "application/json, text/event-stream"
    assert sent.headers["idempotency-key"] == "k-1"
    # flow-api trusts the label only from the clients of the REST routes.
    assert "x-papaia-origin-label" not in sent.headers
    assert "cookie" not in sent.headers


@pytest.mark.parametrize("aud", [None, names.API, names.ME, [names.API, "account"], 7])
@_sync
async def test_the_tools_need_the_audience_of_the_entry_and_the_refusal_says_so(aud: Any) -> None:
    answer, upstream = await _call("POST", "/mcp/use", json=RPC, headers=bearer(ASSISTANT, aud=aud))
    body = answer.json()
    assert (answer.status_code, body["code"]) == (403, "FLOW-RELAY-AUDIENCE")
    assert names.USE in body["detail"]
    assert "pairing" in body["detail"]
    assert upstream.seen == []


@pytest.mark.parametrize("claims", [{"sid": None}, {"client_id": "svc"}])
@_sync
async def test_the_tools_are_for_persons_only(claims: dict[str, Any]) -> None:
    headers = bearer(ASSISTANT, aud=names.USE, **claims)
    answer, upstream = await _call("POST", "/mcp/use", json=RPC, headers=headers)
    assert (answer.status_code, answer.json()["code"]) == (403, "FLOW-RELAY-PERSON-ONLY")
    assert upstream.seen == []


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
@_sync
async def test_another_method_of_the_tools_is_405_and_not_forwarded(method: str) -> None:
    """A client of the Streamable HTTP transport opens a stream with GET and
    reads 405 as "none here", but 404 as a fault."""
    answer, upstream = await _call(method, "/mcp/use", headers=bearer(ASSISTANT, aud=names.USE))
    assert (answer.status_code, answer.headers["allow"]) == (405, "POST")
    assert upstream.seen == []


@_sync
async def test_the_tools_take_the_body_the_surface_takes() -> None:
    assert mcp.BODY_MAX_BYTES == MCP_MAX_BODY
    headers = bearer(ASSISTANT, aud=names.USE)
    _, upstream = await _call("POST", "/mcp/use", content=b"x" * MCP_MAX_BODY, headers=headers)
    assert len(upstream.seen) == 1
    answer, upstream = await _call(
        "POST", "/mcp/use", content=b"x" * (MCP_MAX_BODY + 1), headers=headers
    )
    assert answer.status_code == 413  # noqa: PLR2004
    assert upstream.seen == []
