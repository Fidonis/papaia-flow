"""Language and appearance of the console from the core service ``prefs`` (PLT-28, FLO-02;
ADR 0178).

A stand-in ``prefs`` answers ``GET`` and ``PUT /api/v1/preferences/me`` as
the interface spec 3.3 names them (etag, ``If-Match``); a stand-in exchange
hands out the person's token for ``papaia-prefs``. The sign-in rig of
``test_console`` plays the identity provider.
"""

from __future__ import annotations

import base64
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from papaia_kit.audit import validate_event
from papaia_kit.errors import ErrorClass
from papaia_kit.exchange import ExchangedToken, ExchangeError
from test_console import URL, Rig, _env, run

from papaia_flow_services import console
from papaia_flow_services.console_prefs import AUDIENCE, ConsolePrefs, PrefsAudience
from papaia_flow_services.console_state import ConsoleState

PREFS = "http://prefs.test:8080"
CID = "0b8f8a4e-6d3f-4c1e-9a55-4f4a3c2b1d00"
FORM = {"content-type": "application/x-www-form-urlencoded", "origin": URL}


@dataclass
class StandInPrefs:
    """``prefs`` for one person: the record, its etag and every call."""

    record: dict[str, Any] = field(
        default_factory=lambda: {
            "locale": "en",
            "appearance": "dark",
            "time_zone": "Europe/Berlin",
            "welcome_seen": {},
            "etag": "e1",
            "updated_at": "2026-11-20T08:00:00Z",
        }
    )
    calls: list[tuple[str, str, dict[str, str], Any]] = field(default_factory=list)
    down: bool = False

    def change(self, **values: str) -> str:
        """Another module (Mein Bereich, Studio) changed a value: a new etag."""
        self.record |= values
        self.record["etag"] = f"e{int(self.record['etag'][1:]) + 1}"
        return str(self.record["etag"])

    def send(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, bytes]:
        assert url == PREFS + "/api/v1/preferences/me"
        assert 0 < timeout <= 30  # noqa: PLR2004
        self.calls.append((method, url, dict(headers), json.loads(body) if body else None))
        if self.down:
            raise OSError("connection refused")
        if not headers.get("Authorization", "").startswith("Bearer prefs-token-of-"):
            return 401, b"{}"
        if method == "PUT":
            if headers.get("If-Match") != f'"{self.record["etag"]}"':
                return 412, b"{}"
            self.change(**json.loads(body or b"{}"))
        return 200, json.dumps(self.record).encode()

    def gets(self) -> int:
        return sum(1 for c in self.calls if c[0] == "GET")


@dataclass
class StandInExchange:
    """The exchange of ``flow-console``: the person's token for one audience."""

    audiences: list[str] = field(default_factory=list)
    # The issuer refuses a subject token past its ``exp``, as Keycloak does.
    clock: Callable[[], float] = time.time
    subjects: list[str] = field(default_factory=list)

    def exchange(
        self, subject_token: str, audience: str, *, correlation_id: str | None = None
    ) -> ExchangedToken:
        assert subject_token
        self.subjects.append(subject_token)
        if _expiry(subject_token) <= self.clock():
            raise ExchangeError(
                ErrorClass.UNAUTHENTICATED,
                "invalid_grant",
                audience=audience,
                correlation_id=correlation_id or "",
            )
        self.audiences.append(audience)
        return ExchangedToken(
            access_token=f"prefs-token-of-{len(self.audiences)}",
            audience=audience,
            sub="u-anna",
            expires_at=time.time() + 60,
            correlation_id=correlation_id or CID,
        )


def _expiry(token: str) -> float:
    """The ``exp`` of a JWT of the test issuer; an opaque token never ends."""
    parts = token.split(".")
    if len(parts) != 3:  # noqa: PLR2004
        return float("inf")
    body = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    return float(body["exp"])


@dataclass
class Wiring:
    prefs: StandInPrefs
    exchange: StandInExchange
    audit: list[Mapping[str, object]]
    console_prefs: ConsolePrefs


