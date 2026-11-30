"""Context assertion of every downstream call (SE-06, P-03; T-04)."""

from __future__ import annotations

import base64
import hashlib
import json
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract.context import (
    ASSERTION_MAX_S,
    HEADER,
    REPLAY_S,
    TYP,
    AssertionRefusedError,
    ContextAssertions,
    ContextVerifier,
    ReplayCache,
    jwks_keys,
)

ISSUER = "urn:papaia:flow:test"
AUD = "provider-sql"
BEARER = "eyJ.bearer.token"
OTHER_BEARER = "eyJ.other.token"
NOW = 1_800_000_000.0


def _issuer(key: ec.EllipticCurvePrivateKey | None = None) -> ContextAssertions:
    return ContextAssertions(
        key or ec.generate_private_key(ec.SECP256R1()), kid="k1", issuer=ISSUER, tenant="dev"
    )


def _issue(issuer: ContextAssertions, **over: object) -> str:
    args: dict[str, object] = {
        "audience": AUD,
        "subject": "person-1",
        "workflow": "r3",
        "digest": "sha256:abc",
        "scope": "tool:sql/query:read",
        "bearer": BEARER,
        "now": NOW,
    }
    args.update(over)
    return issuer.issue(**args)  # type: ignore[arg-type]


def _verifier(issuer: ContextAssertions, audience: str = AUD) -> ContextVerifier:
    return ContextVerifier(
        issuer=ISSUER, audience=audience, keys=jwks_keys(issuer.jwks()), replay=ReplayCache()
    )


def _code(fn: object) -> str:
    with pytest.raises(AssertionRefusedError) as info:
        fn()  # type: ignore[operator]
    return info.value.code


def _pad(text: str) -> str:
    return text + "=" * (-len(text) % 4)


def _parts(token: str) -> tuple[dict[str, object], dict[str, object], str]:
    head, body, sig = token.split(".")
    pad = _pad
    return (
        json.loads(base64.urlsafe_b64decode(pad(head))),
        json.loads(base64.urlsafe_b64decode(pad(body))),
        sig,
    )


def test_assertion_has_the_format_of_the_studio_header() -> None:
    issuer = _issuer()
    header, claims, _ = _parts(_issue(issuer))
    assert HEADER == "X-Papaia-Studio-Context"
    assert header == {"alg": "ES256", "kid": "k1", "typ": TYP}
    assert claims["iss"] == ISSUER
    assert claims["aud"] == AUD
    assert claims["sub"] == "person-1"
    assert claims["act"] == {"sub": "flow:r3@sha256:abc"}
    assert claims["ty_app"] == "r3"
    assert claims["ty_ver"] == "sha256:abc"
    assert claims["ty_tenant"] == "dev"
    assert claims["ty_scope"] == "tool:sql/query:read"
    digest = hashlib.sha256(BEARER.encode()).digest()
    assert claims["ty_tok"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert uuid.UUID(str(claims["jti"])).version == 4  # noqa: PLR2004
    assert claims["nbf"] == claims["iat"] == int(NOW)
    assert claims["exp"] == int(NOW) + ASSERTION_MAX_S
    assert "roles" not in claims and "groups" not in claims and "name" not in claims


def test_lifetime_never_exceeds_p03_and_ends_with_the_lease() -> None:
    issuer = _issuer()
    _, claims, _ = _parts(_issue(issuer, until=NOW + 20))
    assert claims["exp"] == int(NOW) + 20
    _, claims, _ = _parts(_issue(issuer, until=NOW + 600))
    assert claims["exp"] == int(NOW) + ASSERTION_MAX_S
    assert ASSERTION_MAX_S <= 60  # noqa: PLR2004 - P-03
    assert REPLAY_S == 120  # noqa: PLR2004 - P-03


def test_valid_assertion_is_accepted_once() -> None:
    issuer = _issuer()
    verifier = _verifier(issuer)
    token = _issue(issuer)
    claims = verifier.verify(token, BEARER, now=NOW + 1, scope="tool:sql/query:read")
    assert claims["sub"] == "person-1"
    # T-04: the same assertion again is a replay.
    assert _code(lambda: verifier.verify(token, BEARER, now=NOW + 2)) == "replay"


def test_t04_token_at_the_wrong_target_is_refused() -> None:
    issuer = _issuer()
    token = _issue(issuer)
    assert _code(lambda: _verifier(issuer, "provider-files").verify(token, BEARER, now=NOW)) == (
        "audience"
    )


def test_t04_swapped_assertion_is_refused() -> None:
    """An assertion travelling with another bearer token than the one it was made for."""
    issuer = _issuer()
    token = _issue(issuer)
    assert _code(lambda: _verifier(issuer).verify(token, OTHER_BEARER, now=NOW)) == (
        "token_binding"
    )


def test_replay_window_is_120_s() -> None:
    cache = ReplayCache()
    assert cache.first("a", now=NOW)
    assert not cache.first("a", now=NOW + 119)
    assert cache.first("a", now=NOW + 121)


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda t: "", "missing"),
        (lambda t: "a.b", "malformed"),
        (lambda t: t[:-4] + ("AAAA" if not t.endswith("AAAA") else "BBBB"), "signature"),
    ],
)
def test_broken_assertions(mutate: object, code: str) -> None:
    issuer = _issuer()
    token = mutate(_issue(issuer))  # type: ignore[operator]
    assert _code(lambda: _verifier(issuer).verify(token, BEARER, now=NOW)) == code


