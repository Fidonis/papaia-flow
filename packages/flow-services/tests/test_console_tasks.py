"""'Meine Aufgaben' of the console: one list and one count from Flow, Data and
Studio through ``pk_tasks.collect()`` in flow-api (FL-23, PLT-81, RE-71).

The console's session token is exchanged by the client ``flow-console`` for
``papaia-data`` and ``papaia-studio`` only; Flow's own tasks are read in
process. The issuer is the test issuer of the console tests; Data and Studio
are stand-ins behind a recording transport. The token endpoint is reached at
its internal address and, like Keycloak with a fixed public host name, takes a
client assertion only for the issuer or its public token endpoint.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from console_issuer import ISSUER, ConsoleIssuer
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from papaia_kit.catalog import Catalog, Entry, State, default_lifetime
from papaia_kit.exchange import ExchangeClient, PrivateKeyJwt
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_console import IDP, KEY, KID, URL, console_jwks, write_console

from papaia_flow_services import console_tasks
from papaia_flow_services.console import Console, ConsoleConfig
from papaia_flow_services.oidc import Jwks, OidcVerifier, TokenError

DATA = "https://data.internal.test"
STUDIO = "https://studio.internal.test"
# What Keycloak with a fixed public host name takes as the audience of a client
# assertion: the issuer and its public token endpoint.
ASSERTION_AUDIENCES = (ISSUER, ISSUER + "/protocol/openid-connect/token")


def _item(source: str, n: int, due: str | None, href: str) -> dict[str, Any]:
    return {
        "format": "papaia.task-item/1",
        "id": f"{source}:item:{n}",
        "source": source,
        "kind": "run_approval" if source == "flow" else "review",
        "title": {"de": f"Aufgabe {source} {n}", "en": f"Task {source} {n}"},
        "href": href,
        "due_at": due,
        "created_at": "2026-11-20T08:00:00+00:00",
    }


FLOW_TASKS = {
    "u-anna": [_item("flow", 1, "2026-12-02T09:00:00+00:00", "/tasks/approvals/1")],
}
REMOTE_TASKS = {
    DATA: [_item("data", 2, "2026-12-01T09:00:00+00:00", "/kpis/7/review")],
    STUDIO: [_item("studio", 3, None, "/apps/4/check")],
}


def _list(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"format": "papaia.task-item/1", "tasks": tasks}


def _summary(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"open": len(tasks), "overdue": 0, "revision": f"r{len(tasks)}"}


def stand_in_api(jwks: Jwks) -> Starlette:
    """flow-api's two task routes, answering for the person of the token."""
    verifier = OidcVerifier(ISSUER, "flow", jwks)

    async def answer(request: Request, body: Callable[[list[dict[str, Any]]], Any]) -> Response:
        try:
            principal = await verifier.verify(request.headers["authorization"][7:])
        except (KeyError, TokenError):
            return JSONResponse({"code": "FLOW-API-UNAUTHENTICATED"}, status_code=401)
        return JSONResponse(body(FLOW_TASKS.get(principal.subject, [])))

    async def tasks(request: Request) -> Response:
        return await answer(request, _list)

    async def summary(request: Request) -> Response:
        return await answer(request, _summary)

    return Starlette(
        routes=[
            Route("/api/v1/me/tasks", tasks, methods=["GET"]),
            Route("/api/v1/me/tasks/summary", summary, methods=["GET"]),
        ]
    )


def _claims(token: str) -> dict[str, Any]:
    body = token.split(".")[1]
    data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return data


def _unsigned(claims: Mapping[str, Any]) -> str:
    def part(value: Mapping[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'RS256', 'typ': 'JWT'})}.{part(claims)}.c2ln"


