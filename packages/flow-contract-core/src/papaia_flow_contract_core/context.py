"""Context assertion of every downstream call (SE-06, P-03; ADR 0056).

``flow-control`` signs, per provider call, a short statement of who acts for
whom: audience and subject of the bearer token it travels with, the workflow
and release as actor, exactly one scope and the hash of the bearer token
(token binding). It uses the format of the Studio context header, so an
MCP server that already verifies that header can verify Flow by configuring
Flow's issuer and keys:

* header ``X-Papaia-Studio-Context: <compact JWS>``;
* JOSE header ``alg: ES256``, ``kid``, ``typ: papaia-studio-context+jwt``;
* claims ``iss``, ``aud``, ``sub``, ``act = {"sub": "flow:<workflow>@<digest>"}``,
  ``ty_app`` (workflow), ``ty_ver`` (digest), ``ty_tenant``, ``ty_scope``,
  ``ty_tok`` (base64url SHA-256 of the bearer token), ``jti`` (UUIDv4),
  ``iat = nbf``, ``exp - iat <= 60`` (P-03); ``ty_mode = "test"`` for a call
  of a test run (ADR 0180).

The assertion grants nothing; rights come only from the bearer token. The
signing key lives only in ``flow-control`` (SE-39 a). :class:`ContextVerifier`
runs the checks in the normative order and refuses with the first code:
``missing``, ``malformed``, ``signature``, ``issuer``, ``audience``,
``expired``, ``lifetime``, ``replay`` (``jti`` seen within 120 s),
``token_binding``, ``subject``, ``scope``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import (
    decode_dss_signature,
    encode_dss_signature,
)

HEADER = "X-Papaia-Studio-Context"
# A call of a test run of the console (FLO-06, ADR 0180): the assertion says
# ``ty_mode: test`` and the execution id starts with the prefix. A provider
# answers only a reading action under either.
TEST_MODE = "test"
TRIAL_EXECUTION_PREFIX = "trial:"
TYP = "papaia-studio-context+jwt"
ASSERTION_MAX_S = 60  # P-03
REPLAY_S = 120  # P-03: jti block
LEEWAY_S = 10
_COORD = 32
_PRUNE_AT = 10_000


class AssertionRefusedError(ValueError):
    """A context assertion that fails a check; ``code`` names the check."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def token_hash(bearer: str) -> str:
    """``ty_tok``: base64url without padding of SHA-256 over the bearer token."""
    return _b64(hashlib.sha256(bearer.encode("ascii")).digest())


def _int_b64(value: int) -> str:
    return _b64(value.to_bytes(_COORD, "big"))


