"""Per-step tokens from the IdP (SE-02, SE-03, SE-52, P-01; T-14, T-27; ADR 0056)."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import functools
import json
import time
import urllib.parse
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from test_oidc import ISSUER, KEY, token

from papaia_flow_contract.context import ContextAssertions, ContextVerifier, jwks_keys
from papaia_flow_services.exchange import (
    ACCESS_TOKEN_TYPE,
    ASSERTION_TYPE,
    TOKEN_EXCHANGE,
    ExchangeError,
    IdentityKey,
    KeycloakExchange,
    StepAuth,
    load_identity_keys,
    parse_resources,
    public_thumbprint,
)
from papaia_flow_services.pki_cli import idp_identity


def sync(fn: Callable[..., Coroutine[Any, Any, None]]) -> Callable[..., None]:
    @functools.wraps(fn)
    def run(*args: Any, **kwargs: Any) -> None:
        asyncio.run(fn(*args, **kwargs))

    return run


TOKEN_URL = "http://keycloak:8080/realms/flow-dev/protocol/openid-connect/token"
CLIENT_KEY = ec.generate_private_key(ec.SECP256R1())
SA_KEY = ec.generate_private_key(ec.SECP256R1())


async def _lookup(kid: str) -> rsa.RSAPublicKey | None:
    return KEY.public_key() if kid == "k1" else None


# A token of the engine itself (azp = flow-engine): the only subject it exchanges.
OWN = token(azp="flow-engine", aud=None)


def _claims(jws: str) -> dict[str, Any]:
    body = jws.split(".")[1]
    result: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return result


class FakeIdp:
    """Token endpoint: answers with the token the test sets, records requests."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        self.answer: tuple[int, dict[str, Any]] = (200, {})

    def handler(self, request: httpx.Request) -> httpx.Response:
        form = dict(urllib.parse.parse_qsl(request.content.decode()))
        self.requests.append(form)
        status, body = self.answer
        return httpx.Response(status, json=body)

    def issue(self, **claims: Any) -> None:
        now = int(time.time())
        base: dict[str, Any] = {"aud": "provider-sql", "sub": "u-1", "exp": now + 300, "iat": now}
        base.update(claims)
        self.answer = (200, {"access_token": token(**base), "token_type": "Bearer"})


def from_now(claims: dict[str, Any]) -> dict[str, Any]:
    """The claims with ``exp_in`` turned into ``exp``, counted from the test run.

    Parameters are evaluated once, when the tests are collected. A lifetime
    counted from then shrinks while the suite runs, so a token meant to be too
    long would fit the limit in a slow run and the refusal would not happen.
    """
    claims = dict(claims)
    if "exp_in" in claims:
        claims["exp"] = int(time.time()) + claims.pop("exp_in")
    return claims


def _exchange(idp: FakeIdp) -> KeycloakExchange:
    return KeycloakExchange(
        token_url=TOKEN_URL,
        issuer=ISSUER,
        client_id="flow-engine",
        client_key=CLIENT_KEY,
        kid="flow-engine-1",
        keys=_lookup,
        http=httpx.AsyncClient(transport=httpx.MockTransport(idp.handler)),
        identity_keys={"svc-flow-demo": IdentityKey(SA_KEY, "svc-flow-demo-1")},
    )


@sync
async def test_caller_token_is_exchanged_with_private_key_jwt() -> None:
    idp = FakeIdp()
    idp.issue()
    result = await _exchange(idp).for_caller(OWN, "provider-sql", subject="u-1")
    assert _claims(result.token)["aud"] == "provider-sql"
    assert result.subject == "u-1"
    form = idp.requests[0]
    assert form["grant_type"] == TOKEN_EXCHANGE
    assert form["subject_token"] == OWN
    assert form["subject_token_type"] == ACCESS_TOKEN_TYPE
    assert form["requested_token_type"] == ACCESS_TOKEN_TYPE
    assert form["audience"] == form["scope"] == "provider-sql"
    assert form["client_id"] == "flow-engine"
    assert form["client_assertion_type"] == ASSERTION_TYPE
    assertion = form["client_assertion"]
    head = json.loads(base64.urlsafe_b64decode(assertion.split(".")[0] + "=="))
    assert head["alg"] == "ES256" and head["kid"] == "flow-engine-1"
    claims = _claims(assertion)
    assert claims["iss"] == claims["sub"] == "flow-engine"
    assert claims["aud"] == ISSUER
    assert claims["exp"] - claims["iat"] <= 60  # noqa: PLR2004
    assert "client_secret" not in form


