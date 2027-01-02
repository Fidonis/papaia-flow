"""The grant page of the delegation flow.run at the holder (FL-15, FL-22,
sicherheit 1.10, oberflaeche 2.5; RE-69, RE-80, E-22, Ä-57; ADR 0139).

No database and no IdP: the store and the code redemption are stand-ins with
the contract of :class:`RunDelegations` and :class:`KeycloakExchange`; see
``test_delegation_code.py`` for the redemption at the IdP."""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import re
import urllib.parse
import uuid
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from catalog_support import TEXT
from catalog_support import services as catalog_file
from papaia_kit import catalog as kit

from papaia_flow_services import delegation_page, platform_audit, wiring
from papaia_flow_services.adapters import AdapterError
from papaia_flow_services.delegation_page import (
    CALLBACK_PATH,
    COOKIE,
    PATH,
    DelegationPage,
    GrantState,
    SignedIn,
)
from papaia_flow_services.run_delegation import (
    FRESH_S,
    Delegation,
    DelegationError,
    Limits,
    Sealer,
)

PUBLIC = "https://flow.example.org"
AUTHORIZE = "https://auth.example.org/realms/papaia/protocol/openid-connect/auth"
ZONE = ZoneInfo("Europe/Berlin")
ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
OFFLINE = "offline-material-of-anna.0123456789"
# 2026-11-22 10:00 UTC, a Sunday.
NOW = dt.datetime(2026, 11, 22, 10, 0, tzinfo=dt.UTC)
KEY = bytes(range(32))


def _ui(ident: str, targets: dict[str, Any], state: str = "running") -> dict[str, Any]:
    return {
        "id": ident,
        "provider": f"papaia-{ident}",
        "version": "1.0.0",
        "kind": "ui",
        "state": state,
        "trust": "platform",
        "title": dict(TEXT),
        "identity": ["person"],
        "ui": [
            {
                "id": ident,
                "title": dict(TEXT),
                "icon": ident,
                "order": 10,
                "public_url": f"https://{ident}.example.org/",
                "visible_for_roles": [],
                "opens_in": "same_tab",
                "targets": targets,
            }
        ],
    }


CATALOG = kit.parse_services(
    catalog_file(
        _ui("me", {"delegations": {"pattern": "/delegations"}}),
        _ui("flow", {"form": {"pattern": "/forms/{form_id}"}}),
        _ui("studio", {"app": {"pattern": "/apps/{app_id}"}}, state="stopped"),
    )
)


@dataclass
class _Store:
    """The contract of :meth:`RunDelegations.grant` without a database."""

    limits: Limits = field(default_factory=Limits)
    granted: list[tuple[str, str, float]] = field(default_factory=list)
    correlations: list[str] = field(default_factory=list)
    refuse: str | None = None

    async def grant(
        self, sub: str, refresh_token: str, *, auth_time: float, actor: str | None = None
    ) -> Delegation:
        if self.refuse:
            raise DelegationError(self.refuse)
        if NOW.timestamp() - auth_time > FRESH_S:
            raise DelegationError("fresh_login")
        row = platform_audit.submission(
            "run_delegation.granted", object_kind="delegation", object_id="x",
            actor=sub, writer="flow-control",
        )  # fmt: skip
        self.correlations.append(row["correlation_id"])
        self.granted.append((sub, refresh_token, auth_time))
        most = NOW + dt.timedelta(days=self.limits.max_days)
        return Delegation(
            delegation_id=uuid.uuid4(),
            sub=sub,
            purposes=("flow.run",),
            granted_at=NOW,
            idle_expires_at=min(NOW + dt.timedelta(days=self.limits.idle_days), most),
            max_expires_at=most,
            last_redeemed_at=None,
            redemptions=0,
            state="active",
            revoked_at=None,
            reason=None,
        )