@dataclass(frozen=True)
class ContextAssertions:
    """Issuer in ``flow-control``: one assertion per call, never stored."""

    key: ec.EllipticCurvePrivateKey
    kid: str
    issuer: str
    tenant: str

    def __post_init__(self) -> None:
        if not isinstance(self.key.curve, ec.SECP256R1):
            raise ValueError("the context assertion is signed with a P-256 key (ES256)")

    def sign_claims(self, claims: Mapping[str, Any], typ: str = TYP) -> str:
        header = {"alg": "ES256", "kid": self.kid, "typ": typ}
        signing_input = (
            _b64(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + _b64(json.dumps(dict(claims), separators=(",", ":")).encode())
        )
        der = self.key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return signing_input + "." + _b64(r.to_bytes(_COORD, "big") + s.to_bytes(_COORD, "big"))

    def issue(  # noqa: PLR0913 - the claims of SE-06
        self,
        *,
        audience: str,
        subject: str,
        workflow: str,
        digest: str,
        scope: str,
        bearer: str,
        until: float | None = None,
        now: float | None = None,
        mode: str | None = None,
    ) -> str:
        """Assertion for one call; ``until`` (end of the lease) shortens it,
        ``mode`` :data:`TEST_MODE` marks a call of a test run."""
        iat = int(time.time() if now is None else now)
        exp = iat + ASSERTION_MAX_S
        if until is not None:
            exp = max(iat + 1, min(exp, int(until)))
        claims: dict[str, Any] = {"ty_mode": mode} if mode is not None else {}
        return self.sign_claims(
            {
                **claims,
                "iss": self.issuer,
                "aud": audience,
                "sub": subject,
                "act": {"sub": f"flow:{workflow}@{digest}"},
                "ty_app": workflow,
                "ty_ver": digest,
                "ty_tenant": self.tenant,
                "ty_scope": scope,
                "ty_tok": token_hash(bearer),
                "jti": str(uuid.uuid4()),
                "iat": iat,
                "nbf": iat,
                "exp": exp,
            }
        )

    def jwks(self) -> dict[str, Any]:
        numbers = self.key.public_key().public_numbers()
        jwk = {
            "kty": "EC",
            "crv": "P-256",
            "x": _int_b64(numbers.x),
            "y": _int_b64(numbers.y),
            "kid": self.kid,
            "use": "sig",
            "alg": "ES256",
        }
        return {"keys": [jwk]}


def is_trial_call(execution: str, claims: Mapping[str, Any] | None = None) -> bool:
    """Whether a call belongs to a test run: its execution id or its verified
    context assertion says so (ADR 0180)."""
    return execution.startswith(TRIAL_EXECUTION_PREFIX) or (
        claims is not None and claims.get("ty_mode") == TEST_MODE
    )


def jwk_thumbprint(jwk: Mapping[str, Any]) -> str:
    """RFC 7638 thumbprint (SHA-256, base64url) of an EC public key; equal
    keys have equal thumbprints whatever their ``kid``."""
    if jwk.get("kty") != "EC":
        raise ValueError("expected an EC key")
    members = {name: jwk[name] for name in ("crv", "kty", "x", "y")}
    canonical = json.dumps(members, sort_keys=True, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(hashlib.sha256(canonical).digest()).rstrip(b"=").decode()


def jwks_keys(jwks: Mapping[str, Any]) -> dict[str, ec.EllipticCurvePublicKey]:
    """P-256 public keys of a JWKS by ``kid``; other keys are ignored."""
    out: dict[str, ec.EllipticCurvePublicKey] = {}
    for jwk in jwks.get("keys", []):
        if jwk.get("kty") != "EC" or jwk.get("crv") != "P-256" or "kid" not in jwk:
            continue
        x = int.from_bytes(_unb64(jwk["x"]), "big")
        y = int.from_bytes(_unb64(jwk["y"]), "big")
        out[str(jwk["kid"])] = ec.EllipticCurvePublicNumbers(x, y, ec.SECP256R1()).public_key()
    return out


@dataclass
class ReplayCache:
    """``jti`` values seen within :data:`REPLAY_S` (P-03)."""

    _seen: dict[str, float] = field(default_factory=dict)

    def first(self, jti: str, now: float) -> bool:
        if len(self._seen) > _PRUNE_AT:
            self._seen = {k: t for k, t in self._seen.items() if now - t < REPLAY_S}
        seen = self._seen.get(jti)
        if seen is not None and now - seen < REPLAY_S:
            return False
        self._seen[jti] = now
        return True


@dataclass
class ContextVerifier:
    """Verifier for a provider or MCP server (the checks of SE-06 in order)."""

    issuer: str
    audience: str
    keys: Mapping[str, ec.EllipticCurvePublicKey]
    replay: ReplayCache = field(default_factory=ReplayCache)

    def _decode(self, assertion: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
        try:
            head, body, signature = assertion.split(".")
            header = json.loads(_unb64(head))
            claims = json.loads(_unb64(body))
            raw = _unb64(signature)
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            raise AssertionRefusedError("malformed") from exc
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise AssertionRefusedError("malformed")
        return header, claims, f"{head}.{body}".encode("ascii"), raw

    def _signature(self, header: dict[str, Any], message: bytes, raw: bytes) -> None:
        key = self.keys.get(str(header.get("kid")))
        if header.get("alg") != "ES256" or key is None or len(raw) != 2 * _COORD:
            raise AssertionRefusedError("signature")
        der = encode_dss_signature(
            int.from_bytes(raw[:_COORD], "big"), int.from_bytes(raw[_COORD:], "big")
        )
        try:
            key.verify(der, message, ec.ECDSA(hashes.SHA256()))
        except InvalidSignature as exc:
            raise AssertionRefusedError("signature") from exc

    def verify(  # noqa: C901, PLR0912 - one branch per normative check
        self,
        assertion: str | None,
        bearer: str,
        *,
        now: float | None = None,
        subject: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        """Claims of a valid assertion; :class:`AssertionRefusedError` otherwise.

        ``subject`` is the ``sub`` of the bearer token, ``scope`` the tool
        being called, when the verifier knows them."""
        if not assertion:
            raise AssertionRefusedError("missing")
        header, claims, message, raw = self._decode(assertion)
        self._signature(header, message, raw)
        if header.get("typ") != TYP:
            raise AssertionRefusedError("malformed")
        if claims.get("iss") != self.issuer:
            raise AssertionRefusedError("issuer")
        if not isinstance(claims.get("aud"), str) or claims["aud"] != self.audience:
            raise AssertionRefusedError("audience")
        t = time.time() if now is None else now
        try:
            exp, nbf, iat = int(claims["exp"]), int(claims["nbf"]), int(claims["iat"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AssertionRefusedError("malformed") from exc
        if exp + LEEWAY_S < t or nbf - LEEWAY_S > t or iat - LEEWAY_S > t:
            raise AssertionRefusedError("expired")
        if exp - iat > ASSERTION_MAX_S:
            raise AssertionRefusedError("lifetime")
        if not self.replay.first(str(claims.get("jti", "")), t):
            raise AssertionRefusedError("replay")
        if claims.get("ty_tok") != token_hash(bearer):
            raise AssertionRefusedError("token_binding")
        if subject is not None and claims.get("sub") != subject:
            raise AssertionRefusedError("subject")
        if scope is not None and claims.get("ty_scope") != scope:
            raise AssertionRefusedError("scope")
        return claims
