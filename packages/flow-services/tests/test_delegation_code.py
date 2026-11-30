"""Redemption of the code of a delegation grant at the IdP (FL-15, sicherheit
1.10, D-09; ADR 0139): code flow with PKCE at ``flow-engine``, client
authentication ``private_key_jwt``, the ID token checked before anything is
kept."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from test_exchange import TOKEN_URL, FakeIdp, _exchange
from test_oidc import ISSUER, OTHER, token

from papaia_flow_services.exchange import ASSERTION_TYPE
from papaia_flow_services.run_delegation import DelegationError

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
OFFLINE = "offline-material-of-anna.0123456789"
REDIRECT = "https://flow.example.org/auth/delegation/callback"
VERIFIER = "v" * 64
NONCE = "n-0123456789abcdef"


def _id_token(**claims: Any) -> str:
    now = int(time.time())
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": "flow-engine",
        "azp": "flow-engine",
        "sub": ANNA,
        "typ": "ID",
        "nonce": NONCE,
        "auth_time": now - 10,
        "iat": now,
        "exp": now + 300,
        "preferred_username": None,
        "realm_access": None,
    }
    key = claims.pop("key", None)
    base.update(claims)
    return token(key, **base) if key is not None else token(**base)


def _answer(idp: FakeIdp, scope: str = "openid offline_access", **claims: Any) -> None:
    idp.answer = (
        200,
        {
            "access_token": token(azp="flow-engine", aud=None, sub=ANNA),
            "id_token": _id_token(**claims),
            "refresh_token": OFFLINE,
            "token_type": "Bearer",
            "scope": scope,
        },
    )


def _redeem(idp: FakeIdp) -> Any:
    return asyncio.run(
        _exchange(idp).redeem_code("code-1", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE)
    )


def test_the_code_is_redeemed_with_pkce_and_private_key_jwt_of_flow_engine() -> None:
    idp = FakeIdp()
    _answer(idp)
    signed_in = _redeem(idp)
    assert signed_in.subject == ANNA
    assert time.time() - signed_in.auth_time < 60  # noqa: PLR2004
    assert signed_in.refresh_token == OFFLINE
    form = idp.requests[-1]
    assert form["grant_type"] == "authorization_code"
    assert (form["code"], form["code_verifier"], form["redirect_uri"]) == (
        "code-1",
        VERIFIER,
        REDIRECT,
    )
    assert (form["client_id"], form["client_assertion_type"]) == ("flow-engine", ASSERTION_TYPE)
    assert "client_assertion" in form
    assert OFFLINE not in repr(signed_in)


@pytest.mark.parametrize(
    "claims",
    [
        {"nonce": "another-nonce"},
        {"nonce": None},
        {"aud": "flow-console", "azp": "flow-console"},
        {"aud": ["flow-engine", "flow"], "azp": "flow"},
        {"iss": "https://elsewhere.example.org/realms/x"},
        {"typ": "Bearer"},
        {"exp": int(time.time()) - 120},
        {"sub": "not an identifier"},
        {"auth_time": None},
        {"key": OTHER},
    ],
)
def test_an_id_token_that_does_not_fit_is_refused(claims: dict[str, Any]) -> None:
    idp = FakeIdp()
    _answer(idp, **claims)
    with pytest.raises(DelegationError) as caught:
        _redeem(idp)
    assert caught.value.reason == "invalid"


def test_a_grant_without_an_offline_session_is_refused() -> None:
    idp = FakeIdp()
    _answer(idp, scope="openid profile")
    with pytest.raises(DelegationError) as caught:
        _redeem(idp)
    assert caught.value.reason == "invalid"


def test_a_refused_code_is_invalid_and_a_failing_idp_unavailable() -> None:
    idp = FakeIdp()
    idp.answer = (400, {"error": "invalid_grant", "error_description": "Code not valid"})
    with pytest.raises(DelegationError) as caught:
        _redeem(idp)
    assert caught.value.reason == "invalid"
    idp.answer = (502, {})
    with pytest.raises(DelegationError) as caught:
        _redeem(idp)
    assert caught.value.reason == "unavailable"


def test_the_code_goes_to_the_token_endpoint_of_the_installation() -> None:
    idp = FakeIdp()
    _answer(idp)
    exchange = _exchange(idp)
    assert exchange.token_url == TOKEN_URL
    asyncio.run(
        exchange.redeem_code("code-1", verifier=VERIFIER, redirect_uri=REDIRECT, nonce=NONCE)
    )
    assert len(idp.requests) == 1
