"""Endpoints of the issuer from its discovery document (ADR 0109).

Explicit settings win; the add-on sets both, so it never discovers.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from papaia_flow_services import discovery
from papaia_flow_services.discovery import DiscoveryError

ISSUER = "https://idp.example/realms/ops"
DOC = {
    "issuer": ISSUER,
    "token_endpoint": "https://idp.example/oauth2/token",
    "jwks_uri": "https://idp.example/oauth2/keys",
}


def _transport(doc: Any, seen: list[str], status: int = 200) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(status, json=doc)

    return httpx.MockTransport(handle)


def test_discovery_url_of_the_issuer() -> None:
    assert discovery.discovery_url(ISSUER) == ISSUER + "/.well-known/openid-configuration"
    assert discovery.discovery_url(ISSUER + "/") == ISSUER + "/.well-known/openid-configuration"
    assert discovery.discovery_url(ISSUER, "https://in.example/d") == "https://in.example/d"


def test_discover_reads_token_and_jwks_endpoints() -> None:
    seen: list[str] = []
    with httpx.Client(transport=_transport(DOC, seen)) as http:
        meta = discovery.discover(http, ISSUER)
    assert seen == [ISSUER + "/.well-known/openid-configuration"]
    assert (meta.token_endpoint, meta.jwks_uri) == (DOC["token_endpoint"], DOC["jwks_uri"])


@pytest.mark.parametrize(
    ("doc", "match"),
    [
        ({**DOC, "issuer": "https://evil.example/realms/ops"}, "issuer"),
        ({**DOC, "token_endpoint": "http://idp.example/oauth2/token"}, "https"),
        ({**DOC, "jwks_uri": "ftp://idp.example/keys"}, "jwks_uri"),
        ({k: v for k, v in DOC.items() if k != "jwks_uri"}, "jwks_uri"),
        ({**DOC, "token_endpoint": 7}, "token_endpoint"),
        (["not", "an", "object"], "object"),
    ],
)
def test_a_document_that_does_not_fit_is_refused(doc: Any, match: str) -> None:
    with (
        httpx.Client(transport=_transport(doc, [])) as http,
        pytest.raises(DiscoveryError, match=match),
    ):
        discovery.discover(http, ISSUER)


def test_unreachable_or_failing_issuer_is_refused() -> None:
    with (
        httpx.Client(transport=_transport(DOC, [], status=503)) as http,
        pytest.raises(DiscoveryError, match="503"),
    ):
        discovery.discover(http, ISSUER)

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with (
        httpx.Client(transport=httpx.MockTransport(down)) as http,
        pytest.raises(DiscoveryError, match="ConnectError"),
    ):
        discovery.discover(http, ISSUER)


def test_http_issuer_of_the_dev_realm_may_use_http_endpoints() -> None:
    dev = "http://localhost:58080/realms/flow-dev"
    doc = {
        "issuer": dev,
        "token_endpoint": dev + "/protocol/openid-connect/token",
        "jwks_uri": dev + "/protocol/openid-connect/certs",
    }
    with httpx.Client(transport=_transport(doc, [])) as http:
        assert discovery.discover(http, dev).jwks_uri.endswith("/certs")


def _resolve(env: dict[str, str], doc: Any, seen: list[str], **kw: Any) -> dict[str, str]:
    async def go() -> dict[str, str]:
        async with httpx.AsyncClient(transport=_transport(doc, seen)) as http:
            return await discovery.resolve_endpoints(env, http, **kw)

    return asyncio.run(go())


def test_resolve_fills_missing_endpoints_from_discovery() -> None:
    seen: list[str] = []
    env = {"FLOW_OIDC_ISSUER": ISSUER}
    out = _resolve(env, DOC, seen)
    assert out["FLOW_IDP_TOKEN_URL"] == DOC["token_endpoint"]
    assert out["FLOW_OIDC_JWKS_URL"] == DOC["jwks_uri"]
    assert env == {"FLOW_OIDC_ISSUER": ISSUER}  # not changed in place
    assert len(seen) == 1


def test_explicit_settings_win_and_skip_discovery() -> None:
    # The add-on and the dev stack set both (deploy/papaia-addon, ADR 0074).
    seen: list[str] = []
    env = {
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_IDP_TOKEN_URL": "https://kc/realms/papaia/protocol/openid-connect/token",
        "FLOW_OIDC_JWKS_URL": "https://kc/realms/papaia/protocol/openid-connect/certs",
    }
    assert _resolve(env, DOC, seen) == env
    assert seen == []


def test_one_explicit_setting_wins_the_other_is_discovered() -> None:
    env = {"FLOW_OIDC_ISSUER": ISSUER, "FLOW_OIDC_JWKS_URL": "https://in.example/keys"}
    out = _resolve(env, DOC, [])
    assert out["FLOW_OIDC_JWKS_URL"] == "https://in.example/keys"
    assert out["FLOW_IDP_TOKEN_URL"] == DOC["token_endpoint"]


def test_only_the_named_settings_are_resolved() -> None:
    seen: list[str] = []
    env = {"FLOW_OIDC_ISSUER": ISSUER, "FLOW_OIDC_JWKS_URL": "https://in.example/keys"}
    assert _resolve(env, DOC, seen, names=("FLOW_OIDC_JWKS_URL",)) == env
    assert seen == []


def test_discovery_address_can_be_set() -> None:
    seen: list[str] = []
    env = {"FLOW_OIDC_ISSUER": ISSUER, "FLOW_OIDC_DISCOVERY_URL": "https://in.example/d"}
    _resolve(env, DOC, seen)
    assert seen == ["https://in.example/d"]


def test_without_an_issuer_nothing_is_resolved() -> None:
    seen: list[str] = []
    assert _resolve({}, DOC, seen) == {}
    assert seen == []


def test_failed_discovery_refuses_the_start() -> None:
    with pytest.raises(DiscoveryError):
        _resolve({"FLOW_OIDC_ISSUER": ISSUER}, {**DOC, "issuer": "x"}, [])


def test_console_endpoints_are_resolved_only_when_named() -> None:
    # The console's sign-in needs the authorization and the logout endpoint
    # (FL-12); other processes never ask for them.
    doc = {
        **DOC,
        "authorization_endpoint": "https://idp.example/oauth2/auth",
        "end_session_endpoint": "https://idp.example/oauth2/logout",
    }
    env = {"FLOW_OIDC_ISSUER": ISSUER}
    out = _resolve(env, doc, [], names=discovery.CONSOLE_NAMES)
    assert out["FLOW_CONSOLE_AUTHORIZE_URL"] == doc["authorization_endpoint"]
    assert out["FLOW_CONSOLE_LOGOUT_URL"] == doc["end_session_endpoint"]
    assert "FLOW_CONSOLE_AUTHORIZE_URL" not in _resolve(env, doc, [])


def test_a_missing_logout_endpoint_stays_empty_and_a_bad_one_is_refused() -> None:
    doc = {**DOC, "authorization_endpoint": "https://idp.example/oauth2/auth"}
    out = _resolve({"FLOW_OIDC_ISSUER": ISSUER}, doc, [], names=discovery.CONSOLE_NAMES)
    assert out["FLOW_CONSOLE_LOGOUT_URL"] == ""
    with pytest.raises(DiscoveryError, match="end_session_endpoint"):
        _resolve(
            {"FLOW_OIDC_ISSUER": ISSUER},
            {**doc, "end_session_endpoint": "http://idp.example/logout"},
            [],
            names=discovery.CONSOLE_NAMES,
        )
    with pytest.raises(DiscoveryError, match="authorization_endpoint"):
        _resolve({"FLOW_OIDC_ISSUER": ISSUER}, DOC, [], names=("FLOW_CONSOLE_AUTHORIZE_URL",))