@dataclass
class _Idp:
    """The code redemption at the IdP: the person signed in once, just now."""

    auth_time: float = NOW.timestamp() - 20
    calls: list[dict[str, str]] = field(default_factory=list)
    refuse: str | None = None

    async def redeem_code(
        self, code: str, *, verifier: str, redirect_uri: str, nonce: str
    ) -> SignedIn:
        self.calls.append(
            {"code": code, "verifier": verifier, "redirect_uri": redirect_uri, "nonce": nonce}
        )
        if self.refuse:
            raise DelegationError(self.refuse)
        return SignedIn(subject=ANNA, auth_time=self.auth_time, refresh_token=OFFLINE)


@dataclass
class _Rig:
    page: DelegationPage
    store: _Store
    idp: _Idp
    http: httpx.AsyncClient


def _rig(limits: Limits | None = None, catalog: kit.Catalog | None = CATALOG) -> _Rig:
    store = _Store(limits or Limits())
    idp = _Idp()
    page = DelegationPage(
        public_url=PUBLIC,
        authorize_url=AUTHORIZE,
        delegations=store,
        idp=idp,
        states=GrantState.of(KEY),
        catalog=lambda: catalog,
        zone=ZONE,
        clock=NOW.timestamp,
    )
    # A browser sends the origin of the page with the form (Referrer-Policy
    # same-origin); the requests without it are built in the tests below.
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=page.app()),
        base_url=PUBLIC,
        follow_redirects=False,
        headers={"origin": PUBLIC},
    )
    return _Rig(page, store, idp, http)


def _run(body: Any) -> Any:
    return asyncio.run(body)


async def _start(r: _Rig, **form: str) -> httpx.Response:
    return await r.http.post(PATH, data={"action": "grant", **form})


def _query(location: str) -> dict[str, str]:
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(location).query))


async def _back(r: _Rig, started: httpx.Response, **extra: str) -> httpx.Response:
    asked = _query(started.headers["location"])
    params = {"state": asked["state"], "code": "code-1", **extra}
    return await r.http.get(CALLBACK_PATH, params=params)


# -- the card (FL-15, UXA-P08, UXA-S14, E-22) -------------------------------------------


def test_the_card_shows_the_lifetime_in_force_and_never_once() -> None:
    async def body() -> None:
        r = _rig()
        card = await r.http.get(PATH, params={"return_to": "me:delegations:-"})
        assert card.status_code == 200  # noqa: PLR2004
        html = card.text
        assert "Vollmacht für Ihre Abläufe" in html
        # 90 days idle, at most 180 days from today (Sunday 22 Nov 2026).
        assert "mindestens alle 90 Tage nutzen, höchstens bis Freitag, 21. Mai 2027." in html
        assert "Ein Start nach Zeitplan oder durch ein Ereignis zählt dabei nicht." in html
        assert "Vollmacht erteilen" in html and "Abbrechen" in html
        assert "einmalig" not in html.lower()
        # The page asks for no password: that is done once at the IdP.
        assert 'type="password"' not in html
        assert card.headers["cache-control"] == "no-store"
        assert "frame-ancestors 'none'" in card.headers["content-security-policy"]

    _run(body())


def test_card_and_receipt_follow_changed_lifetime_settings_without_code_change() -> None:
    async def body() -> None:
        r = _rig(Limits(idle_days=365, max_days=365))
        card = await r.http.get(PATH)
        assert "mindestens alle 365 Tage nutzen, höchstens bis Montag, 22. November 2027." in (
            card.text
        )
        started = await _start(r, return_to="me:delegations:-")
        back = await _back(r, started)
        assert _query(back.headers["location"])["delegation_until"] == "2027-11-22"
        # The same page in English, from the same settings.
        english = await r.http.get(PATH, headers={"accept-language": "en-GB,en;q=0.8"})
        assert "Delegation for your workflows" in english.text
        assert "at least every 365 days, at most until Monday, 22 November 2027." in english.text
        assert "A start by a schedule or an event does not count." in english.text

    _run(body())