@dataclass
class TokenEndpoint:
    """The issuer's exchange: one audience, the client ``flow-console``.

    A client assertion for any other address than the issuer or its public
    token endpoint is refused with ``invalid_client``, as Keycloak with a fixed
    public host name refuses one for the internal address it is reached at.
    """

    forms: list[dict[str, str]] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    def post_form(
        self, url: str, form: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes]:
        self.forms.append(dict(form))
        self.urls.append(url)
        if _claims(form["client_assertion"])["aud"] not in ASSERTION_AUDIENCES:
            return 400, json.dumps({"error": "invalid_client"}).encode()
        subject = _claims(form["subject_token"])
        token = _unsigned(
            {
                "sub": subject["sub"],
                "sid": subject.get("sid"),
                "aud": form["audience"],
                "azp": form["client_id"],
                "exp": int(time.time()) + 300,
            }
        )
        body = {"access_token": token, "token_type": "Bearer", "expires_in": 300}
        return 200, json.dumps(body).encode()


@dataclass
class Sources:
    """Data and Studio: their two task routes; ``down`` answers nothing."""

    down: set[str] = field(default_factory=set)
    calls: list[tuple[str, str]] = field(default_factory=list)

    def get(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        base, _, path = url.partition("/api/v1")
        aud = _claims(headers["Authorization"][7:])["aud"]
        self.calls.append((url, aud))
        if base in self.down:
            raise OSError("connection refused")
        tasks = REMOTE_TASKS[base]
        body = _summary(tasks) if path.endswith("/summary") else _list(tasks)
        return 200, json.dumps(body).encode()


def _catalog(*, studio_state: State | None = None) -> Catalog:
    def entry(entry_id: str, audience: str, address: str, state: State | None) -> Entry:
        data = {
            "audience": audience,
            "address": address,
            "ui": [{"id": entry_id, "public_url": address.replace("internal", "public")}],
        }
        # The provider is the module that owns the audience, as in the platform's
        # catalog: kit 0.4 gives a person's token to no other entry of it.
        provider = "papaia-" + entry_id
        return Entry(entry_id, "rest", provider, "1.0.0", state, "sha256:" + "0" * 64, data)

    entries = {
        "data": entry("data", "papaia-data", DATA, State.RUNNING),
        "studio": entry("studio", "papaia-studio", STUDIO, studio_state),
    }
    return Catalog(
        "sha256:" + "1" * 64, "2026-11-22T00:00:00Z", entries, (), {}, default_lifetime(None)
    )


@dataclass
class Rig:
    issuer: ConsoleIssuer
    browser: httpx.AsyncClient
    idp: httpx.AsyncClient
    endpoint: TokenEndpoint
    sources: Sources

    async def sign_in(self, person: str = "anna") -> None:
        start = await self.browser.get("/auth/login", params={"return_to": "/tasks"})
        params = dict(httpx.URL(start.headers["location"]).params)
        form = await self.idp.post("/authorize", data=params | {"person": person})
        done = await self.browser.get(form.headers["location"])
        assert done.status_code == 303  # noqa: PLR2004


class Signer:
    alg = "ES256"
    kid = KID

    def sign(self, signing_input: bytes) -> bytes:
        return console_tasks.raw_es256(KEY.sign(signing_input, ec.ECDSA(hashes.SHA256())))


@asynccontextmanager
async def rig(tmp_path: Path, catalog: Catalog | None) -> AsyncIterator[Rig]:
    issuer = ConsoleIssuer(console_jwks(), URL + "/auth/callback", base_url=IDP)
    transport = httpx.ASGITransport(app=issuer.app())
    write_console(tmp_path)
    config = ConsoleConfig(
        url=URL,
        issuer=ISSUER,
        authorize_url=IDP + "/authorize",
        token_url=IDP + "/token",
        jwks_url=IDP + "/jwks",
        key=KEY,
        kid=KID,
        static_dir=tmp_path,
    )
    endpoint, sources = TokenEndpoint(), Sources()
    exchange = console_tasks.exchange_client(config, transport=endpoint)
    tasks = console_tasks.ConsoleTasks(catalog=lambda: catalog, exchange=exchange, http=sources)
    async with (
        httpx.AsyncClient(transport=transport) as server_http,
        httpx.AsyncClient(transport=transport, base_url=IDP) as idp,
    ):
        bff = Console(config, server_http, tasks=tasks)
        app = bff.gateway(stand_in_api(Jwks(IDP + "/jwks", server_http)))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=URL, follow_redirects=False
        ) as browser:
            yield Rig(issuer, browser, idp, endpoint, sources)