@sync
async def test_the_scope_carries_the_prefix_of_the_platform() -> None:
    idp = FakeIdp()
    idp.issue(aud="mcp-qdrant")
    exchange = dataclasses.replace(_exchange(idp), platform_scopes=True)
    await exchange.for_caller(OWN, "mcp-qdrant", subject="u-1")
    assert (idp.requests[0]["audience"], idp.requests[0]["scope"]) == (
        "mcp-qdrant",
        "aud-mcp-qdrant",
    )
    idp.issue(aud="mcp-qdrant", sub="sa-1", client_id="svc-flow-demo")
    await exchange.for_service("svc-flow-demo", "mcp-qdrant")
    assert idp.requests[1]["scope"] == "aud-mcp-qdrant"


@sync
async def test_service_token_uses_the_client_of_the_service_identity() -> None:
    idp = FakeIdp()
    idp.issue(sub="sa-1", client_id="svc-flow-demo")
    result = await _exchange(idp).for_service("svc-flow-demo", "provider-sql")
    form = idp.requests[0]
    assert form["grant_type"] == "client_credentials"
    assert form["client_id"] == "svc-flow-demo"
    assert form["scope"] == "provider-sql"
    assert _claims(form["client_assertion"])["sub"] == "svc-flow-demo"
    assert result.subject == "sa-1"


@pytest.mark.parametrize(
    ("claims", "reason"),
    [
        ({"aud": ["provider-sql", "provider-files"]}, "refused"),  # SE-02: one audience
        ({"aud": "provider-files"}, "refused"),  # wrong target
        ({"exp_in": 900}, "refused"),  # P-01
        ({"realm_access": {"roles": ["flow-user", "flow-admin"]}}, "refused"),  # T-14
        ({"realm_access": {"roles": ["flow-breakglass"]}}, "refused"),  # T-14
        ({"resource_access": {"realm-management": {"roles": ["manage-users"]}}}, "refused"),
        ({"sub": "u-2"}, "refused"),  # another person
    ],
)
@sync
async def test_unacceptable_tokens_are_refused(claims: dict[str, Any], reason: str) -> None:
    idp = FakeIdp()
    idp.issue(**from_now(claims))
    with pytest.raises(ExchangeError) as info:
        await _exchange(idp).for_caller(OWN, "provider-sql", subject="u-1")
    assert info.value.reason == reason


@pytest.mark.parametrize(
    ("status", "error", "reason"),
    [
        (400, "invalid_scope", "refused"),  # T-27: beyond the subject token
        (403, "access_denied", "refused"),
        (400, "invalid_grant", "reauth"),  # the subject token is no longer valid
        (401, "invalid_token", "reauth"),
        (503, "temporarily_unavailable", "unavailable"),
    ],
)
@sync
async def test_idp_errors(status: int, error: str, reason: str) -> None:
    idp = FakeIdp()
    idp.answer = (status, {"error": error})
    with pytest.raises(ExchangeError) as info:
        await _exchange(idp).for_caller(OWN, "provider-sql", subject="u-1")
    assert info.value.reason == reason


@sync
async def test_unreachable_idp_is_unavailable() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    exchange = _exchange(FakeIdp())
    exchange.http = httpx.AsyncClient(transport=httpx.MockTransport(down))
    with pytest.raises(ExchangeError) as info:
        await exchange.for_service("svc-flow-demo", "provider-sql")
    assert info.value.reason == "unavailable"


def test_resources_are_configured_by_the_installation() -> None:
    assert parse_resources("sql=provider-sql, mail=provider-mail") == {
        "sql": "provider-sql",
        "mail": "provider-mail",
    }
    assert parse_resources("") == {}
    with pytest.raises(ValueError, match="resource"):
        parse_resources("sql")


# -- StepAuth: what a provider receives (SE-93) ----------------------------------------


class Vault:
    def __init__(self, subject: str | None) -> None:
        self.value = subject

    async def subject(self, run_id: int) -> str | None:
        return self.value