def test_kritis_limits_show_on_the_card() -> None:
    async def body() -> None:
        r = _rig(Limits(idle_days=7, max_days=30, profile="kritis"))
        card = await r.http.get(PATH)
        assert "mindestens alle 7 Tage nutzen, höchstens bis Dienstag, 22. Dezember 2026." in (
            card.text
        )

    _run(body())


# -- one password prompt per grant (RE-69, sicherheit 1.10) ----------------------------


def test_one_password_prompt_per_grant() -> None:
    async def body() -> None:
        r = _rig()
        started = await _start(r, return_to="me:delegations:-", pk_idem="send-7f3a")
        assert started.status_code == 303  # noqa: PLR2004
        location = started.headers["location"]
        assert location.startswith(AUTHORIZE + "?")
        asked = _query(location)
        assert asked["client_id"] == "flow-engine"
        assert asked["response_type"] == "code"
        assert asked["scope"] == "openid offline_access"
        assert (asked["prompt"], asked["max_age"]) == ("login", "300")
        assert asked["redirect_uri"] == PUBLIC + CALLBACK_PATH
        assert asked["code_challenge_method"] == "S256"
        cookie = started.headers["set-cookie"]
        assert cookie.startswith(COOKIE + "=")
        for flag in ("HttpOnly", "Secure", "Path=/", "SameSite=lax"):
            assert flag.lower() in cookie.lower()
        back = await _back(r, started)
        assert back.status_code == 303  # noqa: PLR2004
        # Back at the origin; nothing sends the person to the IdP a second time.
        assert not back.headers["location"].startswith(AUTHORIZE)
        assert len(r.idp.calls) == 1
        call = r.idp.calls[0]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(call["verifier"].encode()).digest())
        assert challenge.rstrip(b"=").decode() == asked["code_challenge"]
        assert (call["nonce"], call["redirect_uri"]) == (asked["nonce"], PUBLIC + CALLBACK_PATH)
        assert r.store.granted == [(ANNA, OFFLINE, r.idp.auth_time)]
        # The pending grant is used up: the same answer of the IdP grants nothing again.
        again = await _back(r, started)
        assert again.status_code == 400  # noqa: PLR2004
        assert len(r.store.granted) == 1

    _run(body())


def test_the_return_carries_the_receipt_date_and_the_deferred_action() -> None:
    async def body() -> None:
        r = _rig()
        started = await _start(r, return_to="flow:form:F-01", pk_idem="send-7f3a")
        back = await _back(r, started)
        location = back.headers["location"]
        assert location.startswith("https://flow.example.org/forms/F-01?")
        assert _query(location) == {
            "delegation": "granted",
            # The receipt date is the end of the delegation: today + max_days.
            "delegation_until": "2027-05-21",
            "pk_idem": "send-7f3a",
        }
        assert COOKIE in back.headers["set-cookie"] and "max-age=0" in (
            back.headers["set-cookie"].lower()
        )

    _run(body())


def test_receipt_date_is_the_expiry_of_the_delegation() -> None:
    async def body() -> None:
        r = _rig(Limits(idle_days=30, max_days=200))
        started = await _start(r)
        # Without a return target the receipt is shown by Flow itself.
        back = await _back(r, started)
        assert back.status_code == 200  # noqa: PLR2004
        until = (NOW + dt.timedelta(days=200)).astimezone(ZONE).date()
        assert until == dt.date(2027, 6, 10)
        assert "Vollmacht erteilt bis Donnerstag, 10. Juni 2027." in back.text

    _run(body())


def test_the_grant_is_audited_with_the_correlation_id_of_the_request() -> None:
    async def body() -> None:
        r = _rig()
        started = await _start(r)
        corr = "0190f0c5-7b1e-7cc0-9b5f-2f3e4d5c6b7a"
        asked = _query(started.headers["location"])
        await r.http.get(
            CALLBACK_PATH,
            params={"state": asked["state"], "code": "c"},
            headers={"x-papaia-correlation-id": corr},
        )
        assert r.store.correlations == [corr]

    _run(body())


