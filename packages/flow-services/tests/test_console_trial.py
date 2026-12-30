"""The console starts a test run with a silent sign-in at ``flow-engine``
(FL-05, FL-15 exception, modul-flow 3.3; FLO-06; ADR 0179).

The test issuer (``console_issuer``) plays the identity provider for
``flow-console`` and ``flow-engine``. flow-control is played by the commands
of the trial custody with the real redemption of ``flow-engine`` against the
issuer; the API behind the gateway is a stand-in of the test-run route that
records who called it and whether a token of the person was held meanwhile.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from console_issuer import ISSUER, ConsoleIssuer
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from test_console import IDP, KEY, KID, URL, console_jwks, write_console

from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_services import platform_audit, trial
from papaia_flow_services.console import CSRF_HEADER, Console, ConsoleConfig
from papaia_flow_services.exchange import KeycloakExchange
from papaia_flow_services.oidc import Jwks, OidcVerifier, TokenError
from papaia_flow_services.trial_sign_in import CALLBACK_PATH, TrialCommands, TrialCustody

ENGINE_KEY = ec.generate_private_key(ec.SECP256R1())
ENGINE_KID = "flow-engine-1"
CID = "4c1d2e3f-63f4-4d8e-9d47-6c1f6f0b9a22"
TRIAL = {"workflow": "invoices", "input": {"number": "R-1"}, "approval": "approved"}
TRIAL_RESULT = {
    "mode": "test",
    "workflow": "invoices",
    "outcome": "succeeded",
    "steps": [],
    "not_reached": [],
}


@dataclass
class Control:
    """flow-control: the commands of the trial custody, nothing else."""

    commands: TrialCommands
    sent: list[tuple[str, dict[str, str]]] = field(default_factory=list)

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        assert re.fullmatch(r"[0-9a-f]{64}", command_id)
        self.sent.append((name, platform_audit.channel_headers()))
        return await self.commands.handlers()[name](args)


@dataclass
class Rig:
    issuer: ConsoleIssuer
    browser: httpx.AsyncClient
    idp: httpx.AsyncClient
    console: Console
    app: Any
    control: Control
    calls: list[dict[str, Any]]
    rows: list[dict[str, Any]]

    async def sign_in(
        self, person: str = "anna", browser: httpx.AsyncClient | None = None,
        idp: httpx.AsyncClient | None = None,
    ) -> None:  # fmt: skip
        browser, idp = browser or self.browser, idp or self.idp
        start = await browser.get("/auth/login", params={"return_to": "/workflows"})
        params = dict(httpx.URL(start.headers["location"]).params)
        form = await idp.post("/authorize", data=params | {"person": person})
        assert form.status_code == 302  # noqa: PLR2004
        assert (await browser.get(form.headers["location"])).status_code == 303  # noqa: PLR2004

    async def start(
        self,
        body: Any = TRIAL,
        browser: httpx.AsyncClient | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        browser = browser or self.browser
        csrf = (await browser.get("/auth/session")).json().get("csrf", "")
        sent = {
            CSRF_HEADER: csrf,
            "origin": URL,
            "idempotency-key": "trial-1",
            "accept-language": "de",
            "x-papaia-correlation-id": CID,
        } | (headers or {})
        return await browser.post("/auth/test-run", json=body, headers=sent)


# Set to hold the next walk of the stand-in until the event is set.
HOLD: list[asyncio.Event] = []


def _stand_in_api(jwks: Jwks, custody: TrialCustody, calls: list[dict[str, Any]]) -> Starlette:
    """The test-run route as flow-api checks it: the person's session token."""
    verifier = OidcVerifier(ISSUER, "flow", jwks)

    async def test_run(request: Request) -> Response:
        try:
            principal = await verifier.verify(
                request.headers.get("authorization", "").removeprefix("Bearer ")
            )
        except TokenError:
            return JSONResponse({"code": "FLOW-API-UNAUTHENTICATED"}, status_code=401)
        calls.append(
            {
                "path": request.url.path,
                "sub": principal.subject,
                "azp": principal.azp,
                "key": request.headers.get("idempotency-key"),
                "cid": request.headers.get("x-papaia-correlation-id"),
                "cookie": request.headers.get("cookie"),
                "body": await request.json(),
                # Who flow-control holds a token for while the test run walks.
                "held": [custody.holder(t) for t in list(custody._held)],  # noqa: SLF001
                "trials": list(custody._held),  # noqa: SLF001
            }
        )
        if HOLD:
            # A walk that waits for a read: the page sees it running (ADR 0226).
            sent = calls[-1]["body"]
            trial._PROGRESS[sent["trial"]] = {  # noqa: SLF001
                "mode": "test",
                "outcome": "running",
                "output": None,
                "steps": [{"step": "lesen", "type": "llm@1", "state": "running", "output": None}],
                "not_reached": [],
            }
            await HOLD.pop().wait()
        return JSONResponse(TRIAL_RESULT)

    return Starlette(
        routes=[
            Route("/api/v1/workflows/test-run", test_run, methods=["POST"]),
            Route("/api/v1/workflows/{name}/test-run", test_run, methods=["POST"]),
        ]
    )