def wiring(domain: str | None = "example.test") -> Wiring:
    stand_in, exchange, rows = StandInPrefs(), StandInExchange(), []

    async def audit(row: Mapping[str, object]) -> None:
        rows.append(row)

    built = ConsolePrefs(
        PREFS,
        exchange,
        audit=audit,
        writer="flow/api",
        client_id="flow-console",
        domain=domain,
        transport=stand_in,
    )
    return Wiring(stand_in, exchange, rows, built)


def go(tmp_path: Path, w: Wiring, scenario: Any, **args: Any) -> None:
    run(tmp_path, scenario, prefs=w.console_prefs, **args)


async def _form(r: Rig, path: str, **fields: str) -> Any:
    csrf = (await r.browser.get("/auth/session")).json()["csrf"]
    body = "&".join(f"{k}={v}" for k, v in ({"pk_csrf": csrf} | fields).items())
    headers = FORM | {"referer": URL + "/runs", "x-papaia-correlation-id": CID}
    return await r.browser.post(path, content=body, headers=headers)


def test_theme_and_language_come_from_the_prefs_answer_at_sign_in(tmp_path: Path) -> None:
    """PLT-28-A2 (Flow part): prefs, not the browser or a claim, decides."""
    w = wiring()

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.text.startswith('<!doctype html>\n<html lang="en" data-theme="dark">')
        assert "<h1>Overview</h1>" in page.text
        # Read once at sign-in with the person's token for papaia-prefs only.
        assert w.prefs.gets() == 1
        assert set(w.exchange.audiences) == {AUDIENCE}

    go(tmp_path, w, scenario)


def test_a_change_in_another_module_shows_on_the_next_page_without_a_new_sign_in(
    tmp_path: Path,
) -> None:
    """Ä-34: Studio sets dark, prefs answers dark, Flow is dark on the next page."""
    w = wiring()
    w.prefs.record |= {"appearance": "light", "locale": "de"}

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        first = await r.browser.get("/")
        assert first.text.startswith('<!doctype html>\n<html lang="de" data-theme="light">')
        # Same etag: no new read.
        r.browser.cookies.set("pk_ui", "light.de.e1", domain="flow.example.test")
        await r.browser.get("/")
        assert w.prefs.gets() == 1
        etag = w.prefs.change(appearance="dark")
        r.browser.cookies.set("pk_ui", f"dark.de.{etag}", domain="flow.example.test")
        page = await r.browser.get("/runs")
        assert page.text.startswith('<!doctype html>\n<html lang="de" data-theme="dark">')
        assert w.prefs.gets() == 2  # noqa: PLR2004
        # The cookie only signals: its values never replace those of prefs.
        r.browser.cookies.set("pk_ui", f"light.en.{etag}", domain="flow.example.test")
        again = await r.browser.get("/runs")
        assert again.text.startswith('<!doctype html>\n<html lang="de" data-theme="dark">')

    go(tmp_path, w, scenario)


def test_a_change_after_the_access_token_ran_out_shows_on_the_next_page(
    tmp_path: Path,
) -> None:
    """Ä-34 with time passing: the person spent longer than the access token
    lives in Studio, switched to dark there, then opened Flow again. The page
    renews the session first, so the exchange gets a live subject token."""
    now = [time.time()]
    w = wiring()
    w.exchange.clock = w.console_prefs.clock = lambda: now[0]
    w.prefs.record |= {"appearance": "light"}

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        first = await r.browser.get("/")
        assert 'data-theme="light"' in first.text.split("\n")[1]
        renewals = len([t for t in r.issuer.token_requests if t["grant_type"] == "refresh_token"])
        now[0] += 600  # past the access token (300 s), within the idle time (1800 s)
        etag = w.prefs.change(appearance="dark")
        r.browser.cookies.set("pk_ui", f"dark.en.{etag}", domain="flow.example.test")
        page = await r.browser.get("/runs")
        assert page.status_code == 200  # noqa: PLR2004
        assert 'data-theme="dark"' in page.text.split("\n")[1]
        after = [t for t in r.issuer.token_requests if t["grant_type"] == "refresh_token"]
        assert len(after) == renewals + 1
        # No retry block is left behind: the next change shows at once.
        etag = w.prefs.change(appearance="light")
        r.browser.cookies.set("pk_ui", f"light.en.{etag}", domain="flow.example.test")
        again = await r.browser.get("/runs")
        assert 'data-theme="light"' in again.text.split("\n")[1]

    go(tmp_path, w, scenario, clock=lambda: now[0])