def _auth(idp: FakeIdp, vault: Vault | None = None) -> StepAuth:
    return StepAuth(
        resources={"sql": "provider-sql"},
        exchange=_exchange(idp),
        assertions=ContextAssertions(
            ec.generate_private_key(ec.SECP256R1()), "ctx-1", "urn:flow:test", "dev"
        ),
        vault=vault,
    )


REQ: dict[str, Any] = {
    "run_id": 7,
    "workflow": "r3",
    "digest": "sha256:abc",
    "scope": "tool:sql/query:read",
    "until": time.time() + 120,
}


@sync
async def test_provider_that_is_no_oidc_resource_gets_no_token() -> None:
    idp = FakeIdp()
    got = await _auth(idp).for_step(
        provider="files", trust="platform", run_as={"mode": "service", "identity": "x"}, **REQ
    )
    assert (got.token, got.context, got.refused) == (None, None, None)
    assert idp.requests == []


@sync
async def test_service_step_gets_token_and_bound_assertion() -> None:
    idp = FakeIdp()
    idp.issue(sub="sa-1", azp="svc-flow-demo")
    auth = _auth(idp)
    got = await auth.for_step(
        provider="sql",
        trust="platform",
        run_as={"mode": "service", "identity": "svc-flow-demo"},
        **REQ,
    )
    assert got.refused is None and got.token is not None and got.context is not None
    assert auth.assertions is not None
    verifier = ContextVerifier("urn:flow:test", "provider-sql", jwks_keys(auth.assertions.jwks()))
    claims = verifier.verify(got.context, got.token, subject="sa-1", scope="tool:sql/query:read")
    assert claims["act"] == {"sub": "flow:r3@sha256:abc"}


@sync
async def test_caller_step_exchanges_the_subject_token() -> None:
    idp = FakeIdp()
    idp.issue(sub="u-1")
    subject = token(sub="u-1", azp="flow-engine")
    got = await _auth(idp, Vault(subject)).for_step(
        provider="sql", trust="operator", run_as={"mode": "caller"}, **REQ
    )
    assert got.refused is None
    assert idp.requests[0]["subject_token"] == subject


@sync
async def test_caller_without_subject_token_needs_reauth() -> None:
    got = await _auth(FakeIdp(), Vault(None)).for_step(
        provider="sql", trust="operator", run_as={"mode": "caller"}, **REQ
    )
    assert got.refused == "reauth"


@sync
async def test_person_token_never_goes_to_an_external_provider() -> None:
    idp = FakeIdp()
    got = await _auth(idp, Vault(token())).for_step(
        provider="sql", trust="external", run_as={"mode": "caller"}, **REQ
    )
    assert got.refused == "identity"
    assert idp.requests == []


@sync
async def test_without_exchange_or_signing_key_nothing_is_sent() -> None:
    """Fail closed: an OIDC resource never gets a call without its token."""
    auth = StepAuth(resources={"sql": "provider-sql"}, exchange=None, assertions=None, vault=None)
    got = await auth.for_step(
        provider="sql", trust="platform", run_as={"mode": "service", "identity": "s"}, **REQ
    )
    assert got.refused == "token"


@sync
async def test_refused_exchange_refuses_the_step() -> None:
    idp = FakeIdp()
    idp.answer = (400, {"error": "invalid_scope"})
    got = await _auth(idp).for_step(
        provider="sql", trust="platform", run_as={"mode": "service", "identity": "s"}, **REQ
    )
    assert got.refused == "token"


# --- own key per service identity (ADR 0057) ---------------------------------


def _with_identity(idp: FakeIdp, key: ec.EllipticCurvePrivateKey) -> KeycloakExchange:
    exchange = _exchange(idp)
    exchange.identity_keys = {"svc-flow-demo": IdentityKey(key, "svc-flow-demo-k")}
    return exchange


@sync
async def test_service_identity_signs_with_its_own_key() -> None:
    idp = FakeIdp()
    idp.issue(sub="sa-1", client_id="svc-flow-demo")
    own = ec.generate_private_key(ec.SECP256R1())
    await _with_identity(idp, own).for_service("svc-flow-demo", "provider-sql")
    assertion = idp.requests[0]["client_assertion"]
    head = json.loads(base64.urlsafe_b64decode(assertion.split(".")[0] + "=="))
    assert head["kid"] == "svc-flow-demo-k"
    jwk = ContextAssertions(own, "svc-flow-demo-k", "", "").jwks()
    public = jwks_keys(jwk)["svc-flow-demo-k"]
    signing_input, signature = assertion.rsplit(".", 1)
    raw = base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, signing_input.encode(), ec.ECDSA(hashes.SHA256()))


