"""Claims of the identity provider read through a mapping (ADR 0109).

The golden tables below were recorded from the verifier and the
administration predicate before the mapping existed. With the default
mapping every case must give the same outcome: the same principal, or a
refusal.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from papaia_flow_services import exchange
from papaia_flow_services.oidc import ClaimMapping, Jwks, OidcVerifier, TokenError

ISSUER = "http://localhost:58080/realms/flow-dev"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _now() -> int:
    """The time a token is made at: a module constant would expire the
    tokens once the suite runs longer than their lifetime."""
    return int(time.time())


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token(alg: str = "RS256", drop: tuple[str, ...] = (), **claims: Any) -> str:
    body = {
        "iss": ISSUER,
        "aud": ["flow", "account"],
        "sub": "u-1",
        "exp": _now() + 300,
        "iat": _now(),
        "typ": "Bearer",
        "preferred_username": "otto.operator",
        "realm_access": {"roles": ["flow-operator", "offline_access"]},
    } | claims
    body = {k: v for k, v in body.items() if k not in drop}
    head = _b64(json.dumps({"alg": alg, "kid": "k1", "typ": "JWT"}).encode())
    payload = _b64(json.dumps(body).encode())
    signed = f"{head}.{payload}".encode()
    if alg.startswith("PS"):
        sig = KEY.sign(
            signed,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            hashes.SHA256(),
        )
    else:
        sig = KEY.sign(signed, padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{payload}.{_b64(sig)}"


# name -> token; outcome: (subject, roles, name, person_id, groups, service, scopes) or None
REJECTED = None
Outcome = tuple[str, tuple[str, ...], str, str, tuple[str, ...], bool, tuple[str, ...]] | None
GOLDEN_TOKENS: list[tuple[str, Callable[[], str], Outcome]] = [
    ("plain", _token, ("u-1", ("flow-operator",), "otto.operator", "", (), False, ())),
    (
        "mixed roles",
        lambda: _token(realm_access={"roles": ["flow-admin", 5, "x", "flow-reviewer"]}),
        ("u-1", ("flow-admin", "flow-reviewer"), "otto.operator", "", (), False, ()),
    ),
    (
        "roles as a string",
        lambda: _token(realm_access={"roles": "flow-admin"}),
        ("u-1", (), "otto.operator", "", (), False, ()),
    ),
    (
        "no realm access",
        lambda: _token(drop=("realm_access",)),
        ("u-1", (), "otto.operator", "", (), False, ()),
    ),
    (
        "person and groups",
        lambda: _token(person_id="P-1", kc_groups=["/flow/a", 7, "/flow/b"]),
        ("u-1", ("flow-operator",), "otto.operator", "P-1", ("/flow/a", "/flow/b"), False, ()),
    ),
    (
        "groups as a string",
        lambda: _token(kc_groups="/flow/a"),
        ("u-1", ("flow-operator",), "otto.operator", "", (), False, ()),
    ),
    (
        "person as a number",
        lambda: _token(person_id=1001),
        ("u-1", ("flow-operator",), "otto.operator", "", (), False, ()),
    ),
    ("person with a space", lambda: _token(person_id="P 1"), REJECTED),
    ("person and service", lambda: _token(person_id="P-1", client_id="ci"), REJECTED),
    (
        "service",
        lambda: _token(client_id="flow-deployer-ci", scope="flow:a flow:b"),
        ("u-1", ("flow-operator",), "otto.operator", "", (), True, ("flow:a", "flow:b")),
    ),
    (
        "no username",
        lambda: _token(drop=("preferred_username",)),
        ("u-1", ("flow-operator",), "", "", (), False, ()),
    ),
    (
        "audience as a string",
        lambda: _token(aud="flow"),
        ("u-1", ("flow-operator",), "otto.operator", "", (), False, ()),
    ),
    ("other audience", lambda: _token(aud="account"), REJECTED),
    ("other issuer", lambda: _token(iss="http://evil"), REJECTED),
    ("expired", lambda: _token(exp=_now() - 120), REJECTED),
    ("refresh token", lambda: _token(typ="Refresh"), REJECTED),
    ("no subject", lambda: _token(drop=("sub",)), REJECTED),
    ("algorithm none", lambda: _token().rsplit(".", 2)[0] + ".x.", REJECTED),
    ("header HS256", lambda: _token(alg="HS256"), REJECTED),
    ("header RS384", lambda: _token(alg="RS384"), REJECTED),
    ("header PS256", lambda: _token(alg="PS256"), REJECTED),
    ("header none", lambda: _token(alg="none"), REJECTED),
]


def _verifier() -> OidcVerifier:
    async def lookup(kid: str) -> rsa.RSAPublicKey | None:
        return KEY.public_key() if kid == "k1" else None

    return OidcVerifier(ISSUER, "flow", lookup)


def _outcome(raw: str) -> Outcome:
    try:
        p = asyncio.run(_verifier().verify(raw))
    except Exception:  # noqa: BLE001 - any refusal counts as a refusal
        return REJECTED
    return (
        p.subject,
        tuple(sorted(p.roles)),
        p.name,
        p.person_id,
        tuple(sorted(p.groups)),
        p.service,
        tuple(sorted(s for s in p.scopes if s)),
    )


@pytest.mark.parametrize(
    ("name", "make", "expected"), GOLDEN_TOKENS, ids=[c[0] for c in GOLDEN_TOKENS]
)
def test_default_mapping_verifies_as_before(
    name: str, make: Callable[[], str], expected: Outcome
) -> None:
    assert _outcome(make()) == expected, name


GOLDEN_ADMIN: list[tuple[str, dict[str, Any], bool]] = [
    ("operator", {"realm_access": {"roles": ["flow-operator"]}}, False),
    ("flow-admin", {"realm_access": {"roles": ["flow-admin"]}}, True),
    ("break-glass", {"realm_access": {"roles": ["flow-breakglass"]}}, True),
    ("platform admin", {"realm_access": {"roles": ["papaia-admin"]}}, True),
    ("admin", {"realm_access": {"roles": ["admin"]}}, True),
    ("realm access not an object", {"realm_access": ["flow-admin"]}, False),
    ("realm management role", {"resource_access": {"realm-management": {"roles": ["x"]}}}, True),
    ("realm management empty", {"resource_access": {"realm-management": {}}}, False),
    ("other client role", {"resource_access": {"account": {"roles": ["admin"]}}}, False),
    ("resource access not an object", {"resource_access": "realm-management"}, False),
    ("nothing", {}, False),
]


@pytest.mark.parametrize(
    ("name", "claims", "expected"), GOLDEN_ADMIN, ids=[c[0] for c in GOLDEN_ADMIN]
)
def test_default_administration_predicate_as_before(
    name: str, claims: dict[str, Any], expected: bool
) -> None:
    assert exchange._forbidden(claims) is expected, name


# -- the mapping beyond the defaults -------------------------------------------------------


def test_default_mapping_from_an_empty_environment() -> None:
    assert ClaimMapping.from_env({}) == ClaimMapping()
    assert ClaimMapping.from_env({"FLOW_OIDC_ROLES_CLAIM": ""}) == ClaimMapping()
    assert ClaimMapping().algorithms == frozenset({"RS256"})


def test_mapping_from_the_environment() -> None:
    mapping = ClaimMapping.from_env(
        {
            "FLOW_OIDC_ROLES_CLAIM": "resource_access.flow.roles",
            "FLOW_OIDC_GROUPS_CLAIM": "groups",
            "FLOW_OIDC_PERSON_CLAIM": "employee_id",
            "FLOW_OIDC_ALGORITHMS": "ES256, PS256",
        }
    )
    assert mapping.roles == "resource_access.flow.roles"
    assert mapping.groups == "groups"
    assert mapping.person == "employee_id"
    assert mapping.algorithms == frozenset({"ES256", "PS256"})


@pytest.mark.parametrize(
    "algorithms", ["none", "HS256", "RS256,HS512", "hs384", "XY1", " , ", "RS256,None"]
)
def test_symmetric_unknown_or_no_algorithm_refuses_the_start(algorithms: str) -> None:
    with pytest.raises(ValueError, match="FLOW_OIDC_ALGORITHMS"):
        ClaimMapping.from_env({"FLOW_OIDC_ALGORITHMS": algorithms})


@pytest.mark.parametrize("path", ["", ".", "a..b", "a.", " roles"])
def test_malformed_claim_path_refuses_the_start(path: str) -> None:
    with pytest.raises(ValueError, match="FLOW_OIDC_ROLES_CLAIM"):
        ClaimMapping.from_env({"FLOW_OIDC_ROLES_CLAIM": path or "."})


def test_mapped_claims_are_read() -> None:
    mapping = ClaimMapping(
        roles="resource_access.flow.roles", groups="groups", person="employee_id"
    )

    async def lookup(kid: str) -> rsa.RSAPublicKey | None:
        return KEY.public_key()

    raw = _token(
        drop=("realm_access",),
        resource_access={"flow": {"roles": ["flow-operator", "other"]}},
        groups=["/ops"],
        employee_id="E-7",
        person_id="P-ignored",
    )
    p = asyncio.run(OidcVerifier(ISSUER, "flow", lookup, mapping=mapping).verify(raw))
    assert p.roles == frozenset({"flow-operator"})
    assert p.groups == frozenset({"/ops"})
    assert p.person_id == "E-7"


def test_administration_predicate_reads_the_mapped_roles() -> None:
    mapping = ClaimMapping(roles="roles")
    assert mapping.administrative({"roles": ["flow-admin"]})
    assert not mapping.administrative({"realm_access": {"roles": ["flow-admin"]}})
    # The administration client of the IdP stays an administration role.
    assert mapping.administrative({"resource_access": {"realm-management": {"roles": ["x"]}}})


EC_KEY = ec.generate_private_key(ec.SECP256R1())
EC384_KEY = ec.generate_private_key(ec.SECP384R1())
ED_KEY = Ed25519PrivateKey.generate()


def _signed(alg: str, key: Any, kid: str = "k") -> str:
    head = _b64(json.dumps({"alg": alg, "kid": kid}).encode())
    body = {"iss": ISSUER, "aud": "flow", "sub": "u-2", "exp": _now() + 300}
    payload = _b64(json.dumps(body).encode())
    data = f"{head}.{payload}".encode()
    if alg in {"ES256", "ES384"}:
        h = hashes.SHA256() if alg == "ES256" else hashes.SHA384()
        r, s = decode_dss_signature(key.sign(data, ec.ECDSA(h)))
        size = (key.curve.key_size + 7) // 8
        sig = r.to_bytes(size, "big") + s.to_bytes(size, "big")
    elif alg == "EdDSA":
        sig = key.sign(data)
    elif alg.startswith("PS"):
        h = hashes.SHA256() if alg == "PS256" else hashes.SHA384()
        sig = key.sign(data, padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size), h)
    else:
        sig = key.sign(data, padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{payload}.{_b64(sig)}"


def _with(key: Any, algorithms: set[str]) -> OidcVerifier:
    async def lookup(kid: str) -> Any:
        return key.public_key()

    return OidcVerifier(
        ISSUER, "flow", lookup, mapping=ClaimMapping(algorithms=frozenset(algorithms))
    )


@pytest.mark.parametrize(
    ("alg", "key"),
    [("ES256", EC_KEY), ("ES384", EC384_KEY), ("EdDSA", ED_KEY), ("PS256", KEY), ("PS384", KEY)],
)
def test_allowed_asymmetric_algorithms_verify(alg: str, key: Any) -> None:
    assert asyncio.run(_with(key, {alg}).verify(_signed(alg, key))).subject == "u-2"
    # Not allowed by the installation: refused.
    with pytest.raises(TokenError, match="algorithm not allowed"):
        asyncio.run(_with(key, {"RS256"}).verify(_signed(alg, key)))


@pytest.mark.parametrize(
    ("alg", "key", "served"),
    [
        ("ES256", EC_KEY, KEY),  # RSA key for an EC algorithm
        ("ES256", EC384_KEY, EC384_KEY),  # wrong curve
        ("RS256", KEY, EC_KEY),
        ("EdDSA", ED_KEY, EC_KEY),
    ],
)
def test_a_key_that_does_not_fit_the_algorithm_is_refused(alg: str, key: Any, served: Any) -> None:
    with pytest.raises(TokenError):
        asyncio.run(_with(served, {alg}).verify(_signed(alg, key)))


def test_a_signature_of_another_key_is_refused() -> None:
    other = ec.generate_private_key(ec.SECP256R1())
    with pytest.raises(TokenError, match="bad signature"):
        asyncio.run(_with(EC_KEY, {"ES256"}).verify(_signed("ES256", other)))
    with pytest.raises(TokenError, match="bad signature"):
        asyncio.run(_with(ED_KEY, {"EdDSA"}).verify(_signed("EdDSA", Ed25519PrivateKey.generate())))


def test_jwks_serves_ec_and_okp_keys_and_skips_malformed_ones() -> None:
    def num(n: int, size: int) -> str:
        return _b64(n.to_bytes(size, "big"))

    pub = EC_KEY.public_key().public_numbers()
    raw = ED_KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    served = {
        "keys": [
            {"kty": "EC", "crv": "P-256", "kid": "e", "x": num(pub.x, 32), "y": num(pub.y, 32)},
            {"kty": "OKP", "crv": "Ed25519", "kid": "o", "x": _b64(raw)},
            {"kty": "EC", "kid": "broken"},
            {"kty": "EC", "crv": "P-521", "kid": "p521", "x": "AA", "y": "AA"},
            {"kty": "oct", "kid": "secret", "k": "c2VjcmV0"},
            {"kty": "OKP", "crv": "Ed25519", "kid": "enc", "use": "enc", "x": _b64(raw)},
        ]
    }

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=served)

    async def go() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            jwks = Jwks("https://idp/keys", http)
            assert isinstance(await jwks("e"), ec.EllipticCurvePublicKey)
            assert await jwks("o") is not None
            for kid in ("broken", "p521", "secret", "enc"):
                assert await jwks(kid) is None

    asyncio.run(go())


def test_the_wiring_reads_the_mapping_from_its_settings(tmp_path: Path) -> None:
    from papaia_flow_services import wiring  # noqa: PLC0415

    pem = tmp_path / "idp-client.pem"
    pem.write_bytes(EC_KEY.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    env = {
        "FLOW_IDP_TOKEN_URL": "https://idp/token",
        "FLOW_IDP_CLIENT_KEY": str(pem),
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_OIDC_JWKS_URL": "https://idp/keys",
    }
    auth = wiring.step_auth(env, None)
    assert isinstance(auth.exchange, exchange.KeycloakExchange)
    assert auth.exchange.mapping == ClaimMapping()
    auth = wiring.step_auth(env | {"FLOW_OIDC_ROLES_CLAIM": "roles"}, None)
    assert isinstance(auth.exchange, exchange.KeycloakExchange)
    assert auth.exchange.mapping.roles == "roles"
    with pytest.raises(ValueError, match="FLOW_OIDC_ALGORITHMS"):
        wiring.step_auth(env | {"FLOW_OIDC_ALGORITHMS": "HS256"}, None)