def test_a_page_after_the_issuer_session_ended_asks_for_a_new_sign_in(tmp_path: Path) -> None:
    now = [time.time()]
    w = wiring()
    w.exchange.clock = w.console_prefs.clock = lambda: now[0]

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        r.issuer.deliver = None  # no back-channel message reaches the console
        await r.issuer.end_session(r.issuer.session_of("anna"), "u-anna")
        now[0] += 600
        page = await r.browser.get("/runs?view=all")
        assert page.status_code == 302  # noqa: PLR2004
        assert page.headers["location"] == "/auth/login?return_to=%2Fruns%3Fview%3Dall"
        assert (await r.browser.get("/auth/session")).status_code == 401  # noqa: PLR2004

    go(tmp_path, w, scenario, clock=lambda: now[0])


def test_a_refused_subject_token_leaves_no_retry_block() -> None:
    """An expired subject token is no outage of prefs: ask again on the next page."""
    now = [1000.0]
    w = wiring()
    w.exchange.clock = w.console_prefs.clock = lambda: now[0]
    expired = "a." + base64.urlsafe_b64encode(b'{"exp": 900}').decode().rstrip("=") + ".c"
    values: dict[str, Any] = {}

    async def main() -> tuple[str, str, float]:
        return await w.console_prefs.current(values, 0.0, expired, None, cid=CID)

    import asyncio  # noqa: PLC0415

    assert asyncio.run(main()) == ("browser", "system", 0.0)
    w.prefs.down = True
    live = "a." + base64.urlsafe_b64encode(b'{"exp": 9000}').decode().rstrip("=") + ".c"

    async def outage() -> tuple[str, str, float]:
        return await w.console_prefs.current(values, 0.0, live, None, cid=CID)

    assert asyncio.run(outage())[2] == now[0] + 30  # a real outage still waits


def test_the_frame_switch_writes_to_prefs_with_if_match_and_one_audit_row(
    tmp_path: Path,
) -> None:
    """W-17: the footer switch writes through prefs, not into Flow."""
    w = wiring()

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        done = await _form(r, "/_kit/appearance", appearance="light")
        assert done.status_code == 303  # noqa: PLR2004
        assert done.headers["location"] == "/runs"
        put = [c for c in w.prefs.calls if c[0] == "PUT"]
        assert len(put) == 1
        assert put[0][2]["If-Match"] == '"e1"'
        assert put[0][3] == {"appearance": "light"}
        # pk_ui for every host of the installation; a session cookie, no person.
        cookie = next(c for c in done.headers.get_list("set-cookie") if c.startswith("pk_ui="))
        assert cookie == "pk_ui=light.en.e2; Domain=example.test; Path=/; Secure; SameSite=Lax"
        page = await r.browser.get("/runs")
        assert page.text.startswith('<!doctype html>\n<html lang="en" data-theme="light">')
        # One row per write, the field name only, with the correlation id.
        assert len(w.audit) == 1
        row = w.audit[0]
        validate_event({**row, "source_seq": 1})
        assert row["correlation_id"] == CID
        assert row["detail"] == {"objects": ["appearance"]}
        assert row["result"] == "allowed"
        assert row["azp"] == "flow-console"
        assert "light" not in json.dumps(row)
        done = await _form(r, "/_kit/language", language="de")
        assert done.status_code == 303  # noqa: PLR2004
        assert [c[3] for c in w.prefs.calls if c[0] == "PUT"][-1] == {"locale": "de"}
        assert len(w.audit) == 2  # noqa: PLR2004

    go(tmp_path, w, scenario)


def test_the_sidebar_state_goes_to_the_domain_of_pk_ui(tmp_path: Path) -> None:
    """Kit 0.4: one sidebar state for the modules; a host-only cookie goes first."""
    w = wiring()

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        done = await _form(r, "/_kit/sidebar", sidebar="collapsed")
        assert done.status_code == 303  # noqa: PLR2004
        cookies = [c for c in done.headers.get_list("set-cookie") if c.startswith("pk_sidebar=")]
        assert cookies == [
            "pk_sidebar=; Path=/; Max-Age=0",
            "pk_sidebar=collapsed; Domain=example.test; Path=/; Max-Age=31536000; HttpOnly;"
            " Secure; SameSite=Lax",
        ]

    go(tmp_path, w, scenario)


