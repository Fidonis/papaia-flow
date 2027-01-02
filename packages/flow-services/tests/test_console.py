"""Sign-in of persons to the console through flow-api as BFF (FL-01, FL-12, ADR 0147).

The test issuer (``console_issuer``) plays the identity provider: code flow
with PKCE, refresh, RP-initiated logout and back-channel logout. The API
behind the gateway is a stand-in that checks the bearer token like flow-api
(audience ``flow``, a ``flow-*`` role), so the tests see what reaches the API.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from console_issuer import ISSUER, PERSONS, ConsoleIssuer, Grant
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from papaia_flow_access.model import CHECK_ROLES
from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_services import api_service, console
from papaia_flow_services.console import (
    CSRF_HEADER,
    SESSION_COOKIE,
    Console,
    ConsoleConfig,
    ConsoleConfigError,
)
from papaia_flow_services.console_state import ConsoleState
from papaia_flow_services.oidc import Jwks, OidcVerifier, Principal, TokenError

URL = "https://flow.example.test"
IDP = "https://issuer.console.test"
CONTACT = "IT-Service, Telefon 100"
KEY = ec.generate_private_key(ec.SECP256R1())
KID = "flow-console-1"
INDEX = '<!doctype html><html lang="de"><div id="flow-console"></div></html>'
# The entry of the built console as Vite names it in its manifest (ADR 0148).
MANIFEST = {"index.html": {"file": "assets/index-abc123.js", "isEntry": True, "src": "index.html"}}
BUNDLE = '<script type="module" src="/assets/index-abc123.js"></script>'


def write_console(folder: Path) -> None:
    """A built console: the Vite manifest, its entry and the dev page."""
    (folder / "assets").mkdir(exist_ok=True)
    (folder / ".vite").mkdir(exist_ok=True)
    (folder / "index.html").write_text(INDEX, "utf-8")
    (folder / ".vite" / "manifest.json").write_text(json.dumps(MANIFEST), "utf-8")
    (folder / "assets" / "index-abc123.js").write_text("console.log(1)", "utf-8")


def console_jwks() -> dict[str, Any]:
    return ContextAssertions(KEY, KID, "", "").jwks()


def stand_in_api(jwks: Jwks, clock: Callable[[], float] = time.time) -> Starlette:
    """The API as flow-api checks it: audience ``flow``, a ``flow-*`` role."""
    verifier = OidcVerifier(ISSUER, "flow", jwks, clock)

    async def me(request: Request) -> Response:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return JSONResponse({"code": "FLOW-API-UNAUTHENTICATED"}, status_code=401)
        try:
            principal = await verifier.verify(auth[7:])
        except TokenError:
            return JSONResponse({"code": "FLOW-API-UNAUTHENTICATED"}, status_code=401)
        if not principal.roles:
            return JSONResponse({"code": "FLOW-API-FORBIDDEN"}, status_code=403)
        return JSONResponse({"sub": principal.subject, "cookie": request.headers.get("cookie", "")})

    async def scope(request: Request) -> Response:
        principal = await verifier.verify(request.headers["authorization"][7:])
        return JSONResponse({"scope": sorted(principal.scopes)})

    async def decide(request: Request) -> Response:
        """The decision route as flow-api checks it: the person's token with the
        decision scope (SE-48 b); every call is kept for the test."""
        auth = request.headers.get("authorization", "")
        try:
            principal = await verifier.verify(auth.removeprefix("Bearer "))
        except TokenError:
            return JSONResponse({"code": "FLOW-API-UNAUTHENTICATED"}, status_code=401)
        app.state.decisions.append(
            {
                "task": request.path_params["task"],
                "sub": principal.subject,
                "scope": sorted(principal.scopes),
                "key": request.headers.get("idempotency-key"),
                "cid": request.headers.get("x-papaia-correlation-id"),
                "lang": request.headers.get("accept-language"),
                "cookie": request.headers.get("cookie"),
                "body": json.loads(await request.body()),
            }
        )
        if "flow:approval.decide" not in principal.scopes:
            return JSONResponse({"code": "FLOW-APPROVAL-SCOPE-REQUIRED"}, status_code=403)
        return JSONResponse({"decided": True})

    app = Starlette(
        routes=[
            Route("/api/v1/me", me, methods=["GET", "POST"]),
            Route("/api/v1/me/scope", scope),
            Route("/api/v1/approvals/{task}/decision", decide, methods=["POST"]),
        ]
    )
    app.state.decisions = []
    return app


@dataclass
class Rig:
    issuer: ConsoleIssuer
    browser: httpx.AsyncClient
    idp: httpx.AsyncClient
    console: Console
    app: Any
    api: Starlette
    # Every replica of flow-api behind the browser; the first is ``console``.
    replicas: tuple[Console, ...] = ()

    async def sign_in(self, person: str = "anna", return_to: str = "/workflows") -> httpx.Response:
        start = await self.browser.get("/auth/login", params={"return_to": return_to})
        assert start.status_code == 302  # noqa: PLR2004
        form = await self.idp.get(start.headers["location"])
        if form.status_code == 200:  # noqa: PLR2004 - the sign-in form; else single sign-on
            params = dict(httpx.URL(start.headers["location"]).params)
            form = await self.idp.post("/authorize", data=params | {"person": person})
        assert form.status_code == 302  # noqa: PLR2004
        return await self.browser.get(form.headers["location"])

    async def csrf(self) -> str:
        return str((await self.browser.get("/auth/session")).json()["csrf"])


class RoundRobin:
    """A load balancer without stickiness: each request goes to the next replica."""

    def __init__(self, apps: list[Any]) -> None:
        self.apps = apps
        self.served: list[int] = []

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        index = len(self.served) % len(self.apps)
        self.served.append(index)
        await self.apps[index](scope, receive, send)


@asynccontextmanager
async def rig(  # noqa: PLR0913 - the parts of the test installation
    tmp_path: Path,
    clock: Callable[[], float] = time.time,
    *,
    replicas: int = 1,
    state: ConsoleState | None = None,
    prefs: Any = None,
    checks: Any = None,
    accounts: Any = None,
    **issuer_args: Any,
) -> AsyncIterator[Rig]:
    issuer = ConsoleIssuer(
        console_jwks(),
        URL + "/auth/callback",
        backchannel_uri=URL + "/auth/backchannel-logout",
        base_url=IDP,
        clock=clock,
        **issuer_args,
    )
    idp_transport = httpx.ASGITransport(app=issuer.app())
    write_console(tmp_path)
    config = ConsoleConfig(
        url=URL,
        issuer=ISSUER,
        authorize_url=IDP + "/authorize",
        token_url=IDP + "/token",
        logout_url=IDP + "/logout",
        jwks_url=IDP + "/jwks",
        key=KEY,
        kid=KID,
        static_dir=tmp_path,
        contact=CONTACT,
    )
    async with (
        httpx.AsyncClient(transport=idp_transport) as server_http,
        httpx.AsyncClient(transport=idp_transport, base_url=IDP) as idp,
    ):
        shared = state if state is not None else ConsoleState(clock=clock)
        consoles = tuple(
            Console(
                config,
                server_http,
                clock=clock,
                state=shared,
                prefs=prefs,
                checks=checks,
                accounts=accounts,
            )
            for _ in range(replicas)
        )
        bff = consoles[0]
        api = stand_in_api(Jwks(IDP + "/jwks", server_http), clock)
        gateways = [c.gateway(api) for c in consoles]
        app = gateways[0] if replicas == 1 else RoundRobin(gateways)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=URL, follow_redirects=False
        ) as browser:

            async def deliver(uri: str, token: str) -> None:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url=URL
                ) as channel:
                    answer = await channel.post(uri, data={"logout_token": token})
                    assert answer.status_code == 200  # noqa: PLR2004

            issuer.deliver = deliver
            yield Rig(issuer, browser, idp, bff, app, api, consoles)


def run(tmp_path: Path, scenario: Callable[[Rig], Awaitable[None]], **rig_args: Any) -> None:
    async def main() -> None:
        async with rig(tmp_path, **rig_args) as r:
            await scenario(r)

    asyncio.run(main())


# -- sign-in -----------------------------------------------------------------------


def test_sign_in_asks_for_the_code_with_s256_and_the_flow_scope(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        start = await r.browser.get("/auth/login", params={"return_to": "/workflows"})
        target = urlsplit(start.headers["location"])
        assert f"{target.scheme}://{target.netloc}{target.path}" == IDP + "/authorize"
        params = {k: v[0] for k, v in parse_qs(target.query).items()}
        assert params["response_type"] == "code"
        assert params["client_id"] == "flow-console"
        assert params["redirect_uri"] == URL + "/auth/callback"
        assert params["code_challenge_method"] == "S256"
        assert len(params["code_challenge"]) == 43  # noqa: PLR2004 - SHA-256, base64url
        # Default scopes come from the realm; aud-flow is asked for (RE-97).
        assert set(params["scope"].split()) == {"openid", "aud-flow"}
        assert params["state"] and params["nonce"]
        login_cookie = start.headers["set-cookie"]
        assert login_cookie.startswith("__Host-flow_login=")
        assert "HttpOnly" in login_cookie and "Secure" in login_cookie

    run(tmp_path, scenario)


def test_sign_in_sets_only_the_host_session_cookie_and_returns(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        done = await r.sign_in()
        assert done.status_code == 303  # noqa: PLR2004
        assert done.headers["location"] == "/workflows"
        cookies = done.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith(SESSION_COOKIE + "="))
        for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
            assert part in session
        assert "Domain" not in session
        # The code was redeemed with the verifier and private_key_jwt.
        (redeem,) = [t for t in r.issuer.token_requests if t["grant_type"] == "authorization_code"]
        assert redeem["code_verifier"]
        assert redeem["client_assertion_type"].endswith("jwt-bearer")
        assert "client_secret" not in redeem

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    ("in_token", "known", "shown"),
    [(False, "u-anna", "u-anna"), (False, "", ""), (True, "someone-else", "u-anna")],
)
def test_session_takes_the_account_name_flow_knows_where_the_tokens_carry_none(
    tmp_path: Path, in_token: bool, known: str, shown: str
) -> None:
    """The person claims of the platform carry no user name."""
    asked: list[str] = []

    async def accounts(principal: Any) -> str:
        asked.append(principal.subject)
        return known

    async def scenario(r: Rig) -> None:
        signed = r.issuer.sign

        def sign(claims: dict[str, Any], typ: str = "JWT") -> str:
            return signed({k: v for k, v in claims.items() if k != "preferred_username"}, typ)

        if not in_token:
            r.issuer.sign = sign  # type: ignore[method-assign]
        await r.sign_in()
        assert (await r.browser.get("/auth/session")).json()["user"] == shown
        assert len(asked) == (0 if in_token else 1)

    run(tmp_path, scenario, accounts=accounts)


def test_session_names_the_person_and_holds_no_token(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        answer = await r.browser.get("/auth/session")
        assert answer.status_code == 200  # noqa: PLR2004
        body = answer.json()
        assert body["name"] == "Anna Albrecht"
        # The account name beside the display name: the smoke test of the
        # stack tells its check accounts by it, whatever their names are.
        assert body["user"] == "u-anna"
        assert set(body) == {"name", "user", "roles", "csrf", "contact"}
        assert body["roles"] == ["flow-author", "flow-member"]
        assert answer.headers["cache-control"] == "no-store"
        # No token reaches the browser: no value has the form of a JWT.
        assert all(str(v).count(".") != 2 for v in body.values())

    run(tmp_path, scenario)


def test_api_call_with_the_session_reaches_the_api_as_the_person(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        answer = await r.browser.get("/api/v1/me")
        assert answer.status_code == 200  # noqa: PLR2004
        assert answer.json() == {"sub": "u-anna", "cookie": ""}  # the cookie stays at the BFF

    run(tmp_path, scenario)


def test_page_after_sign_in_is_the_console_with_its_content_policy(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        page = await r.browser.get("/workflows")
        assert page.status_code == 200  # noqa: PLR2004
        # The kit frame rendered by flow-api, with the console's bundle in main.
        assert page.text.startswith("<!doctype html>")
        assert BUNDLE in page.text
        assert page.headers["content-security-policy"] == console.content_policy(r.console.config)
        assert page.headers["cache-control"] == "no-store"
        asset = await r.browser.get("/assets/index-abc123.js")
        assert asset.status_code == 200  # noqa: PLR2004
        assert asset.headers["content-type"].startswith("text/javascript")
        assert asset.headers["x-content-type-options"] == "nosniff"
        for bad in ("/assets/a%2F..%2Findex.html", "/assets/.hidden.js", "/assets/missing.js"):
            assert (await r.browser.get(bad)).status_code == 404  # noqa: PLR2004

    run(tmp_path, scenario)


def test_second_sign_in_uses_the_issuer_session_without_the_form(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        r.browser.cookies.clear()
        start = await r.browser.get("/auth/login")
        again = await r.idp.get(start.headers["location"])
        assert again.status_code == 302  # noqa: PLR2004 - no form: single sign-on
        done = await r.browser.get(again.headers["location"])
        assert done.status_code == 303  # noqa: PLR2004
        assert (await r.browser.get("/auth/session")).json()["name"] == "Anna Albrecht"

    run(tmp_path, scenario)


def test_person_without_a_flow_role_gets_no_access(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("carla", return_to="/")
        session = await r.browser.get("/auth/session")
        assert session.status_code == 403  # noqa: PLR2004
        body = session.json()
        assert body["code"] == "FLOW-API-FORBIDDEN"
        assert body["name"] == "Carla Conrad"
        assert body["contact"] == CONTACT
        assert body["correlation_id"]
        assert body["csrf"]  # the person can still sign out
        page = await r.browser.get("/")
        assert page.status_code == 403  # noqa: PLR2004
        assert "<h1>Kein Zugang</h1>" in page.text  # the frame names the state
        assert BUNDLE in page.text  # the console renders the contact and sign-out
        assert (await r.browser.get("/api/v1/me")).status_code == 403  # noqa: PLR2004

    run(tmp_path, scenario)


async def _carla_and_dana_are_check_persons(principal: Principal) -> bool:
    """What flow-api's access store answers: Carla is a bundled check person
    (no flow-* role), Dana a check account with flow-admin at the issuer."""
    return principal.subject in {"u-carla", "u-dana"}


def test_a_check_person_without_a_flow_role_gets_the_check_roles(tmp_path: Path) -> None:
    """FLO-20-A1: the check persons of the smoke carry no flow-* role; the
    console lets them in with the check roles, nothing else (BE-33)."""

    async def scenario(r: Rig) -> None:
        await r.sign_in("carla", return_to="/")
        session = await r.browser.get("/auth/session")
        assert session.status_code == 200, session.text  # noqa: PLR2004
        assert session.json()["roles"] == sorted(CHECK_ROLES)
        assert (await r.browser.get("/")).status_code == 200  # noqa: PLR2004

    run(tmp_path, scenario, checks=_carla_and_dana_are_check_persons)


def test_a_check_account_with_admin_at_the_issuer_gets_the_check_roles_only(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("dana", return_to="/")
        session = await r.browser.get("/auth/session")
        assert session.json()["roles"] == sorted(CHECK_ROLES)
        # Every other person keeps the roles of the token.
        r.browser.cookies.clear()
        r.idp.cookies.clear()
        await r.sign_in("ben", return_to="/")
        assert (await r.browser.get("/auth/session")).json()["roles"] == ["flow-member"]

    run(tmp_path, scenario, checks=_carla_and_dana_are_check_persons)


def test_the_session_names_whom_to_ask_also_with_a_role(tmp_path: Path) -> None:
    """#66 study: a locked template says whom to ask to unlock it."""

    async def scenario(r: Rig) -> None:
        await r.sign_in("ben", return_to="/")
        assert (await r.browser.get("/auth/session")).json()["contact"] == CONTACT

    run(tmp_path, scenario)