# -- return_to: only own paths of the platform hosts (oberflaeche 2.5, OWASP) -----------


FOREIGN = [
    "https://evil.example.net/steal",
    "//evil.example.net/steal",
    "/delegations",
    "me:delegations:-/../../x",
    "me:delegations:-?x=1",
    "me:unknown:-",
    "nobody:delegations:-",
    "studio:app:A-1",  # in the catalog, but stopped
    "flow:form:-",  # the target needs an id
    "flow:form:a/b",
    "flow:form:%2F%2Fevil",
    "me:delegations:-\n",
    "x" * 300,
]


@pytest.mark.parametrize("value", FOREIGN)
def test_a_foreign_return_to_is_discarded(value: str) -> None:
    async def body() -> None:
        r = _rig()
        card = await r.http.get(PATH, params={"return_to": value})
        assert card.status_code == 200  # noqa: PLR2004
        assert "evil" not in card.text
        cancelled = await r.http.post(PATH, data={"action": "cancel", "return_to": value})
        assert "location" not in cancelled.headers
        started = await _start(r, return_to=value)
        back = await _back(r, started)
        # Granted, but no redirect: the receipt stays on the page of Flow.
        assert back.status_code == 200, back.headers  # noqa: PLR2004
        assert "location" not in back.headers
        assert "Vollmacht erteilt bis" in back.text

    _run(body())


def test_without_a_catalog_every_return_to_is_discarded() -> None:
    async def body() -> None:
        r = _rig(catalog=None)
        started = await _start(r, return_to="me:delegations:-")
        back = await _back(r, started)
        assert back.status_code == 200  # noqa: PLR2004
        assert "location" not in back.headers

    _run(body())


def test_cancel_returns_with_303_and_without_receipt() -> None:
    async def body() -> None:
        r = _rig()
        cancelled = await r.http.post(
            PATH, data={"action": "cancel", "return_to": "me:delegations:-", "pk_idem": "p-1"}
        )
        assert cancelled.status_code == 303  # noqa: PLR2004
        # No receipt and no deferred action: the origin keeps its inputs.
        assert cancelled.headers["location"] == "https://me.example.org/delegations"
        # A sign-in the person breaks off at the IdP returns the same way.
        started = await _start(r, return_to="me:delegations:-")
        asked = _query(started.headers["location"])
        broke_off = await r.http.get(
            CALLBACK_PATH, params={"state": asked["state"], "error": "access_denied"}
        )
        assert broke_off.status_code == 303  # noqa: PLR2004
        assert broke_off.headers["location"] == "https://me.example.org/delegations"
        assert r.idp.calls == [] and r.store.granted == []

    _run(body())


# -- the answer of the IdP belongs to this browser and this grant ----------------------


def test_a_callback_without_its_pending_grant_grants_nothing() -> None:
    async def body() -> None:
        r = _rig()
        started = await _start(r)
        state = _query(started.headers["location"])["state"]
        # Another browser (no cookie) brings the answer.
        stranger = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=r.page.app()), base_url=PUBLIC
        )
        alone = await stranger.get(CALLBACK_PATH, params={"state": state, "code": "c"})
        assert alone.status_code == 400  # noqa: PLR2004
        # The right browser with another state.
        other = await r.http.get(CALLBACK_PATH, params={"state": "A" * 43, "code": "c"})
        assert other.status_code == 400  # noqa: PLR2004
        assert r.idp.calls == [] and r.store.granted == []

    _run(body())


def test_a_pending_grant_expires_after_ten_minutes() -> None:
    async def body() -> None:
        r = _rig()
        started = await _start(r)
        r.page.clock = lambda: NOW.timestamp() + delegation_page.STATE_TTL_S + 1
        late = await _back(r, started)
        assert late.status_code == 400  # noqa: PLR2004
        assert r.idp.calls == []

    _run(body())