def test_checks_in_the_normative_order() -> None:
    issuer = _issuer()
    verifier = _verifier(issuer)
    other_key = _issuer()  # same kid, another key
    assert _code(lambda: verifier.verify(_issue(other_key), BEARER, now=NOW)) == "signature"
    foreign = ContextAssertions(issuer.key, kid="k1", issuer="urn:other", tenant="dev")
    assert _code(lambda: verifier.verify(_issue(foreign), BEARER, now=NOW)) == "issuer"
    assert _code(lambda: verifier.verify(_issue(issuer), BEARER, now=NOW + 61 + 10)) == ("expired")
    assert _code(lambda: verifier.verify(_issue(issuer), BEARER, now=NOW - 30)) == "expired"
    long_lived = issuer.sign_claims(
        {
            "iss": ISSUER,
            "aud": AUD,
            "sub": "p",
            "iat": int(NOW),
            "nbf": int(NOW),
            "exp": int(NOW) + 61,
            "jti": str(uuid.uuid4()),
            "ty_tok": "x",
        }
    )
    assert _code(lambda: verifier.verify(long_lived, BEARER, now=NOW)) == "lifetime"
    assert _code(lambda: verifier.verify(_issue(issuer), BEARER, now=NOW, subject="person-2")) == (
        "subject"
    )
    assert _code(
        lambda: verifier.verify(_issue(issuer), BEARER, now=NOW, scope="tool:sql/exec:write")
    ) == ("scope")


def test_typ_is_checked_so_an_assertion_is_never_a_bearer_token() -> None:
    issuer = _issuer()
    plain = issuer.sign_claims(
        {"iss": ISSUER, "aud": AUD, "sub": "p", "iat": int(NOW), "exp": int(NOW) + 30},
        typ="JWT",
    )
    assert _code(lambda: _verifier(issuer).verify(plain, BEARER, now=NOW)) == "malformed"


def test_jwks_publishes_only_the_public_p256_key() -> None:
    issuer = _issuer()
    keys = issuer.jwks()["keys"]
    assert len(keys) == 1
    assert keys[0]["kty"] == "EC"
    assert keys[0]["crv"] == "P-256"
    assert keys[0]["kid"] == "k1"
    assert "d" not in keys[0]


def test_only_p256_keys_sign() -> None:
    with pytest.raises(ValueError, match="P-256"):
        ContextAssertions(ec.generate_private_key(ec.SECP384R1()), "k", ISSUER, "dev")