def test_page_without_a_session_leads_to_the_sign_in(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        page = await r.browser.get("/workflows?folder=a")
        assert page.status_code == 302  # noqa: PLR2004
        assert page.headers["location"] == "/auth/login?return_to=%2Fworkflows%3Ffolder%3Da"
        assert (await r.browser.get("/auth/session")).status_code == 401  # noqa: PLR2004
        api = await r.browser.get("/api/v1/me", headers={"cookie": SESSION_COOKIE + "=made-up"})
        assert api.status_code == 401  # noqa: PLR2004
        assert api.json()["code"] == "FLOW-API-UNAUTHENTICATED"

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    "return_to",
    ["//evil.test/x", "https://evil.test/", "/\\evil.test", "workflows", "/a\nb", "/" + "a" * 600],
)
def test_return_address_is_only_a_local_path(tmp_path: Path, return_to: str) -> None:
    async def scenario(r: Rig) -> None:
        done = await r.sign_in(return_to=return_to)
        assert done.headers["location"] == "/"

    run(tmp_path, scenario)


def test_callback_refuses_a_wrong_state_a_missing_binding_and_a_reused_code(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        start = await r.browser.get("/auth/login")
        params = dict(httpx.URL(start.headers["location"]).params)
        back = await r.idp.post("/authorize", data=params | {"person": "anna"})
        callback = httpx.URL(back.headers["location"])
        wrong = callback.copy_set_param("state", "x" * 43)
        assert (await r.browser.get(str(wrong))).status_code == 400  # noqa: PLR2004
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=r.app), base_url=URL
        ) as other:
            # Another browser without the binding cookie of this sign-in.
            assert (await other.get(str(callback))).status_code == 400  # noqa: PLR2004
        assert (await r.browser.get(str(callback))).status_code == 303  # noqa: PLR2004
        # The state is used up with the first callback.
        assert (await r.browser.get(str(callback))).status_code == 400  # noqa: PLR2004
        refused = await r.browser.get("/auth/callback", params={"error": "access_denied"})
        assert refused.status_code == 400  # noqa: PLR2004
        assert refused.headers["content-security-policy"] == console.content_policy(
            r.console.config
        )

    run(tmp_path, scenario)