def test_a_stale_sign_in_grants_nothing() -> None:
    async def body() -> None:
        r = _rig()
        r.idp.auth_time = NOW.timestamp() - FRESH_S - 60
        started = await _start(r, return_to="me:delegations:-")
        back = await _back(r, started)
        assert back.status_code == 400  # noqa: PLR2004
        assert "location" not in back.headers
        assert r.store.granted == []
        # The page offers the grant again, with the same return target.
        assert 'value="me:delegations:-"' in back.text

    _run(body())


def test_a_refused_or_unreachable_idp_grants_nothing() -> None:
    async def body() -> None:
        for reason, status in (("invalid", 400), ("unavailable", 503)):
            r = _rig()
            r.idp.refuse = reason
            back = await _back(r, await _start(r))
            assert back.status_code == status
            assert r.store.granted == []
            assert OFFLINE not in back.text

    _run(body())


# -- inputs at the boundary ------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "data"),
    [
        ("GET", PATH + "?return_to=me:delegations:-&next=https://evil.example.net", None),
        ("GET", PATH + "?return_to=a&return_to=b", None),
        ("GET", PATH + "?pk_idem=" + "x" * 65, None),
        ("GET", PATH + "?pk_idem=a%20b", None),
        ("POST", PATH, {"action": "grant", "extra": "1"}),
        ("POST", PATH, {"action": "steal"}),
        ("POST", PATH, {}),
        ("POST", PATH, {"action": "grant", "return_to": "x" * 5000}),
        ("GET", CALLBACK_PATH + "?state=s&code=c&redirect=x", None),
        ("GET", CALLBACK_PATH + "?code=c", None),
    ],
)
def test_unknown_or_malformed_fields_are_rejected(
    method: str, path: str, data: dict[str, str] | None
) -> None:
    async def body() -> None:
        r = _rig()
        answer = await r.http.request(method, path, data=data)
        assert answer.status_code == 400, answer.text  # noqa: PLR2004
        assert "location" not in answer.headers

    _run(body())


# -- the origin of the form (CSRF of a grant of standing rights; FLOW-107) ----------------


async def _post_from(r: _Rig, headers: dict[str, str | None], **form: str) -> httpx.Response:
    """``POST /delegation`` with exactly these request headers: ``None``
    removes a header the client would send by default (the origin)."""
    request = r.http.build_request("POST", PATH, data={"action": "grant", **form})
    for name, value in headers.items():
        if value is None:
            request.headers.pop(name, None)
        else:
            request.headers[name] = value
    return await r.http.send(request)


def test_a_grant_from_the_public_origin_is_accepted() -> None:
    async def body() -> None:
        r = _rig()
        same = await _post_from(r, {"origin": PUBLIC, "sec-fetch-site": "same-origin"})
        assert same.status_code == 303  # noqa: PLR2004
        assert same.headers["location"].startswith(AUTHORIZE + "?")

    _run(body())


@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "https://evil.example.net",
        # Scheme, host and port each count.
        "http://flow.example.org",
        "https://flow.example.org:8443",
        "https://sub.flow.example.org",
        "https://flow.example.org/",
        "https://FLOW.example.org",
        "https://flow.example.org, https://flow.example.org",
        "",
    ],
)
def test_a_grant_from_any_other_origin_is_refused(origin: str) -> None:
    async def body() -> None:
        r = _rig()
        refused = await _post_from(r, {"origin": origin})
        assert refused.status_code == 403, refused.text  # noqa: PLR2004
        assert "Diese Anfrage kommt nicht von der Erteilungsseite." in refused.text
        assert "location" not in refused.headers
        assert "set-cookie" not in refused.headers

    _run(body())


@pytest.mark.parametrize("site", [None, "same-origin", "same-site", "cross-site", "none"])
def test_a_grant_without_an_origin_is_refused(site: str | None) -> None:
    """No fallback: every browser sends ``Origin`` with a form POST, and the
    page makes it the real one. ``Sec-Fetch-Site`` alone never lets a grant
    through, not even ``same-origin``."""

    async def body() -> None:
        r = _rig()
        refused = await _post_from(r, {"origin": None, "sec-fetch-site": site})
        assert refused.status_code == 403, refused.text  # noqa: PLR2004
        assert "set-cookie" not in refused.headers

    _run(body())