@sync
async def test_service_identity_without_own_key_gets_no_token() -> None:
    idp = FakeIdp()
    idp.issue(sub="sa-1")
    with pytest.raises(ExchangeError) as info:
        await _exchange(idp).for_service("svc-flow-other", "provider-sql")
    assert info.value.reason == "refused"
    assert idp.requests == []  # nothing reached the IdP, no shared fallback key


@sync
async def test_flow_client_is_not_a_service_identity() -> None:
    idp = FakeIdp()
    for client in ("flow-engine", "flow"):
        with pytest.raises(ExchangeError):
            await _exchange(idp).for_service(client, "provider-sql")
    assert idp.requests == []


# --- separation of flow and flow-engine (ISB-P01, MN-07, RE-57) ------------------


@pytest.mark.parametrize(
    "client",
    ["papaia-studio-gateway", "assist-gate", "papaia-me", "papaia-manager", "flow-console"],
)
@sync
async def test_a_token_exchanged_for_flow_is_not_exchanged_again(client: str) -> None:
    """MN-07: a token another module exchanged for the audience ``flow`` (or the
    console's sign-in token) never becomes the subject of a step exchange; Flow
    refuses it before the IdP is asked, and the IdP would refuse it as well."""
    idp = FakeIdp()
    idp.issue()
    foreign = token(azp=client, aud="flow")
    with pytest.raises(ExchangeError) as info:
        await _exchange(idp).for_caller(foreign, "provider-sql", subject="u-1")
    assert info.value.reason == "refused"
    assert "MN-07" in str(info.value)
    assert idp.requests == []


@sync
async def test_a_client_of_flow_is_never_the_target_of_a_step() -> None:
    idp = FakeIdp()
    for target in ("flow-engine", "flow-console", "flow-cli"):
        with pytest.raises(ExchangeError):
            await _exchange(idp).for_caller(OWN, target, subject="u-1")
        with pytest.raises(ExchangeError):
            await _exchange(idp).for_service("svc-flow-demo", target)
    assert idp.requests == []


@pytest.mark.parametrize("subject", ["opaque", "a.b.c", token(azp=None)])
@sync
async def test_a_subject_token_without_the_engine_as_its_client_is_refused(subject: str) -> None:
    idp = FakeIdp()
    with pytest.raises(ExchangeError):
        await _exchange(idp).for_caller(subject, "provider-sql", subject="u-1")
    assert idp.requests == []


def test_identity_keys_are_loaded_and_shared_keys_refused(tmp_path: Path) -> None:
    assert idp_identity(tmp_path, "svc-flow-a")
    assert idp_identity(tmp_path, "svc-flow-b")
    assert not idp_identity(tmp_path, "svc-flow-a")  # kept
    found = load_identity_keys(tmp_path)
    assert set(found) == {"svc-flow-a", "svc-flow-b"}
    assert public_thumbprint(found["svc-flow-a"].key) != public_thumbprint(found["svc-flow-b"].key)
    assert found["svc-flow-a"].kid.startswith("svc-flow-a-")
    assert (tmp_path / "svc-flow-a.pem").stat().st_mode & 0o777 == 0o600
    jwks = json.loads((tmp_path / "svc-flow-a-jwks.json").read_text())
    assert "d" not in jwks["keys"][0]
    # A copied key file is a shared credential.
    (tmp_path / "svc-flow-c.pem").write_bytes((tmp_path / "svc-flow-a.pem").read_bytes())
    (tmp_path / "svc-flow-c-jwks.json").write_text(json.dumps(jwks))
    with pytest.raises(ValueError, match="share a key"):
        load_identity_keys(tmp_path)


def test_identity_names_are_restricted(tmp_path: Path) -> None:
    for bad in ("../x", "Upper", "", "a/b"):
        with pytest.raises(ValueError, match="identity"):
            idp_identity(tmp_path, bad)