def run(
    tmp_path: Path, scenario: Callable[[Rig], Awaitable[None]], catalog: Catalog | None = None
) -> None:
    async def main() -> None:
        async with rig(tmp_path, catalog if catalog is not None else _catalog()) as r:
            await scenario(r)

    asyncio.run(main())


# -- one list, one count ------------------------------------------------------------


def test_one_list_from_flow_data_and_studio_with_one_count(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        answer = await r.browser.get("/auth/tasks", headers={"accept-language": "de"})
        assert answer.status_code == 200, answer.text  # noqa: PLR2004
        assert answer.headers["cache-control"] == "no-store"
        body = answer.json()
        assert body["count"] == 3  # noqa: PLR2004
        assert body["hints"] == []
        # Sorted by due date, the one without last; the source is named.
        assert [(t["id"], t["source_label"]) for t in body["tasks"]] == [
            ("data:item:2", "Data"),
            ("flow:item:1", "Flow"),
            ("studio:item:3", "Studio"),
        ]
        flow, data, studio = (body["tasks"][i] for i in (1, 0, 2))
        assert flow["title"] == "Aufgabe flow 1"
        # Flow's own items open in the console, the others in their module.
        assert flow["link"] == "/tasks/approvals/1"
        assert data["link"] == "https://data.public.test/kpis/7/review"
        assert studio["link"] == "https://studio.public.test/apps/4/check"
        # No token reaches the browser.
        assert "eyJ" not in answer.text

    run(tmp_path, scenario)


def test_the_console_exchanges_its_own_token_for_data_and_studio_only(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        assert (await r.browser.get("/auth/tasks")).status_code == 200  # noqa: PLR2004
        audiences = sorted(f["audience"] for f in r.endpoint.forms)
        assert audiences == ["papaia-data", "papaia-studio"]
        for form in r.endpoint.forms:
            assert form["client_id"] == "flow-console"
            assert form["scope"] == "aud-" + form["audience"]
            assert form["client_assertion_type"].endswith("jwt-bearer")
            assert "client_secret" not in form
            assert _claims(form["subject_token"])["azp"] == "flow-console"
            assert _claims(form["client_assertion"])["aud"] == ISSUER
        # The assertions name the issuer; the requests go to the internal address.
        assert r.endpoint.urls == [IDP + "/token"] * 2
        # Only the two task routes, each with the token of its own audience.
        assert sorted(r.sources.calls) == [
            (DATA + "/api/v1/me/tasks", "papaia-data"),
            (DATA + "/api/v1/me/tasks/summary", "papaia-data"),
            (STUDIO + "/api/v1/me/tasks", "papaia-studio"),
            (STUDIO + "/api/v1/me/tasks/summary", "papaia-studio"),
        ]

    run(tmp_path, scenario)


def test_a_source_that_is_down_gives_a_hint_and_the_count_of_the_others(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        r.sources.down.add(STUDIO)
        body = (await r.browser.get("/auth/tasks", headers={"accept-language": "en"})).json()
        assert body["count"] == 2  # noqa: PLR2004
        assert [t["source"] for t in body["tasks"]] == ["data", "flow"]
        assert body["hints"] == [
            "Studio is not reachable right now. Tasks from Studio cannot be retrieved right now."
        ]

    run(tmp_path, scenario)


def test_a_stopped_source_is_not_called(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        body = (await r.browser.get("/auth/tasks")).json()
        assert body["count"] == 2  # noqa: PLR2004
        assert all(aud != "papaia-studio" for _, aud in r.sources.calls)
        assert len(body["hints"]) == 1

    run(tmp_path, scenario, _catalog(studio_state=State.STOPPED))


def test_without_a_platform_catalog_the_list_is_flows_own(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        body = (await r.browser.get("/auth/tasks")).json()
        assert (body["count"], [t["id"] for t in body["tasks"]], body["hints"]) == (
            1,
            ["flow:item:1"],
            [],
        )
        assert r.endpoint.forms == [] and r.sources.calls == []

    async def main() -> None:
        async with rig(tmp_path, None) as r:
            await scenario(r)

    asyncio.run(main())


def test_tasks_need_a_session_and_a_flow_role(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        assert (await r.browser.get("/auth/tasks")).status_code == 401  # noqa: PLR2004
        await r.sign_in("carla")  # no flow role
        assert (await r.browser.get("/auth/tasks")).status_code == 403  # noqa: PLR2004
        assert r.endpoint.forms == []

    run(tmp_path, scenario)


def test_the_guard_refuses_any_other_audience() -> None:
    calls: list[str] = []

    class Inner:
        def exchange(
            self, subject_token: str, audience: str, *, correlation_id: str | None = None
        ) -> Any:
            calls.append(audience)
            return audience

    guarded = console_tasks.TaskAudiences(Inner())
    guarded.exchange("t", "papaia-data")
    for audience in ("flow", "mcp-files", "papaia-manager"):
        try:
            guarded.exchange("t", audience)
        except console_tasks.ExchangeError as refused:
            assert refused.reason == "audience_not_a_task_source"
        else:
            raise AssertionError(audience)
    assert calls == ["papaia-data"]


def test_raw_es256_signature_has_64_bytes() -> None:
    der = encode_dss_signature(1, 2)
    raw = console_tasks.raw_es256(der)
    assert len(raw) == 64 and raw[31] == 1 and raw[63] == 2  # noqa: PLR2004


def _config() -> ConsoleConfig:
    return ConsoleConfig(
        url=URL, issuer=ISSUER, authorize_url=IDP + "/authorize", token_url=IDP + "/token",
        jwks_url=IDP + "/jwks", key=KEY, kid=KID,
    )  # fmt: skip


def _subject() -> str:
    """A console session token of Anna, as the exchange receives it."""
    return _unsigned({"sub": "u-anna", "azp": "flow-console", "exp": int(time.time()) + 300})


def test_exchange_client_of_the_console_uses_private_key_jwt() -> None:
    client = console_tasks.exchange_client(_config())
    assert (client.client_id, client.auth_method) == ("flow-console", "private_key_jwt")


def test_the_assertion_names_the_issuer_and_goes_to_the_internal_token_endpoint() -> None:
    endpoint = TokenEndpoint()
    token = console_tasks.exchange_client(_config(), transport=endpoint).exchange(
        _subject(), "papaia-data"
    )
    assert (token.audience, token.sub) == ("papaia-data", "u-anna")
    assert endpoint.urls == [IDP + "/token"]
    (form,) = endpoint.forms
    assertion = _claims(form["client_assertion"])
    assert (assertion["aud"], assertion["iss"], assertion["sub"]) == (
        ISSUER,
        "flow-console",
        "flow-console",
    )


def test_an_assertion_for_the_internal_token_endpoint_is_refused() -> None:
    # The audience the console named before: the address it posts to.
    endpoint = TokenEndpoint()
    client = ExchangeClient(
        token_endpoint=IDP + "/token",
        client_id="flow-console",
        auth=PrivateKeyJwt(Signer()),
        transport=endpoint,
    )
    with pytest.raises(console_tasks.ExchangeError) as refused:
        client.exchange(_subject(), "papaia-data")
    assert refused.value.reason == "client_authentication_failed"
    assert endpoint.urls == [IDP + "/token"]


def test_the_route_carries_the_issuer_only() -> None:
    endpoint = TokenEndpoint()
    route = console_tasks._IssuerRoute(ISSUER, IDP + "/token", endpoint)
    for address in (IDP + "/token", ISSUER + "/protocol/openid-connect/token", URL):
        with pytest.raises(OSError, match="no route"):
            route.post_form(address, {}, {}, 5.0)
    assert endpoint.urls == []