@pytest.mark.parametrize("site", ["same-site", "cross-site", "none", "same-origin, cross-site"])
def test_a_grant_from_the_public_origin_but_another_site_is_refused(site: str) -> None:
    async def body() -> None:
        r = _rig()
        refused = await _post_from(r, {"origin": PUBLIC, "sec-fetch-site": site})
        assert refused.status_code == 403  # noqa: PLR2004

    _run(body())


@pytest.mark.parametrize("name", ["host", "x-forwarded-host", "x-forwarded-proto", "forwarded"])
def test_a_spoofed_host_does_not_change_the_expected_origin(name: str) -> None:
    async def body() -> None:
        r = _rig()
        value = {
            "host": "evil.example.net",
            "x-forwarded-host": "evil.example.net",
            "x-forwarded-proto": "http",
            "forwarded": "host=evil.example.net;proto=https",
        }[name]
        forged = await _post_from(r, {name: value, "origin": "https://evil.example.net"})
        assert forged.status_code == 403  # noqa: PLR2004
        if name == "x-forwarded-proto":
            downgraded = await _post_from(r, {name: value, "origin": "http://flow.example.org"})
            assert downgraded.status_code == 403  # noqa: PLR2004
        # The configured origin still counts, whatever the header says.
        same = await _post_from(r, {name: value, "origin": PUBLIC})
        assert same.status_code == 303  # noqa: PLR2004

    _run(body())


def test_a_cancel_from_another_origin_is_refused_too() -> None:
    async def body() -> None:
        r = _rig()
        refused = await _post_from(
            r, {"origin": "null"}, action="cancel", return_to="me:delegations:-"
        )
        assert refused.status_code == 403  # noqa: PLR2004
        assert "location" not in refused.headers

    _run(body())


def test_a_refusal_names_reason_and_origin_only(caplog: pytest.LogCaptureFixture) -> None:
    async def body() -> None:
        r = _rig()
        request = r.http.build_request(
            "POST", PATH, data={"action": "grant", "pk_idem": "form-body-7f3a"}
        )
        request.headers["origin"] = "null"
        request.headers["cookie"] = "__Host-flow_session=cookie-value-0123"
        refused = await r.http.send(request)
        assert refused.status_code == 403  # noqa: PLR2004
        # A control character in the header is never written into the log.
        tabbed = await _post_from(r, {"origin": "https://evil.example.net\tforged: line"})
        assert tabbed.status_code == 403  # noqa: PLR2004
        long = await _post_from(r, {"origin": "https://" + "a" * 300 + ".example.net"})
        assert long.status_code == 403  # noqa: PLR2004

    with caplog.at_level("INFO", logger="papaia.flow.delegation"):
        _run(body())
    lines = [rec.getMessage() for rec in caplog.records]
    assert lines[:2] == [
        "delegation grant refused: foreign (403), origin 'null'",
        "delegation grant refused: foreign (403), origin 'https://evil.example.net?forged: line'",
    ]
    assert (
        lines[2]
        == "delegation grant refused: foreign (403), origin '" + ("https://" + "a" * 120) + "…'"
    )
    text = "\n".join(lines)
    for secret in ("cookie-value-0123", "form-body-7f3a", "action=grant", "\t"):
        assert secret not in text


REFERRER_POLICY = "same-origin"