def test_a_stale_etag_is_read_again_and_the_change_sent_once_more(tmp_path: Path) -> None:
    w = wiring()

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        w.prefs.change(locale="de")  # Mein Bereich changed the language meanwhile
        done = await _form(r, "/_kit/appearance", appearance="light")
        assert done.status_code == 303  # noqa: PLR2004
        assert w.prefs.record["locale"] == "de"
        assert w.prefs.record["appearance"] == "light"
        assert len(w.audit) == 1

    go(tmp_path, w, scenario)


def test_a_refused_write_is_audited_and_changes_nothing(tmp_path: Path) -> None:
    w = wiring()

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        w.prefs.down = True
        done = await _form(r, "/_kit/appearance", appearance="light")
        assert done.status_code == 503  # noqa: PLR2004
        assert done.headers["content-type"] == "application/problem+json"
        assert not [c for c in done.headers.get_list("set-cookie") if c.startswith("pk_ui=")]
        assert [row["result"] for row in w.audit] == ["error"]
        w.prefs.down = False
        page = await r.browser.get("/")
        assert 'data-theme="dark"' in page.text.split("\n")[1]

    go(tmp_path, w, scenario)


def test_a_refused_write_sends_the_browser_back_with_a_sentence_not_a_document(
    tmp_path: Path,
) -> None:
    """The frame's switch is a form of the page: when prefs does not store the
    choice, the browser goes back to its page with a marker the page shows,
    never to an error document; the choice is not kept."""
    w = wiring()

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        w.prefs.down = True
        csrf = (await r.browser.get("/auth/session")).json()["csrf"]
        headers = FORM | {
            "referer": URL + "/workflows?folder=demo",
            "accept": "text/html,application/xhtml+xml",
            "x-papaia-correlation-id": CID,
        }
        done = await r.browser.post(
            "/_kit/appearance", content=f"pk_csrf={csrf}&appearance=light", headers=headers
        )
        assert done.status_code == 303  # noqa: PLR2004
        assert done.headers["location"] == "/workflows?folder=demo&pk_notice=frame-unsaved"
        assert not [c for c in done.headers.get_list("set-cookie") if c.startswith("pk_ui=")]
        w.prefs.down = False
        page = await r.browser.get("/")
        assert 'data-theme="dark"' in page.text.split("\n")[1]

    go(tmp_path, w, scenario)


def test_without_prefs_the_page_renders_with_the_defaults_and_asks_again_later(
    tmp_path: Path,
) -> None:
    now = [time.time()]
    w = wiring()
    w.prefs.down = True
    w.console_prefs.clock = lambda: now[0]

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.status_code == 200  # noqa: PLR2004
        assert page.text.startswith('<!doctype html>\n<html lang="de">')
        asked = len(w.prefs.calls)
        await r.browser.get("/", headers={"accept-language": "de"})
        assert len(w.prefs.calls) == asked  # not again within 30 s
        w.prefs.down = False
        now[0] += 31
        page = await r.browser.get("/", headers={"accept-language": "de"})
        assert page.text.startswith('<!doctype html>\n<html lang="en" data-theme="dark">')

    go(tmp_path, w, scenario, clock=lambda: now[0], lifetime=3600, idle=7200)


def test_the_exchange_asks_only_for_prefs() -> None:
    exchange = StandInExchange()
    only = PrefsAudience(exchange)
    assert only.exchange("t", AUDIENCE).audience == AUDIENCE
    with pytest.raises(Exception, match="audience_not_prefs"):
        only.exchange("t", "papaia-data")
    assert exchange.audiences == [AUDIENCE]