@asynccontextmanager
async def rig(tmp_path: Path, **issuer_args: Any) -> AsyncIterator[Rig]:
    issuer = ConsoleIssuer(
        console_jwks(),
        URL + "/auth/callback",
        base_url=IDP,
        engine_jwks=ContextAssertions(ENGINE_KEY, ENGINE_KID, "", "").jwks(),
        engine_redirect=URL + CALLBACK_PATH,
        **issuer_args,
    )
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
    async with (
        httpx.AsyncClient(transport=transport) as server_http,
        httpx.AsyncClient(transport=transport, base_url=IDP) as idp,
    ):
        engine = KeycloakExchange(
            token_url=IDP + "/token",
            issuer=ISSUER,
            client_id="flow-engine",
            client_key=ENGINE_KEY,
            kid=ENGINE_KID,
            keys=Jwks(IDP + "/jwks", server_http),
            http=server_http,
        )
        custody = TrialCustody(engine)
        rows: list[dict[str, Any]] = []

        async def record(**row: Any) -> None:
            rows.append(row)

        control = Control(TrialCommands(custody, record))
        calls: list[dict[str, Any]] = []
        bff = Console(config, server_http, control=control)
        app = bff.gateway(_stand_in_api(Jwks(IDP + "/jwks", server_http), custody, calls))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=URL, follow_redirects=False
        ) as browser:
            yield Rig(issuer, browser, idp, bff, app, control, calls, rows)


def run(tmp_path: Path, scenario: Callable[[Rig], Awaitable[None]], **issuer_args: Any) -> None:
    async def main() -> None:
        async with rig(tmp_path, **issuer_args) as r:
            await scenario(r)

    asyncio.run(main())


async def silently(r: Rig, address: str, idp: httpx.AsyncClient | None = None) -> httpx.Response:
    """The browser at the issuer: an answer without a sign-in form."""
    at = await (idp or r.idp).get(address)
    assert at.status_code == 302, at.text  # noqa: PLR2004 - never the password form
    return at


def _query(address: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(address).query).items()}


async def _result(r: Rig, back: httpx.Response) -> httpx.Response:
    await r.console.trials_settled()
    page = urlsplit(back.headers["location"])
    assert page.path == "/workflows/invoices/test"
    (rid,) = parse_qs(page.query)["trial"]
    return await r.browser.get(f"/auth/test-run/{rid}")


