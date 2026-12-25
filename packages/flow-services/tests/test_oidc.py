"""Bearer token checks of the API (WP9, ADR 0039)."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from papaia_flow_services.oidc import Jwks, OidcVerifier, TokenError

ISSUER = "http://localhost:58080/realms/flow-dev"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _num(n: int) -> str:
    return _b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


def jwk(key: rsa.RSAPrivateKey, kid: str = "k1") -> dict[str, Any]:
    pub = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "use": "sig", "n": _num(pub.n), "e": _num(pub.e)}


def token(
    key: rsa.RSAPrivateKey = KEY,
    kid: str = "k1",
    alg: str = "RS256",
    **claims: Any,
) -> str:
    now = int(time.time())
    body = {
        "iss": ISSUER,
        "aud": ["flow", "account"],
        "sub": "u-1",
        "exp": now + 300,
        "iat": now,
        "typ": "Bearer",
        "preferred_username": "otto.operator",
        "realm_access": {"roles": ["flow-operator", "offline_access"]},
    } | claims
    head = _b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    payload = _b64(json.dumps({k: v for k, v in body.items() if v is not None}).encode())
    sig = key.sign(f"{head}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{payload}.{_b64(sig)}"


def verifier() -> OidcVerifier:
    keys = {"k1": KEY.public_key()}

    async def lookup(kid: str) -> rsa.RSAPublicKey | None:
        return keys.get(kid)

    return OidcVerifier(ISSUER, "flow", lookup)


def test_valid_token_gives_subject_and_flow_roles_only() -> None:
    principal = asyncio.run(verifier().verify(token()))
    assert principal.subject == "u-1"
    assert principal.roles == frozenset({"flow-operator"})
    assert principal.name == "otto.operator"


def test_the_catalog_role_flow_member_carries_the_rights_of_flow_user() -> None:
    # The platform gives persons flow-member to use Flow; the matrix knows
    # flow-user. A member may start a run, nothing more is added.
    principal = asyncio.run(verifier().verify(token(realm_access={"roles": ["flow-member"]})))
    assert principal.roles == frozenset({"flow-member", "flow-user"})
    other = asyncio.run(verifier().verify(token(realm_access={"roles": ["flow-author"]})))
    assert other.roles == frozenset({"flow-author"})


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda: token(iss="http://evil"), "wrong issuer"),
        (lambda: token(aud="account"), "wrong audience"),
        (lambda: token(exp=int(time.time()) - 120), "expired"),
        (lambda: token(nbf=int(time.time()) + 120), "not yet valid"),
        (lambda: token(typ="Refresh"), "not an access token"),
        (lambda: token(sub=""), "no subject"),
        (lambda: token(key=OTHER), "bad signature"),
        (lambda: token(kid="k9"), "unknown key"),
        (lambda: token(alg="HS256"), "algorithm not allowed"),
        (lambda: token().rsplit(".", 1)[0] + ".", "bad signature"),
        (lambda: "a.b", "malformed token"),
        (lambda: "!!.!!.!!", "malformed token"),
        (lambda: "x" * 20000, "malformed token"),
    ],
)
def test_bad_tokens_are_rejected(make: Any, reason: str) -> None:
    with pytest.raises(TokenError, match=reason):
        asyncio.run(verifier().verify(make()))


def test_unsigned_token_is_rejected() -> None:
    head = _b64(json.dumps({"alg": "none", "kid": "k1"}).encode())
    body = _b64(json.dumps({"iss": ISSUER, "aud": "flow", "sub": "x", "exp": 2**40}).encode())
    with pytest.raises(TokenError, match="algorithm"):
        asyncio.run(verifier().verify(f"{head}.{body}."))


def test_jwks_is_fetched_and_refreshed_at_most_once_a_minute() -> None:
    calls: list[int] = []
    served = {"keys": [jwk(KEY), {"kty": "EC", "kid": "ec"}]}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=served)

    now = [0.0]

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            jwks = Jwks(ISSUER + "/protocol/openid-connect/certs", http, clock=lambda: now[0])
            ver = OidcVerifier(ISSUER, "flow", jwks)
            await ver.verify(token())
            await ver.verify(token())
            assert len(calls) == 1
            with pytest.raises(TokenError, match="unknown key"):
                await ver.verify(token(key=OTHER, kid="k2"))
            assert len(calls) == 1  # no refresh within a minute
            now[0] = 61.0
            with pytest.raises(TokenError, match="unknown key"):
                await ver.verify(token(key=OTHER, kid="k2"))
            assert len(calls) == 2
            served["keys"].append(jwk(OTHER, "k2"))
            now[0] = 122.0
            assert (await ver.verify(token(key=OTHER, kid="k2"))).subject == "u-1"
            assert len(calls) == 3

    asyncio.run(go())


def test_person_attribute_and_group_claim_are_read() -> None:
    """SE-12 b: separation uses ``person_id``; groups come from ``kc_groups``."""
    groups: list[Any] = ["/flow/finance", 7, "/flow/ops"]
    principal = asyncio.run(verifier().verify(token(person_id="P-1001", kc_groups=groups)))
    assert principal.person_id == "P-1001"
    assert principal.groups == frozenset({"/flow/finance", "/flow/ops"})
    assert not principal.service


def test_service_account_has_no_person() -> None:
    """A token with ``client_id`` and without ``person_id`` is a service identity."""
    principal = asyncio.run(verifier().verify(token(client_id="flow-deployer-ci")))
    assert principal.service
    assert principal.person_id == ""
    # ADR 0069: person_id is the Keycloak user id, which a service account has
    # too. A token with both is a misconfigured realm and is refused, so a
    # service account never counts as a person.
    with pytest.raises(TokenError, match="both person and service"):
        asyncio.run(verifier().verify(token(client_id="x", person_id="P-1")))


def test_token_without_person_or_client_is_neither() -> None:
    principal = asyncio.run(verifier().verify(token()))
    assert principal.person_id == ""
    assert not principal.service
    assert principal.groups == frozenset()


@pytest.mark.parametrize("bad", ["P 1001", "P-1001\n", 'P-"1"', "x" * 256, "Pérez"])
def test_malformed_person_id_is_refused(bad: str) -> None:
    """ADR 0069: person_id is a stable identifier, never free text."""
    with pytest.raises(TokenError, match="invalid person_id"):
        asyncio.run(verifier().verify(token(person_id=bad)))


# -- audiences of the surfaces (ADR 0183) -------------------------------------


def _surface_verifier() -> OidcVerifier:
    keys = {"k1": KEY.public_key()}

    async def lookup(kid: str) -> rsa.RSAPublicKey | None:
        return keys.get(kid)

    return OidcVerifier(ISSUER, "flow", lookup, surfaces=frozenset({"papaia-flow-use"}))


def test_a_surface_audience_passes_only_a_verifier_that_names_it() -> None:
    raw = token(aud=["papaia-flow-use", "mcp-qdrant"])
    with pytest.raises(TokenError, match="wrong audience"):
        asyncio.run(verifier().verify(raw))
    principal = asyncio.run(_surface_verifier().verify(raw))
    assert principal.audiences == {"papaia-flow-use"}


def test_the_accepted_audiences_of_a_token_are_named() -> None:
    assert asyncio.run(verifier().verify(token())).audiences == {"flow"}
    both = asyncio.run(_surface_verifier().verify(token(aud=["flow", "papaia-flow-use"])))
    assert both.audiences == {"flow", "papaia-flow-use"}
    with pytest.raises(TokenError, match="wrong audience"):
        asyncio.run(_surface_verifier().verify(token(aud="papaia-flow-me")))