def test_config_reads_the_prefs_address_and_the_cookie_domain(tmp_path: Path) -> None:
    config = console.config_from_env(
        _env(tmp_path, FLOW_PREFS_URL=PREFS, FLOW_PREFS_COOKIE_DOMAIN="example.test")
    )
    assert config is not None
    assert (config.prefs_url, config.prefs_cookie_domain) == (PREFS, "example.test")
    plain = console.config_from_env(_env(tmp_path))
    assert plain is not None and (plain.prefs_url, plain.prefs_cookie_domain) == ("", None)
    for bad in ("Example.test", "a..b", "-a.test", "x" * 254):
        with pytest.raises(console.ConsoleConfigError, match="FLOW_PREFS_COOKIE_DOMAIN"):
            console.config_from_env(_env(tmp_path, FLOW_PREFS_COOKIE_DOMAIN=bad))
    with pytest.raises(console.ConsoleConfigError, match="FLOW_PREFS_URL"):
        console.config_from_env(_env(tmp_path, FLOW_PREFS_URL="ftp://prefs"))


def test_flow_api_wires_prefs_and_the_shared_store_from_the_settings(tmp_path: Path) -> None:
    import httpx  # noqa: PLC0415
    from test_console import IDP, stand_in_api  # noqa: PLC0415

    from papaia_flow_services.oidc import Jwks  # noqa: PLC0415

    api = stand_in_api(Jwks(IDP + "/jwks", httpx.AsyncClient()))
    wrapped = console.in_front_of(api, _env(tmp_path, FLOW_PREFS_URL=PREFS), httpx.AsyncClient())
    assert isinstance(wrapped, console.Gateway)
    assert wrapped.console.prefs is not None
    assert wrapped.console.prefs.client.url == PREFS + "/api/v1/preferences/me"
    assert isinstance(wrapped.console.state, ConsoleState)
    plain = console.in_front_of(api, _env(tmp_path), httpx.AsyncClient())
    assert isinstance(plain, console.Gateway) and plain.console.prefs is None


def test_prefs_writes_are_refused_without_the_audit_wiring(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """W-17: one audit row per write. Without the database and the stack's
    audit forwarder no row could be written, so no write is made (and the
    start says so once)."""
    import httpx  # noqa: PLC0415
    from test_console import IDP, stand_in_api  # noqa: PLC0415

    from papaia_flow_services.oidc import Jwks  # noqa: PLC0415

    api = stand_in_api(Jwks(IDP + "/jwks", httpx.AsyncClient()))
    pool: Any = object()  # never used before a request
    env = _env(tmp_path, FLOW_PREFS_URL=PREFS)
    cases = [
        (env | {"PAPAIA_MODE": "suite"}, None, False),
        (env | {"PAPAIA_MODE": "standalone"}, pool, False),
        (env, pool, False),
        (env | {"PAPAIA_MODE": "suite"}, pool, True),
    ]
    for settings, given, audited in cases:
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="papaia.flow.console"):
            wrapped = console.in_front_of(api, settings, httpx.AsyncClient(), given)
        assert isinstance(wrapped, console.Gateway)
        assert wrapped.console.prefs is not None
        assert wrapped.console.prefs.audited is audited
        warned = [r for r in caplog.records if "not audited" in r.getMessage()]
        assert len(warned) == (0 if audited else 1)


def test_an_unaudited_wiring_refuses_the_write_before_prefs_is_asked(tmp_path: Path) -> None:
    stand_in, exchange = StandInPrefs(), StandInExchange()
    unaudited = ConsolePrefs(
        PREFS,
        exchange,
        audit=None,
        writer="flow/api",
        client_id="flow-console",
        transport=stand_in,
    )
    w = Wiring(stand_in, exchange, [], unaudited)

    async def scenario(r: Rig) -> None:
        await r.sign_in(return_to="/")
        reads = len(stand_in.calls)
        done = await _form(r, "/_kit/appearance", appearance="light")
        assert done.status_code == 503  # noqa: PLR2004
        assert done.headers["content-type"] == "application/problem+json"
        assert len(stand_in.calls) == reads  # no PUT
        assert not [c for c in done.headers.get_list("set-cookie") if c.startswith("pk_ui=")]
        # Reading still works: the page shows the values of prefs.
        page = await r.browser.get("/")
        assert 'data-theme="dark"' in page.text.split("\n")[1]

    go(tmp_path, w, scenario)
