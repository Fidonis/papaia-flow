"""The block 'Studio-App' offers only apps the person may use (FL-24, FLO-37-A6).

The editor asks the console for the apps (``GET /auth/studio-apps``). The
client ``flow-console`` exchanges the session token of the person for the
audience ``papaia-studio`` and reads Studio's catalog answer with it, never
with a service account: Studio answers only with the apps the person may
open. Without the platform (standalone) or without Studio in the catalog
the block is locked with its reason (``FLOW-STUDIO-APP-LOCKED``).

The issuer is the test issuer of the console tests; Studio is a stand-in
behind a recording transport.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from console_issuer import ISSUER, ConsoleIssuer
from papaia_kit.catalog import Catalog, State
from test_console import IDP, KEY, KID, URL, console_jwks, write_console
from test_console_tasks import STUDIO, TokenEndpoint, _catalog, _claims, stand_in_api

from papaia_flow_services import console_studio_apps, console_tasks
from papaia_flow_services.console import Console, ConsoleConfig
from papaia_flow_services.oidc import Jwks

CATALOG_URL = STUDIO + "/api/v1/apps/catalog?limit=200"

APPS = [
    {
        "id": "0b5c3d4e-0000-4000-8000-000000000001",
        "slug": "einkauf",
        "name": "Einkauf",
        "description": "Bestellungen freigeben",
        "team": "Einkauf",
        "status": "reviewed",
    },
    {
        "id": "0b5c3d4e-0000-4000-8000-000000000002",
        "slug": "urlaub",
        "name": "Urlaubsantrag",
        "description": "",
        "team": "Personal",
        "status": "reviewed",
    },
]


@dataclass
class StudioStandIn:
    """Studio's catalog route: the apps of the person of the token."""

    answer: Callable[[str], tuple[int, bytes]] | None = None
    down: bool = False
    calls: list[tuple[str, str, str]] = field(default_factory=list)

    def get(self, url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
        claims = _claims(headers["Authorization"][7:])
        self.calls.append((url, claims["aud"], claims["sub"]))
        if self.down:
            raise OSError("connection refused")
        if self.answer is not None:
            return self.answer(claims["sub"])
        # Studio decides: Anna may open both apps, everybody else only the first.
        items = APPS if claims["sub"] == "u-anna" else APPS[:1]
        return 200, json.dumps({"items": items, "next_page_token": None}).encode()


@dataclass
class Rig:
    issuer: ConsoleIssuer
    browser: httpx.AsyncClient
    idp: httpx.AsyncClient
    endpoint: TokenEndpoint
    studio: StudioStandIn

    async def sign_in(self, person: str = "anna") -> None:
        start = await self.browser.get("/auth/login", params={"return_to": "/workflows"})
        params = dict(httpx.URL(start.headers["location"]).params)
        form = await self.idp.post("/authorize", data=params | {"person": person})
        done = await self.browser.get(form.headers["location"])
        assert done.status_code == 303  # noqa: PLR2004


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
    endpoint, studio = TokenEndpoint(), StudioStandIn()
    exchange = console_tasks.exchange_client(config, transport=endpoint)
    apps = console_studio_apps.StudioApps(catalog=lambda: catalog, exchange=exchange, http=studio)
    async with (
        httpx.AsyncClient(transport=transport) as server_http,
        httpx.AsyncClient(transport=transport, base_url=IDP) as idp,
    ):
        bff = Console(config, server_http, studio_apps=apps)
        app = bff.gateway(stand_in_api(Jwks(IDP + "/jwks", server_http)))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=URL, follow_redirects=False
        ) as browser:
            yield Rig(issuer, browser, idp, endpoint, studio)


def run(
    tmp_path: Path, scenario: Callable[[Rig], Awaitable[None]], catalog: Catalog | None
) -> None:
    async def main() -> None:
        async with rig(tmp_path, catalog) as r:
            await scenario(r)

    asyncio.run(main())