def test_the_start_sends_the_browser_silently_to_flow_engine(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        asked = await r.start()
        assert asked.status_code == 200, asked.text  # noqa: PLR2004
        assert asked.headers["cache-control"] == "no-store"
        assert set(asked.json()) == {"redirect"}
        target = urlsplit(asked.json()["redirect"])
        assert f"{target.scheme}://{target.netloc}{target.path}" == IDP + "/authorize"
        params = _query(asked.json()["redirect"])
        assert params["client_id"] == "flow-engine"
        assert params["redirect_uri"] == URL + "/auth/test-run/callback"
        assert params["scope"] == "openid"
        assert params["prompt"] == "none"
        assert params["response_type"] == "code"
        assert params["code_challenge_method"] == "S256"
        assert len(params["code_challenge"]) == 43  # noqa: PLR2004
        assert len(params["state"]) >= 43 and len(params["nonce"]) >= 43  # noqa: PLR2004
        # Nothing ran and nothing is held before the answer of the issuer.
        assert r.calls == [] and r.control.sent == []

    run(tmp_path, scenario)


def test_the_test_run_starts_without_a_second_prompt_and_holds_the_token_only_meanwhile(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        at = await silently(r, (await r.start()).json()["redirect"])
        assert urlsplit(at.headers["location"]).path == CALLBACK_PATH
        back = await r.browser.get(at.headers["location"])
        await r.console.trials_settled()
        assert back.status_code == 303, back.text  # noqa: PLR2004
        assert back.headers["cache-control"] == "no-store"
        assert "code=" not in back.headers["location"]
        # The API saw the test run once, as Anna with her session token; the
        # cookie stayed at the BFF, and flow-control held exactly her token.
        (call,) = r.calls
        assert call["path"] == "/api/v1/workflows/invoices/test-run"
        assert (call["sub"], call["azp"], call["key"], call["cid"]) == (
            "u-anna",
            "flow-console",
            "trial-1",
            CID,
        )
        assert call["cookie"] is None
        # The walk names the test run whose token flow-control holds (ADR 0180).
        assert call["body"] == {
            "input": {"number": "R-1"},
            "approval": "approved",
            "samples": {},
            "trial": call["trials"][0],
        }
        assert call["held"] == ["u-anna"]
        # The test run is over: the token is gone from flow-control's memory.
        assert len(r.control.commands.custody) == 0
        assert [name for name, _ in r.control.sent] == ["redeem_trial_code", "end_trial"]
        assert all(h.get("X-Papaia-Correlation-Id") == CID for _, h in r.control.sent)
        # The code went to flow-control and was redeemed by flow-engine there.
        engine = [f for f in r.issuer.token_requests if f.get("client_id") == "flow-engine"]
        assert [f["grant_type"] for f in engine] == ["authorization_code"]
        assert r.issuer.revocations == []
        (row,) = r.rows
        assert row["action"] == "workflow.test_run_sign_in"
        result = await _result(r, back)
        assert result.status_code == 200  # noqa: PLR2004
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == {
            "workflow": "invoices",
            "status": 200,
            "body": TRIAL_RESULT,
            "input": {"number": "R-1"},
            "approval": "approved",
        }
        assert (await _result(r, back)).status_code == 404  # noqa: PLR2004 - read once
        # Nothing of the sign-in at flow-engine stays with the console.
        assert r.console._trials == {}  # noqa: SLF001
        assert r.console._trial_results == {}  # noqa: SLF001

    run(tmp_path, scenario)


def test_a_definition_of_the_editor_is_tested_the_same_way(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        asked = await r.start(TRIAL | {"definition": "kind: Workflow\n"})
        back = await r.browser.get(
            (await silently(r, asked.json()["redirect"])).headers["location"]
        )
        await r.console.trials_settled()
        assert back.status_code == 303  # noqa: PLR2004
        (call,) = r.calls
        assert call["path"] == "/api/v1/workflows/test-run"
        assert call["body"]["definition"] == "kind: Workflow\n"

    run(tmp_path, scenario)


def test_the_editor_gets_the_result_back_on_its_canvas(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        asked = await r.start(TRIAL | {"page": "editor"})
        assert asked.status_code == 200, asked.text  # noqa: PLR2004
        back = await r.browser.get(
            (await silently(r, asked.json()["redirect"])).headers["location"]
        )
        await r.console.trials_settled()
        assert back.status_code == 303  # noqa: PLR2004
        page = urlsplit(back.headers["location"])
        assert page.path == "/workflows/invoices/edit"
        (rid,) = parse_qs(page.query)["trial"]
        result = await r.browser.get(f"/auth/test-run/{rid}")
        assert result.status_code == 200  # noqa: PLR2004
        # The page is the console's choice only; the API never sees it.
        (call,) = r.calls
        assert "page" not in call["body"]

    run(tmp_path, scenario)


def test_login_required_asks_for_a_new_sign_in_and_starts_nothing(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        # The issuer session ended (another tab signed out): prompt=none cannot answer.
        r.idp.cookies.clear()
        at = await silently(r, (await r.start()).json()["redirect"])
        assert _query(at.headers["location"])["error"] == "login_required"
        back = await r.browser.get(at.headers["location"])
        await r.console.trials_settled()
        assert back.status_code == 303  # noqa: PLR2004
        result = (await _result(r, back)).json()
        assert result["status"] == 401  # noqa: PLR2004
        assert result["body"]["code"] == "FLOW-TRIAL-SIGN-IN-REQUIRED"
        assert result["input"] == {"number": "R-1"}
        # No fallback: no delegation, no service account, no call at all.
        assert r.calls == [] and r.control.sent == [] and r.rows == []

    run(tmp_path, scenario)


def test_interaction_required_is_a_new_sign_in_as_well(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        r.issuer.engine_error = "interaction_required"
        at = await silently(r, (await r.start()).json()["redirect"])
        result = (await _result(r, await r.browser.get(at.headers["location"]))).json()
        assert result["body"]["code"] == "FLOW-TRIAL-SIGN-IN-REQUIRED"
        assert r.calls == []

    run(tmp_path, scenario)


def test_another_error_of_the_issuer_names_its_class_only(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        r.issuer.engine_error = "temporarily_unavailable"
        at = await silently(r, (await r.start()).json()["redirect"])
        result = (await _result(r, await r.browser.get(at.headers["location"]))).json()
        assert result["status"] == 502  # noqa: PLR2004
        assert result["body"]["code"] == "FLOW-TRIAL-SIGN-IN-FAILED"
        assert result["body"]["detail"] == "temporarily_unavailable"
        assert r.calls == [] and r.control.sent == []

    run(tmp_path, scenario)


def test_an_offline_session_is_refused_revoked_and_starts_nothing(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        at = await silently(r, (await r.start()).json()["redirect"])
        result = (await _result(r, await r.browser.get(at.headers["location"]))).json()
        assert result["body"]["code"] == "FLOW-TRIAL-SIGN-IN-FAILED"
        assert r.calls == []
        assert [v["client_id"] for v in r.issuer.revocations] == ["flow-engine"]
        assert len(r.control.commands.custody) == 0
        (row,) = r.rows
        assert row["result"] == "denied"

    run(tmp_path, scenario, engine_offline=True)


def test_a_callback_with_a_foreign_state_is_refused(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        await r.start()
        answer = await r.browser.get(CALLBACK_PATH, params={"state": "x" * 43, "code": "c-1"})
        assert answer.status_code == 400  # noqa: PLR2004
        assert answer.headers["content-type"].startswith("text/plain")
        assert r.calls == [] and r.control.sent == []

    run(tmp_path, scenario)


def test_a_callback_from_another_session_is_refused_and_the_test_run_waits(
    tmp_path: Path,
) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        at = await silently(r, (await r.start()).json()["redirect"])
        callback = at.headers["location"]
        transport = httpx.ASGITransport(app=r.app)
        idp_transport = httpx.ASGITransport(app=r.issuer.app())
        async with (
            httpx.AsyncClient(transport=transport, base_url=URL) as other,
            httpx.AsyncClient(transport=idp_transport, base_url=IDP) as other_idp,
        ):
            # A browser without a session, then Ben's own session.
            assert (await other.get(callback)).status_code == 400  # noqa: PLR2004
            await r.sign_in("ben", other, other_idp)
            assert (await other.get(callback)).status_code == 400  # noqa: PLR2004
        assert r.calls == [] and r.control.sent == []
        # Anna's own browser still completes it.
        back = await r.browser.get(callback)
        await r.console.trials_settled()
        assert back.status_code == 303  # noqa: PLR2004
        assert [c["sub"] for c in r.calls] == ["u-anna"]

    run(tmp_path, scenario)


def test_a_result_is_read_only_by_its_session(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        at = await silently(r, (await r.start()).json()["redirect"])
        back = await r.browser.get(at.headers["location"])
        await r.console.trials_settled()
        (rid,) = parse_qs(urlsplit(back.headers["location"]).query)["trial"]
        transport = httpx.ASGITransport(app=r.app)
        idp_transport = httpx.ASGITransport(app=r.issuer.app())
        async with (
            httpx.AsyncClient(transport=transport, base_url=URL) as other,
            httpx.AsyncClient(transport=idp_transport, base_url=IDP) as other_idp,
        ):
            await r.sign_in("ben", other, other_idp)
            assert (await other.get(f"/auth/test-run/{rid}")).status_code == 404  # noqa: PLR2004
        assert (await r.browser.get(f"/auth/test-run/{rid}")).status_code == 200  # noqa: PLR2004

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    "body",
    [
        TRIAL | {"extra": 1},
        {k: v for k, v in TRIAL.items() if k != "workflow"},
        TRIAL | {"workflow": "../invoices"},
        TRIAL | {"input": []},
        TRIAL | {"approval": "maybe"},
        TRIAL | {"definition": 7},
        TRIAL | {"page": "elsewhere"},
        TRIAL | {"samples": {"fetch": {"output": 1, "more": 2}}},
        ["not", "an", "object"],
    ],
)
def test_the_start_is_checked_at_the_boundary(tmp_path: Path, body: Any) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        asked = await r.start(body)
        assert asked.status_code == 400, asked.text  # noqa: PLR2004
        assert asked.json()["code"] == "FLOW-API-INVALID-REQUEST"
        assert r.console._trials == {}  # noqa: SLF001

    run(tmp_path, scenario)


def test_the_start_needs_the_session_its_token_the_origin_and_a_key(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        assert (await r.start()).status_code == 401  # noqa: PLR2004 - no session
        await r.sign_in()
        assert (await r.start(headers={CSRF_HEADER: "wrong"})).status_code == 403  # noqa: PLR2004
        assert (await r.start(headers={"origin": "https://evil.example"})).status_code == 403  # noqa: PLR2004
        assert (await r.start(headers={"idempotency-key": ""})).status_code == 400  # noqa: PLR2004
        assert r.console._trials == {}  # noqa: SLF001

    run(tmp_path, scenario)


def test_a_person_without_a_flow_role_starts_no_test_run(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in("carla")
        assert (await r.start()).status_code == 403  # noqa: PLR2004

    run(tmp_path, scenario)


def test_a_new_start_replaces_the_open_one_of_the_session(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        first = (await r.start()).json()["redirect"]
        await r.start()
        assert len(r.console._trials) == 1  # noqa: SLF001
        at = await silently(r, first)
        assert (await r.browser.get(at.headers["location"])).status_code == 400  # noqa: PLR2004
        assert r.calls == []

    run(tmp_path, scenario)


def test_without_flow_control_the_console_starts_no_test_run(tmp_path: Path) -> None:
    async def scenario(r: Rig) -> None:
        await r.sign_in()
        r.console._control = None  # noqa: SLF001
        asked = await r.start()
        assert asked.status_code == 503  # noqa: PLR2004
        assert asked.json()["code"] == "FLOW-API-CONTROL-UNAVAILABLE"

    run(tmp_path, scenario)


def test_the_page_follows_a_running_test_run_and_reads_its_answer_once(tmp_path: Path) -> None:
    """ADR 0226: the browser comes back at once; while the walk waits for a
    read the page reads the steps so far, the waiting one as running; then
    the answer, once, and nothing of the progress stays."""

    async def scenario(r: Rig) -> None:
        hold = asyncio.Event()
        HOLD.append(hold)
        await r.sign_in()
        at = await silently(r, (await r.start()).json()["redirect"])
        back = await r.browser.get(at.headers["location"])
        assert back.status_code == 303  # noqa: PLR2004 - before the walk has answered
        (rid,) = parse_qs(urlsplit(back.headers["location"]).query)["trial"]
        for _ in range(200):
            seen = (await r.browser.get(f"/auth/test-run/{rid}")).json()
            if seen["progress"]["steps"]:
                break
            await asyncio.sleep(0.01)
        assert seen["running"] is True
        assert seen["progress"]["steps"] == [
            {"step": "lesen", "type": "llm@1", "state": "running", "output": None}
        ]
        assert seen["input"] == {"number": "R-1"}
        # Read again: still there while it runs.
        assert (await r.browser.get(f"/auth/test-run/{rid}")).json()["running"] is True
        hold.set()
        await r.console.trials_settled()
        done = (await r.browser.get(f"/auth/test-run/{rid}")).json()
        assert (done["status"], done["body"]) == (200, TRIAL_RESULT)
        assert (await r.browser.get(f"/auth/test-run/{rid}")).status_code == 404  # noqa: PLR2004
        assert trial._PROGRESS == {}  # noqa: SLF001
        assert len(r.control.commands.custody) == 0

    run(tmp_path, scenario)