def test_the_page_sends_its_origin_with_the_form() -> None:
    """The card is served with ``Referrer-Policy: same-origin``: a browser
    sends the real origin with the same-origin form POST (``no-referrer``
    makes it ``Origin: null``) and nothing to another origin."""

    async def body() -> None:
        r = _rig()
        card = await r.http.get(PATH, params={"return_to": "me:delegations:-"})
        assert card.status_code == 200  # noqa: PLR2004
        assert card.headers.get_list("referrer-policy") == [REFERRER_POLICY]
        # Nothing else makes the browser fall back to an opaque origin: no
        # sandbox, no form-action, no Cross-Origin-* header.
        policy = card.headers["content-security-policy"]
        assert "sandbox" not in policy
        assert "form-action" not in policy
        assert not [n for n in card.headers if n.lower().startswith("cross-origin-")]
        assert '<form method="post" action="/delegation">' in card.text

    _run(body())


def test_every_answer_of_the_grant_flow_keeps_the_policy() -> None:
    async def body() -> None:
        r = _rig()
        answers = [
            await r.http.get(PATH),
            await r.http.get(PATH, params={"unknown": "1"}),
            await _start(r),
            await _post_from(r, {"origin": "null"}),
            await r.http.post(PATH, data={"action": "cancel"}),
            await r.http.post(PATH, data={"action": "cancel", "return_to": "me:delegations:-"}),
        ]
        started = await _start(r)
        answers.append(await _back(r, started))
        r.store.refuse = "fresh_login"
        again = await _start(r)
        card = await _back(r, again)
        assert '<form method="post" action="/delegation">' in card.text
        answers.append(card)
        for answer in answers:
            assert answer.headers.get_list("referrer-policy") == [REFERRER_POLICY], (
                answer.status_code
            )

    _run(body())


def test_the_pending_grant_is_sealed_and_names_no_secret() -> None:
    async def body() -> None:
        r = _rig()
        started = await _start(r, return_to="me:delegations:-")
        value = re.search(rf"{COOKIE}=([^;]+)", started.headers["set-cookie"])
        assert value is not None
        sealed = value.group(1)
        assert "me:delegations" not in sealed
        state = _query(started.headers["location"])["state"]
        assert GrantState.of(KEY).open(sealed, state, now=NOW.timestamp()).return_to == (
            "me:delegations:-"
        )
        # Another key (another installation, a restore) does not open it.
        with pytest.raises(DelegationError):
            GrantState.of(bytes(32)).open(sealed, state, now=NOW.timestamp())

    _run(body())


def test_signed_in_hides_the_renewal_material() -> None:
    assert OFFLINE not in repr(SignedIn(subject=ANNA, auth_time=1.0, refresh_token=OFFLINE))


# -- wiring of flow-control ------------------------------------------------------------


class _Holder:
    """The parts of :class:`RunDelegations` the wiring reads."""

    def __init__(self, sealer: Any) -> None:
        self.sealer = sealer
        self.limits = Limits()


def test_the_page_is_served_only_by_the_holder_of_the_delegation_key() -> None:
    env = {
        "FLOW_DELEGATION_PORT": "8447",
        "FLOW_PUBLIC_URL": PUBLIC + "/",
        "FLOW_OIDC_ISSUER": "https://auth.example.org/realms/papaia",
    }
    assert wiring.delegation_page({}, None, _Idp()) is None
    holder: Any = _Holder(Sealer(KEY))
    page = wiring.delegation_page(env, holder, _Idp())
    assert page is not None
    assert page.authorize_url == AUTHORIZE
    assert page.redirect_uri == PUBLIC + CALLBACK_PATH
    assert page.catalog() is None  # no FLOW_PLATFORM_CATALOG: every return_to is discarded
    # The cookie key is derived, never the delegation key itself.
    assert page.states.key != KEY
    with pytest.raises(ValueError, match="delegation key"):
        wiring.delegation_page(env, _Holder(None), _Idp())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="FLOW_PUBLIC_URL"):
        wiring.delegation_page({"FLOW_DELEGATION_PORT": "8447"}, holder, _Idp())
    with pytest.raises(ValueError, match="https"):
        wiring.delegation_page(env | {"FLOW_PUBLIC_URL": "http://flow.example.org"}, holder, _Idp())
    with pytest.raises(AdapterError):
        wiring.delegation_page(env, holder, object())