# -- the apps the person may use ----------------------------------------------------


def test_the_block_offers_only_the_apps_studio_answers_for_the_person(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        answer = await r.browser.get("/auth/studio-apps", headers={"accept-language": "de"})
        assert answer.status_code == 200, answer.text  # noqa: PLR2004
        assert answer.headers["cache-control"] == "no-store"
        assert answer.json() == {
            "state": "ready",
            "apps": [
                {
                    "app_ref": "0b5c3d4e-0000-4000-8000-000000000001",
                    "name": "Einkauf",
                    "description": "Bestellungen freigeben",
                },
                {
                    "app_ref": "0b5c3d4e-0000-4000-8000-000000000002",
                    "name": "Urlaubsantrag",
                    "description": "",
                },
            ],
        }
        # No token and nothing else of Studio's answer reaches the browser.
        assert "eyJ" not in answer.text and "reviewed" not in answer.text

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


def test_the_list_is_read_with_the_persons_exchanged_token_only(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        assert (await r.browser.get("/auth/studio-apps")).status_code == 200  # noqa: PLR2004
        (form,) = r.endpoint.forms
        assert (form["client_id"], form["audience"]) == ("flow-console", "papaia-studio")
        assert "client_secret" not in form
        # The assertion names the issuer; the request goes to the internal address.
        assert _claims(form["client_assertion"])["aud"] == ISSUER
        assert r.endpoint.urls == [IDP + "/token"]
        # The subject is the person of the session; Studio sees her, not a service.
        assert _claims(form["subject_token"])["sub"] == "u-anna"
        assert r.studio.calls == [(CATALOG_URL, "papaia-studio", "u-anna")]

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


def test_another_person_gets_the_apps_studio_allows_her(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("ben")
        body = (await r.browser.get("/auth/studio-apps")).json()
        assert [a["name"] for a in body["apps"]] == ["Einkauf"]

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


# -- standalone and Studio missing: locked with the reason ---------------------------


def test_standalone_the_block_is_locked_with_its_reason(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        for lang, reason in (
            ("de", "Studio ist in dieser Installation nicht eingerichtet."),
            ("en", "Studio is not set up in this installation."),
        ):
            answer = await r.browser.get("/auth/studio-apps", headers={"accept-language": lang})
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert answer.json() == {
                "state": "locked",
                "code": "FLOW-STUDIO-APP-LOCKED",
                "reason": reason,
                "apps": [],
            }
        # Nothing is exchanged and nobody is asked.
        assert r.endpoint.forms == [] and r.studio.calls == []

    run(tmp_path, scenario, None)


def test_a_stack_without_studio_locks_the_block_as_well(tmp_path: Path) -> None:
    catalog = _catalog(studio_state=State.RUNNING)
    without = dataclasses.replace(
        catalog, entries={k: v for k, v in catalog.entries.items() if k != "studio"}
    )

    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        body = (await r.browser.get("/auth/studio-apps")).json()
        assert (body["state"], body["code"]) == ("locked", "FLOW-STUDIO-APP-LOCKED")
        assert r.endpoint.forms == []

    run(tmp_path, scenario, without)


# -- Studio stopped, down or outside the contract -------------------------------------


def test_a_stopped_studio_is_not_asked(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        answer = await r.browser.get("/auth/studio-apps", headers={"accept-language": "en"})
        assert answer.json() == {
            "state": "unavailable",
            "code": "FLOW-STUDIO-APPS-UNAVAILABLE",
            "reason": "Studio is not reachable right now.",
            "apps": [],
        }
        assert r.studio.calls == []

    run(tmp_path, scenario, _catalog(studio_state=State.STOPPED))


BAD_ANSWERS = [
    (500, b'{"items": []}'),
    (200, b"not json"),
    (200, b'{"items": {}}'),
    (200, json.dumps({"items": [{"id": "bad ref with spaces", "name": "x"}]}).encode()),
    (200, json.dumps({"items": [{"id": "a1", "name": ""}]}).encode()),
    (200, json.dumps({"items": [{"id": "a1", "name": "x\u0000y"}]}).encode()),
    (200, json.dumps({"items": [{"id": "a1", "name": "x", "description": 3}]}).encode()),
    (200, json.dumps({"items": [{"id": "a1", "name": "x"}] * 201}).encode()),
    # Studio's bound of a description is 2000 characters (AppCreate.description).
    (200, json.dumps({"items": [{"id": "a1", "name": "x", "description": "d" * 2001}]}).encode()),
    (200, json.dumps({"items": [{"id": "a1", "name": "x", "description": "a\u0000b"}]}).encode()),
    (200, json.dumps({"items": [{"id": "a1", "name": "x", "description": "a\u001bb"}]}).encode()),
]


@pytest.mark.parametrize("bad", BAD_ANSWERS, ids=[str(i) for i in range(len(BAD_ANSWERS))])
def test_an_answer_outside_the_contract_offers_nothing(
    tmp_path: Path, bad: tuple[int, bytes]
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        r.studio.answer = lambda _sub: bad
        body = (await r.browser.get("/auth/studio-apps")).json()
        assert (body["state"], body["apps"]) == ("unavailable", [])

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


GOOD_DESCRIPTIONS = [
    # Studio keeps a description as free text: line breaks and tabs are allowed
    # there and become single spaces here; 2000 characters is Studio's bound.
    ("Zeile 1\nZeile 2", "Zeile 1 Zeile 2"),
    ("Spalte\tA\r\nZeile  B ", "Spalte A Zeile B"),
    ("d" * 2000, "d" * 2000),
]


@pytest.mark.parametrize("given,shown", GOOD_DESCRIPTIONS, ids=["lines", "tabs", "2000"])
def test_a_description_within_studios_contract_is_offered(
    tmp_path: Path, given: str, shown: str
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        item = {"id": "a1", "name": "Einkauf", "description": given}
        r.studio.answer = lambda _sub: (200, json.dumps({"items": [item]}).encode())
        body = (await r.browser.get("/auth/studio-apps")).json()
        assert body == {
            "state": "ready",
            "apps": [{"app_ref": "a1", "name": "Einkauf", "description": shown}],
        }

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


def test_studio_down_offers_nothing(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        r.studio.down = True
        body = (await r.browser.get("/auth/studio-apps")).json()
        assert (body["state"], body["code"]) == ("unavailable", "FLOW-STUDIO-APPS-UNAVAILABLE")

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


# -- the boundary of the console ----------------------------------------------------


def test_the_list_needs_a_session_and_a_flow_role_and_takes_no_parameter(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        assert (await r.browser.get("/auth/studio-apps")).status_code == 401  # noqa: PLR2004
        await r.sign_in("carla")  # no flow role
        assert (await r.browser.get("/auth/studio-apps")).status_code == 403  # noqa: PLR2004
        await r.sign_in("anna")
        extra = await r.browser.get("/auth/studio-apps", params={"limit": "5"})
        assert extra.status_code == 400  # noqa: PLR2004
        assert extra.json()["code"] == "FLOW-API-INVALID-REQUEST"
        posted = await r.browser.post("/auth/studio-apps")
        assert posted.status_code in (404, 405)
        assert r.endpoint.forms == [] and r.studio.calls == []

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


def test_the_exchange_asks_for_no_audience_but_studio() -> None:
    calls: list[str] = []

    class Inner:
        def exchange(
            self, subject_token: str, audience: str, *, correlation_id: str | None = None
        ) -> Any:
            calls.append(audience)
            return audience

    guarded = console_studio_apps.StudioAudience(Inner())
    guarded.exchange("t", "papaia-studio")
    for audience in ("papaia-data", "flow", "papaia-manager"):
        with pytest.raises(console_tasks.ExchangeError):
            guarded.exchange("t", audience)
    assert calls == ["papaia-studio"]


# -- Studio's origin for the approval page (Studio ADR-0104) --------------------------


def test_the_approval_page_learns_studios_public_origin_from_the_catalog(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        assert (await r.browser.get("/auth/studio-origin")).status_code == 401  # noqa: PLR2004
        await r.sign_in("anna")
        answer = await r.browser.get("/auth/studio-origin")
        assert answer.status_code == 200, answer.text  # noqa: PLR2004
        assert answer.headers["cache-control"] == "no-store"
        # The public address of Studio's user interface, never its internal one.
        assert answer.json()["origin"] == "https://studio.public.test"
        # Every user interface of the installation, as an https origin.
        assert "https://studio.public.test" in answer.json()["own"]
        assert all(o.startswith("https://") and o.count("/") == 2 for o in answer.json()["own"])
        # Nothing is asked of Studio or of the token endpoint for it.
        assert r.studio.calls == [] and r.endpoint.forms == []

    run(tmp_path, scenario, _catalog(studio_state=State.RUNNING))


def test_without_studio_there_is_no_origin(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("anna")
        assert (await r.browser.get("/auth/studio-origin")).json() == {"origin": None, "own": []}

    run(tmp_path, scenario, None)


def test_only_an_https_origin_without_credentials_is_named() -> None:
    def origin(url: str) -> str | None:
        catalog = _catalog(studio_state=State.RUNNING)
        studio = catalog.entries["studio"]
        data = {**studio.data, "ui": [{"id": "studio", "public_url": url}]}
        entries = {**catalog.entries, "studio": dataclasses.replace(studio, data=data)}
        changed = dataclasses.replace(catalog, entries=entries)
        exchange = console_tasks.exchange_client(_config_for_origin(), transport=TokenEndpoint())
        return console_studio_apps.StudioApps(catalog=lambda: changed, exchange=exchange).origin()

    assert origin("https://studio.firma.example/start") == "https://studio.firma.example"
    assert origin("https://studio.firma.example:8443") == "https://studio.firma.example:8443"
    assert origin("http://studio.firma.example") is None
    assert origin("https://user:pw@studio.firma.example") is None


def test_the_installations_own_origins_are_those_of_every_user_interface() -> None:
    catalog = _catalog(studio_state=State.RUNNING)
    studio = catalog.entries["studio"]
    cloud = dataclasses.replace(
        studio,
        data={
            "ui": [
                {"id": "files", "public_url": "https://cloud.firma.example/apps/files"},
                {"id": "plain", "public_url": "http://cloud.firma.example"},
                {"id": "secret", "public_url": "https://u:p@geheim.firma.example"},
                {"id": "broken", "public_url": "https://[kaputt"},
                "no mapping",
            ]
        },
    )
    changed = dataclasses.replace(catalog, entries={**catalog.entries, "cloud": cloud})
    exchange = console_tasks.exchange_client(_config_for_origin(), transport=TokenEndpoint())
    apps = console_studio_apps.StudioApps(catalog=lambda: changed, exchange=exchange)
    own = apps.own_origins()
    assert own == sorted(own)
    assert {"https://cloud.firma.example", "https://studio.public.test"} <= set(own)
    assert not any("geheim" in o or "kaputt" in o or o.startswith("http://") for o in own)
    assert (
        console_studio_apps.StudioApps(catalog=lambda: None, exchange=exchange).own_origins() == []
    )


def _config_for_origin() -> ConsoleConfig:
    return ConsoleConfig(
        url=URL,
        issuer=ISSUER,
        authorize_url=IDP + "/authorize",
        token_url=IDP + "/token",
        jwks_url=IDP + "/jwks",
        key=KEY,
        kid=KID,
        static_dir=Path("."),
    )