def test_id_token_with_another_nonce_or_audience_is_refused(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        grant = Grant(PERSONS["anna"], "", "", "n-1", "s-1")
        ok = await r.console.id_claims(r.issuer.id_token(grant), "n-1")
        assert ok["name"] == "Anna Albrecht"
        for token in (
            r.issuer.id_token(grant, nonce="n-2"),
            r.issuer.id_token(grant, aud="flow"),
            r.issuer.id_token(grant, iss="https://other.test"),
            r.issuer.id_token(grant, exp=int(time.time()) - 600),
            r.issuer.id_token(grant, azp="flow-engine"),
        ):
            with pytest.raises(TokenError):
                await r.console.id_claims(token, "n-1")

    run(tmp_path, scenario)


# -- requests with the session -------------------------------------------------------


def test_writing_call_needs_the_csrf_token_and_the_same_origin(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        csrf = await r.csrf()
        assert (await r.browser.post("/api/v1/me")).status_code == 403  # noqa: PLR2004
        wrong = await r.browser.post("/api/v1/me", headers={CSRF_HEADER: "x" * 43})
        assert wrong.status_code == 403  # noqa: PLR2004
        foreign = await r.browser.post(
            "/api/v1/me", headers={CSRF_HEADER: csrf, "origin": "https://evil.test"}
        )
        assert foreign.status_code == 403  # noqa: PLR2004
        assert foreign.json()["code"] == "FLOW-API-FORBIDDEN"
        cross = await r.browser.post(
            "/api/v1/me", headers={CSRF_HEADER: csrf, "sec-fetch-site": "cross-site"}
        )
        assert cross.status_code == 403  # noqa: PLR2004
        ok = await r.browser.post("/api/v1/me", headers={CSRF_HEADER: csrf, "origin": URL})
        assert ok.status_code == 200  # noqa: PLR2004

    run(tmp_path, scenario)


def test_a_bearer_request_of_another_client_passes_unchanged(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        grant = Grant(PERSONS["anna"], "", "", "", "s-9")
        token = r.issuer.access_token(grant)
        answer = await r.browser.get("/api/v1/me", headers={"authorization": "Bearer " + token})
        assert answer.status_code == 200  # noqa: PLR2004
        assert (await r.browser.get("/healthz")).status_code == 404  # noqa: PLR2004 - the API's

    run(tmp_path, scenario)


def test_short_access_token_is_renewed_and_ends_with_the_issuer_session(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004
        renewals = [t for t in r.issuer.token_requests if t["grant_type"] == "refresh_token"]
        assert renewals and renewals[0]["client_assertion"]
        # The issuer session ends without a back-channel message: the next
        # renewal fails and the console session is gone.
        r.issuer.deliver = None
        await r.issuer.end_session(r.issuer.session_of("anna"), "u-anna")
        assert (await r.browser.get("/api/v1/me")).status_code == 401  # noqa: PLR2004
        assert (await r.browser.get("/auth/session")).status_code == 401  # noqa: PLR2004

    run(tmp_path, scenario, lifetime=10)


def test_active_session_outlives_the_idle_time_and_ends_at_the_maximum(tmp_path: Path) -> None:
    now = [time.time()]
    started = now[0]

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        # Each call after the access token ran out renews it; the session
        # end moves with every renewal, past the first idle time of 1800 s.
        for _ in range(3):
            now[0] += 1000
            assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004
        assert now[0] > started + 1800  # noqa: PLR2004
        # Never past the maximum age of a session, however active.
        while now[0] < started + console.SESSION_MAX_S - 1000:
            now[0] += 1000
            assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004
        now[0] = started + console.SESSION_MAX_S + 1
        assert (await r.browser.get("/api/v1/me")).status_code == 401  # noqa: PLR2004

    run(tmp_path, scenario, clock=lambda: now[0])


def test_idle_session_ends_with_the_idle_time(tmp_path: Path) -> None:
    now = [time.time()]

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        now[0] += 1801
        assert (await r.browser.get("/api/v1/me")).status_code == 401  # noqa: PLR2004

    run(tmp_path, scenario, clock=lambda: now[0])


# -- sign-out ------------------------------------------------------------------------


JWT = re.compile(r"eyJ[A-Za-z0-9_-]*\.[A-Za-z0-9_-]*\.")


def test_sign_out_ends_the_session_and_the_issuer_session_from_the_server(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        old = {"cookie": f"{SESSION_COOKIE}={r.browser.cookies[SESSION_COOKIE]}"}
        csrf = await r.csrf()
        assert (await r.browser.post("/auth/logout")).status_code == 403  # noqa: PLR2004
        foreign = await r.browser.post(
            "/auth/logout", headers={CSRF_HEADER: csrf, "origin": "https://evil.test"}
        )
        assert foreign.status_code == 403  # noqa: PLR2004
        out = await r.browser.post("/auth/logout", headers={CSRF_HEADER: csrf, "origin": URL})
        assert out.status_code == 200  # noqa: PLR2004
        # No token reaches the browser, neither in the body nor in an address.
        assert out.json() == {"redirect": "/"}
        assert not JWT.search(out.text)
        assert not any(JWT.search(v) for _, v in out.headers.items())
        # The server ended the issuer session with the refresh token and its
        # client authentication; the next sign-in asks for the form again.
        [ended] = r.issuer.server_logouts
        assert ended["client_id"] == "flow-console" and ended["client_assertion"]
        assert ended["refresh_token"] and "id_token_hint" not in ended
        assert not r.issuer.logouts
        start = await r.browser.get("/auth/login")
        assert (await r.idp.get(start.headers["location"])).status_code == 200  # noqa: PLR2004
        assert any(
            c.startswith(SESSION_COOKIE + '=""') or "Max-Age=0" in c
            for c in out.headers.get_list("set-cookie")
        )
        # The old session, replayed: sign-in page and 401.
        r.browser.cookies.clear()
        page = await r.browser.get("/workflows", headers=old)
        assert page.status_code == 302  # noqa: PLR2004
        assert page.headers["location"].startswith("/auth/login")
        assert (await r.browser.get("/api/v1/me", headers=old)).status_code == 401  # noqa: PLR2004

    run(tmp_path, scenario)


def test_sign_out_refused_at_the_server_leads_to_the_logout_address_without_a_token(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        csrf = await r.csrf()
        out = await r.browser.post("/auth/logout", headers={CSRF_HEADER: csrf, "origin": URL})
        assert out.status_code == 200  # noqa: PLR2004
        assert len(r.issuer.server_logouts) == 1
        target = httpx.URL(out.json()["redirect"])
        assert str(target.copy_with(query=None)) == IDP + "/logout"
        assert dict(target.params) == {
            "client_id": "flow-console",
            "post_logout_redirect_uri": URL + "/",
        }
        assert not JWT.search(out.text)
        # The browser follows the address: the issuer session ends, and the
        # address it comes back to holds no token either.
        back = await r.idp.get(str(target))
        assert back.status_code == 302  # noqa: PLR2004
        assert back.headers["location"] == URL + "/"
        assert r.issuer.logouts and not JWT.search(str(r.issuer.logouts))

    run(tmp_path, scenario, server_logout=False)


def test_back_channel_logout_ends_the_console_session(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004
        # Signed out in another module: the issuer ends its session and
        # tells the console over the back channel.
        await r.issuer.end_session(r.issuer.session_of("anna"), "u-anna")
        assert (await r.browser.get("/api/v1/me")).status_code == 401  # noqa: PLR2004
        page = await r.browser.get("/workflows")
        assert page.headers["location"].startswith("/auth/login")

    run(tmp_path, scenario)


def test_back_channel_logout_refuses_tokens_that_do_not_fit(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        sid = r.issuer.session_of("anna")
        other = ConsoleIssuer(console_jwks(), "", kid=r.issuer.kid)
        replay = r.issuer.logout_token(sid="other-session")
        bad = [
            r.issuer.logout_token(sid=sid, aud="flow"),
            r.issuer.logout_token(sid=sid, events={}),
            r.issuer.logout_token(sid=sid, nonce="n"),
            r.issuer.logout_token(),
            r.issuer.logout_token(sid=sid, iat=int(time.time()) + 3600),
            other.logout_token(sid=sid),
            "not-a-token",
        ]
        first = await r.browser.post("/auth/backchannel-logout", data={"logout_token": replay})
        assert first.status_code == 200  # noqa: PLR2004
        bad.append(replay)
        for token in bad:
            answer = await r.browser.post("/auth/backchannel-logout", data={"logout_token": token})
            assert answer.status_code == 400, token  # noqa: PLR2004
            assert answer.headers["cache-control"] == "no-store"
        big = await r.browser.post(
            "/auth/backchannel-logout", data={"logout_token": "a" * (console.FORM_MAX_BYTES + 1)}
        )
        assert big.status_code == 400  # noqa: PLR2004
        json_body = await r.browser.post("/auth/backchannel-logout", json={"logout_token": "x"})
        assert json_body.status_code == 400  # noqa: PLR2004
        extra = await r.browser.post(
            "/auth/backchannel-logout", data={"logout_token": replay, "more": "1"}
        )
        assert extra.status_code == 400  # noqa: PLR2004
        assert (await r.browser.get("/auth/backchannel-logout")).status_code == 404  # noqa: PLR2004
        assert (await r.browser.get("/api/v1/me")).status_code == 200  # noqa: PLR2004

    run(tmp_path, scenario)


# -- configuration -------------------------------------------------------------------


# -- decisions with the decision scope (FLO-09, FLO-10-A4; SE-48 b) ---------------------

CID = "0b7d6b52-63f4-4d8e-9d47-6c1f6f0b9a11"
VOTE = {"task": 7, "outcome": "approved", "parameter_hash": "sha256:abc"}


async def ask_decision(
    r: Rig, body: Any = VOTE, *, key: str = "k-1", **headers: str
) -> httpx.Response:
    """The page asks flow-api to decide: the session's synchronizer token, the
    console's origin and one idempotency key."""
    sent = {
        CSRF_HEADER: await r.csrf(),
        "origin": URL,
        "idempotency-key": key,
        "accept-language": "de",
        "x-papaia-correlation-id": CID,
    } | headers
    return await r.browser.post("/auth/decision", json=body, headers=sent)


async def through_issuer(r: Rig, address: str, person: str = "anna") -> httpx.Response:
    """The browser at the issuer: single sign-on, or the form for ``person``."""
    at = await r.idp.get(address)
    if at.status_code == 200:  # noqa: PLR2004 - the sign-in form
        params = dict(httpx.URL(address).params)
        at = await r.idp.post("/authorize", data=params | {"person": person})
    assert at.status_code == 302  # noqa: PLR2004
    return await r.browser.get(at.headers["location"])


def test_a_decision_asks_the_issuer_for_the_decision_scope_for_this_call_only(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        # The session itself never carries the decision scope.
        assert (await r.browser.get("/api/v1/me/scope")).json() == {"scope": ["aud-flow", "openid"]}
        asked = await ask_decision(r, VOTE | {"form": {"cost_centre": "4711"}})
        assert asked.status_code == 200, asked.text  # noqa: PLR2004
        assert asked.headers["cache-control"] == "no-store"
        address = asked.json()["redirect"]
        assert set(asked.json()) == {"redirect"}
        target = urlsplit(address)
        assert f"{target.scheme}://{target.netloc}{target.path}" == IDP + "/authorize"
        params = {k: v[0] for k, v in parse_qs(target.query).items()}
        assert params["client_id"] == "flow-console"
        assert params["redirect_uri"] == URL + "/auth/callback"
        assert params["code_challenge_method"] == "S256"
        assert set(params["scope"].split()) == {"openid", "aud-flow", "flow:approval.decide"}
        # Nothing has reached the API yet.
        assert r.api.state.decisions == []

        back = await through_issuer(r, address)
        assert back.status_code == 303  # noqa: PLR2004
        assert back.headers["cache-control"] == "no-store"
        page = urlsplit(back.headers["location"])
        assert page.path == "/tasks/approvals/7"
        (result_id,) = parse_qs(page.query)["decision"]
        # The session cookie is not touched: the decision token is not in it.
        assert not any(c.startswith(SESSION_COOKIE) for c in back.headers.get_list("set-cookie"))
        assert "code=" not in back.headers["location"]

        # Exactly one call with the decision token, as the person, with the
        # page's key, language and correlation id; the cookie stays at the BFF.
        (call,) = r.api.state.decisions
        assert call == {
            "task": "7",
            "sub": "u-anna",
            "scope": ["aud-flow", "flow:approval.decide", "openid"],
            "key": "k-1",
            "cid": CID,
            "lang": "de",
            "cookie": None,
            "body": {
                "outcome": "approved",
                "parameter_hash": "sha256:abc",
                "form": {"cost_centre": "4711"},
            },
        }
        result = await r.browser.get(f"/auth/decision/{result_id}")
        assert result.status_code == 200  # noqa: PLR2004
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == {"task": 7, "status": 200, "body": {"decided": True}}
        # The result is read once.
        assert (await r.browser.get(f"/auth/decision/{result_id}")).status_code == 404  # noqa: PLR2004
        # The decision token is gone: nothing the console keeps holds it, and
        # the session goes on with its own token without the scope.
        assert await r.console.state.count("decision") == 0
        assert await r.console.state.count("result") == 0
        assert (await r.browser.get("/api/v1/me/scope")).json() == {"scope": ["aud-flow", "openid"]}

    run(tmp_path, scenario)


def test_the_comment_of_a_decision_goes_to_the_api_with_the_decision(tmp_path: Path) -> None:
    """FLO-09-A1: the comment is kept with the decision until the decision
    token arrives and sent with it, once."""

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        asked = await ask_decision(r, VOTE | {"comment": "Passt so.\nBitte bestellen."})
        assert asked.status_code == 200, asked.text  # noqa: PLR2004
        await through_issuer(r, asked.json()["redirect"])
        (call,) = r.api.state.decisions
        assert call["body"] == {
            "outcome": "approved",
            "parameter_hash": "sha256:abc",
            "comment": "Passt so.\nBitte bestellen.",
        }

    run(tmp_path, scenario)


def test_tel_16_the_notices_on_the_page_go_to_the_api_with_the_decision(tmp_path: Path) -> None:
    """They are those of the moment the person decided, not of the way back
    from the sign-in (ADR 0246)."""

    async def scenario(r: Rig) -> None:
        sent: list[str | None] = []
        api = r.console._api
        assert api is not None

        async def spy(scope: Any, receive: Any, send: Any) -> None:
            headers = {k.decode(): v.decode() for k, v in scope.get("headers") or []}
            if str(scope.get("path")).endswith("/decision"):
                sent.append(headers.get("x-flow-debug-notice"))
            await api(scope, receive, send)

        r.console._api = spy
        await r.sign_in()
        for number, said in enumerate(({"x-flow-debug-notice": "7,9"}, {})):
            asked = await ask_decision(r, key=f"k-{number}", **said)
            assert asked.status_code == 200, asked.text  # noqa: PLR2004
            await through_issuer(r, asked.json()["redirect"])
        assert sent == ["7,9", None]

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    "body",
    [
        VOTE | {"on_behalf_of": "P-x"},  # unknown field
        VOTE | {"task": "7"},
        VOTE | {"task": 0},
        VOTE | {"task": 10**18},
        VOTE | {"task": True},
        VOTE | {"outcome": ""},
        VOTE | {"outcome": "x" * 65},
        VOTE | {"parameter_hash": 5},
        VOTE | {"parameter_hash": "sha256:" + "a" * 200},
        VOTE | {"form": []},
        VOTE | {"form": {"text": "x" * 20_000}},
        VOTE | {"comment": 5},
        VOTE | {"comment": ""},
        VOTE | {"comment": "x" * 1001},
        VOTE | {"comment": "a\x00b"},
        {"task": 7, "outcome": "approved"},
        [VOTE],
    ],
)
def test_a_decision_request_is_checked_at_the_boundary(tmp_path: Path, body: Any) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        before = len(r.issuer.authorize_requests)
        refused = await ask_decision(r, body)
        assert refused.status_code == 400, refused.text  # noqa: PLR2004
        assert refused.json()["code"] == "FLOW-API-INVALID-REQUEST"
        assert len(r.issuer.authorize_requests) == before
        assert await r.console.state.count("decision") == 0

    run(tmp_path, scenario)


def test_a_decision_needs_the_session_its_token_the_origin_and_a_key(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        signed_out = await r.browser.post("/auth/decision", json=VOTE)
        assert signed_out.status_code == 401  # noqa: PLR2004
        await r.sign_in()
        wrong = await ask_decision(r, **{CSRF_HEADER: "x" * 43})
        assert (wrong.status_code, wrong.json()["code"]) == (403, "FLOW-API-FORBIDDEN")
        foreign = await ask_decision(r, origin="https://evil.test")
        assert foreign.status_code == 403  # noqa: PLR2004
        no_key = await ask_decision(r, key="")
        assert (no_key.status_code, no_key.json()["code"]) == (
            400,
            "FLOW-API-IDEMPOTENCY-KEY-REQUIRED",
        )
        not_json = await r.browser.post(
            "/auth/decision",
            content=b"task=7",
            headers={
                CSRF_HEADER: await r.csrf(),
                "origin": URL,
                "idempotency-key": "k-1",
                "content-type": "application/x-www-form-urlencoded",
            },
        )
        assert not_json.status_code == 400  # noqa: PLR2004
        assert await r.console.state.count("decision") == 0

    run(tmp_path, scenario)


def test_a_person_without_a_flow_role_asks_for_no_decision(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("carla")
        refused = await ask_decision(r)
        assert (refused.status_code, refused.json()["code"]) == (403, "FLOW-API-FORBIDDEN")
        assert await r.console.state.count("decision") == 0

    run(tmp_path, scenario)


def test_the_decision_belongs_to_the_session_that_asked_for_it(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        address = (await ask_decision(r)).json()["redirect"]
        at = await r.idp.get(address)
        callback = at.headers["location"]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=r.app), base_url=URL
        ) as other:
            # Another browser without this session cannot finish it.
            assert (await other.get(callback)).status_code == 400  # noqa: PLR2004
            # Nor can Ben's session in another browser.
            other.cookies.clear()
            start = await other.get("/auth/login")
            params = dict(httpx.URL(start.headers["location"]).params)
            form = await r.idp.post("/authorize", data=params | {"person": "ben"})
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=r.app), base_url=URL, cookies=other.cookies
            ) as ben:
                assert (await ben.get(form.headers["location"])).status_code == 303  # noqa: PLR2004
                assert (await ben.get(callback)).status_code == 400  # noqa: PLR2004
        assert r.api.state.decisions == []
        # The person who asked finishes it once.
        assert (await r.browser.get(callback)).status_code == 303  # noqa: PLR2004
        assert [c["sub"] for c in r.api.state.decisions] == ["u-anna"]
        assert (await r.browser.get(callback)).status_code == 400  # noqa: PLR2004
        assert await r.console.state.count("decision") == 0

    run(tmp_path, scenario)


def test_a_decision_signed_in_as_another_person_is_not_sent(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        address = (await ask_decision(r)).json()["redirect"]
        # Someone else signs in at the issuer in this browser: Ben's token
        # never decides on Anna's page.
        r.idp.cookies.clear()
        back = await through_issuer(r, address, person="ben")
        assert back.status_code == 303  # noqa: PLR2004
        assert r.api.state.decisions == []
        result_id = parse_qs(urlsplit(back.headers["location"]).query)["decision"][0]
        result = (await r.browser.get(f"/auth/decision/{result_id}")).json()
        assert (result["status"], result["body"]["code"]) == (401, "FLOW-API-UNAUTHENTICATED")
        # Anna's session is still Anna's.
        assert (await r.browser.get("/api/v1/me")).json()["sub"] == "u-anna"

    run(tmp_path, scenario)


def test_without_the_decision_scope_at_the_issuer_the_page_names_the_refusal(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        address = (await ask_decision(r)).json()["redirect"]
        back = await through_issuer(r, address)
        assert back.status_code == 303  # noqa: PLR2004
        assert r.api.state.decisions == []
        page = urlsplit(back.headers["location"])
        assert page.path == "/tasks/approvals/7"
        result_id = parse_qs(page.query)["decision"][0]
        result = (await r.browser.get(f"/auth/decision/{result_id}")).json()
        assert result["status"] == 503  # noqa: PLR2004
        assert result["body"]["code"] == "FLOW-APPROVAL-NOT-SET-UP"
        # The catalogue's words in the page's language (pattern 8): the
        # installation is not set up, the person is sent to the administration.
        assert result["body"]["title"].startswith("Freigaben können in dieser Installation")

    run(tmp_path, scenario, decision_scope=False)


def test_an_unfinished_decision_expires(tmp_path: Path) -> None:
    now = [time.time()]

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        address = (await ask_decision(r)).json()["redirect"]
        at = await r.idp.get(address)
        now[0] += console.DECISION_TTL_S + 1
        assert (await r.browser.get(at.headers["location"])).status_code == 400  # noqa: PLR2004
        assert r.api.state.decisions == []

    run(tmp_path, scenario, clock=lambda: now[0], lifetime=3600, idle=7200)


def test_open_decisions_and_unread_results_are_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(console, "DECISION_LIMIT", 2)

    async def scenario(r: Rig) -> None:
        await r.sign_in()
        first = (await ask_decision(r, key="k-1")).json()["redirect"]
        assert (await ask_decision(r, key="k-2")).status_code == 200  # noqa: PLR2004
        full = await ask_decision(r, key="k-3")
        assert (full.status_code, full.json()["code"]) == (409, "FLOW-API-CONCURRENCY-LIMIT")
        await through_issuer(r, first)
        for key in ("k-4", "k-5"):
            await through_issuer(r, (await ask_decision(r, key=key)).json()["redirect"])
        assert await r.console.state.count("result") == 2  # noqa: PLR2004

    run(tmp_path, scenario)


def test_a_result_is_read_only_by_its_session(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        back = await through_issuer(r, (await ask_decision(r)).json()["redirect"])
        result_id = parse_qs(urlsplit(back.headers["location"]).query)["decision"][0]
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=r.app), base_url=URL
        ) as other:
            assert (await other.get(f"/auth/decision/{result_id}")).status_code == 401  # noqa: PLR2004
        assert (await r.browser.get("/auth/decision/unknown-id-000000")).status_code == 404  # noqa: PLR2004
        assert (await r.browser.get(f"/auth/decision/{result_id}")).status_code == 200  # noqa: PLR2004

    run(tmp_path, scenario)


def _key_files(tmp_path: Path) -> Path:
    pem = tmp_path / "flow-console.pem"
    pem.write_bytes(
        KEY.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (tmp_path / "flow-console-jwks.json").write_text(json.dumps(console_jwks()), "utf-8")
    return pem


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "FLOW_CONSOLE_CLIENT_KEY": str(_key_files(tmp_path)),
        "FLOW_CONSOLE_URL": URL,
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_CONSOLE_AUTHORIZE_URL": IDP + "/authorize",
        "FLOW_IDP_TOKEN_URL": IDP + "/token",
        "FLOW_OIDC_JWKS_URL": IDP + "/jwks",
    } | extra


def test_config_is_off_without_the_client_key(tmp_path: Path) -> None:
    write_console(tmp_path)
    assert console.config_from_env({"FLOW_CONSOLE_URL": URL}) is None
    config = console.config_from_env(_env(tmp_path, FLOW_CONSOLE_DIR=str(tmp_path)))
    assert config is not None
    assert config.kid == KID
    assert config.redirect_uri == URL + "/auth/callback"
    assert config.logout_url == ""
    assert config.static_dir == tmp_path
    assert config.contact == ""
    assert config.installation == "papaia"
    assert config.catalog_path is None


def test_config_needs_the_manifest_of_the_built_console(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(INDEX, "utf-8")
    with pytest.raises(ConsoleConfigError, match="FLOW_CONSOLE_DIR"):
        console.config_from_env(_env(tmp_path, FLOW_CONSOLE_DIR=str(tmp_path)))


@pytest.mark.parametrize(
    ("change", "named"),
    [
        ({"FLOW_CONSOLE_URL": "http://flow.example.test"}, "FLOW_CONSOLE_URL"),
        ({"FLOW_CONSOLE_URL": URL + "/console"}, "FLOW_CONSOLE_URL"),
        ({"FLOW_CONSOLE_URL": URL + "?a=1"}, "FLOW_CONSOLE_URL"),
        ({"FLOW_CONSOLE_AUTHORIZE_URL": ""}, "FLOW_CONSOLE_AUTHORIZE_URL"),
        ({"FLOW_CONSOLE_CONTACT": "x" * 201}, "FLOW_CONSOLE_CONTACT"),
        ({"FLOW_CONSOLE_CONTACT": "a\nb"}, "FLOW_CONSOLE_CONTACT"),
        ({"FLOW_CONSOLE_DIR": "/does/not/exist"}, "FLOW_CONSOLE_DIR"),
        ({"FLOW_CONSOLE_CLIENT_ID": "flow-engine"}, "FLOW_CONSOLE_CLIENT_ID"),
        ({"FLOW_INSTALLATION_NAME": "x" * 61}, "FLOW_INSTALLATION_NAME"),
        ({"FLOW_INSTALLATION_NAME": "a\tb"}, "FLOW_INSTALLATION_NAME"),
    ],
)
def test_config_refuses_settings_that_do_not_fit(
    tmp_path: Path, change: dict[str, str], named: str
) -> None:
    with pytest.raises(ConsoleConfigError, match=named):
        console.config_from_env(_env(tmp_path, **change))


def test_config_allows_plain_http_only_on_loopback(tmp_path: Path) -> None:
    for url in ("http://localhost:63120", "http://127.0.0.1:63121"):
        config = console.config_from_env(_env(tmp_path, FLOW_CONSOLE_URL=url))
        assert config is not None and config.url == url


def test_config_refuses_a_key_without_its_jwks(tmp_path: Path) -> None:
    env = _env(tmp_path)
    (tmp_path / "flow-console-jwks.json").unlink()
    with pytest.raises(ConsoleConfigError, match="FLOW_CONSOLE_CLIENT_KEY"):
        console.config_from_env(env)


def test_sessions_are_bounded_and_expire() -> None:
    now = [1000.0]
    store = console.Sessions(ConsoleState(clock=lambda: now[0]), limit=2)

    def session(n: int) -> console.Session:
        return console.Session(
            subject=f"u-{n}",
            name="A",
            idp_sid=f"s-{n}",
            access_token="t",
            refresh_token="r",
            expires=1300.0,
            started=1000.0,
            ends=1900.0,
            roles=(),
        )

    async def main() -> None:
        first = await store.create(session(1))
        await store.create(session(2))
        third = await store.create(session(3))
        assert await store.get(first) is None  # the oldest gave way
        kept = await store.get(third)
        assert kept is not None and kept.subject == "u-3"
        now[0] = 2000.0
        assert await store.get(third) is None  # past the end of the sign-in
        assert await store.count() == 0

    asyncio.run(main())


def test_flow_api_starts_with_the_issuer_only_and_discovers_the_console_endpoints(
    tmp_path: Path,
) -> None:
    env = {
        "FLOW_CONSOLE_CLIENT_KEY": str(_key_files(tmp_path)),
        "FLOW_CONSOLE_URL": URL,
        "FLOW_OIDC_ISSUER": ISSUER,
    }
    # The start check names only what discovery cannot fill.
    api_service.check_settings(env)
    with pytest.raises(ConsoleConfigError, match="FLOW_CONSOLE_URL"):
        api_service.check_settings({k: v for k, v in env.items() if k != "FLOW_CONSOLE_URL"})
    with pytest.raises(ConsoleConfigError, match="FLOW_IDP_TOKEN_URL"):
        api_service.check_settings(env | {"FLOW_IDP_TOKEN_URL": "ftp://x"})
    issuer = ConsoleIssuer(console_jwks(), URL + "/auth/callback", base_url=IDP)

    async def main() -> None:
        # The issuer under its path, as discovery reaches it; its endpoints
        # under the root of the same app.
        realm = urlsplit(ISSUER).path
        app = Starlette(routes=[Mount(realm, app=issuer.app()), Mount("/", app=issuer.app())])
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as http:
            resolved = await api_service.oidc_endpoints(env, http)
            assert resolved["FLOW_CONSOLE_AUTHORIZE_URL"] == IDP + "/authorize"
            assert resolved["FLOW_IDP_TOKEN_URL"] == IDP + "/token"
            assert resolved["FLOW_OIDC_JWKS_URL"] == IDP + "/jwks"
            assert resolved["FLOW_CONSOLE_LOGOUT_URL"] == IDP + "/logout"
            api = stand_in_api(Jwks(IDP + "/jwks", http))
            gateway = console.in_front_of(api, resolved, http)
            assert isinstance(gateway, console.Gateway)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=gateway), base_url=URL
            ) as browser:
                start = await browser.get("/auth/login")
            assert start.headers["location"].startswith(IDP + "/authorize?")
            # Without the console only the JWKS address is discovered.
            plain = await api_service.oidc_endpoints({"FLOW_OIDC_ISSUER": ISSUER}, http)
            assert plain["FLOW_OIDC_JWKS_URL"] == IDP + "/jwks"
            assert "FLOW_CONSOLE_AUTHORIZE_URL" not in plain

    asyncio.run(main())


def test_flow_api_puts_the_console_in_front_only_when_configured(tmp_path: Path) -> None:
    api = stand_in_api(Jwks(IDP + "/jwks", httpx.AsyncClient()))
    assert console.in_front_of(api, {}, httpx.AsyncClient()) is api
    wrapped = console.in_front_of(api, _env(tmp_path), httpx.AsyncClient())
    assert isinstance(wrapped, console.Gateway)
    assert wrapped.api is api


# -- the name in the frame's account menu --------------------------------------------

_USER_ID = "3f1c9a52-7b1e-4c2d-9e8f-0a1b2c3d4e5f"


@pytest.mark.parametrize(
    ("claims", "name", "shown"),
    [
        ({"name": "Anna Albrecht", "preferred_username": "u-anna"}, "", "Anna Albrecht"),
        ({"given_name": "Anna", "family_name": "Albrecht"}, "", "Anna Albrecht"),
        ({"preferred_username": "u-anna"}, "", "u-anna"),
        ({}, "u-anna", "u-anna"),
        ({"email": "anna@example.org"}, "", "anna@example.org"),
        # A token without the claims of the profile scope: never the user id.
        ({}, "", console.NO_NAME),
        ({"name": _USER_ID}, _USER_ID, console.NO_NAME),
    ],
)
def test_the_account_menu_names_the_person_never_by_the_user_id(
    claims: dict[str, Any], name: str, shown: str
) -> None:
    principal = Principal(subject=_USER_ID, roles=frozenset(), name=name)
    assert console._name(claims, principal) == shown


def test_a_subject_that_is_no_user_id_still_names_the_person() -> None:
    assert console._name({}, Principal(subject="u-anna", roles=frozenset())) == "u-anna"
