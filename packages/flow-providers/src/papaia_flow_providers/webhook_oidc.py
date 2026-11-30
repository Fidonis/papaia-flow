"""Profile ``oidc`` of the webhook receiver (SE-40, ADR 0090).

A sender proves itself with ``Authorization: Bearer <JWT>``, signed by an
issuer the hook names. papaia Studio's gateway sends its egress deliveries
this way (ES256, ``kid``, keys at ``/.well-known/jwks.json``).

Per hook: ``issuer``, ``audience``, the keys (``jwks_url`` or an inline
``jwks``) and the binding of the subject (SE-40: issuer, ``aud`` and ``sub``
per hook). ``subjects`` lists accepted ``sub`` values; ``actors`` lists
accepted ``act.sub`` values (RFC 8693 actor, e.g. ``app:<app>@<release>``,
or ``app:<app>@*`` for every release of one app). At least one of them is
set, so a token of the right issuer and audience alone is not enough.

Checks, all with one answer (401, nothing about which check failed):

* compact JWS, at most 8 KiB, ``alg`` ES256 or RS256 only (never ``none``
  or HS*), ``kid`` of a key of the hook, signature;
* ``iss`` and ``aud`` exact; ``exp``, ``nbf`` and ``iat`` present, the token
  valid now within ``leeway_s`` (default 30 s, at most 60 s), a lifetime of
  at most 300 s (P-17);
* ``jti`` present (the event id: Flow's duplicate window removes replays);
* the subject binding;
* a body in Studio's envelope (``app_id``, ``release_id``) must name the app
  and release of the token (``ty_app``, ``ty_ver``).

Keys from ``jwks_url`` are fetched over HTTPS only, through ``flow-egress``
(``HTTPS_PROXY``), without redirects, at most 64 KiB, kept 300 s; a ``kid``
not yet known triggers one new fetch at most every 30 s.
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

TOKEN_MAX_CHARS = 8192
LIFETIME_MAX_S = 300  # P-17
LEEWAY_DEFAULT_S = 30
LEEWAY_MAX_S = 60
JWKS_MAX_BYTES = 64 * 1024
JWKS_KEEP_S = 300
JWKS_REFETCH_S = 30
RSA_MIN_BITS = 2048
_COORD = 32
ALGORITHMS = ("ES256", "RS256")
PublicKey = ec.EllipticCurvePublicKey | rsa.RSAPublicKey
Fetch = Callable[[str], Awaitable[Mapping[str, Any]]]


class TokenRefusedError(ValueError):
    """Any problem with a bearer token; ``reason`` is for logs only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _int(text: Any) -> int:
    if not isinstance(text, str):
        raise ValueError("expected base64url")
    return int.from_bytes(_unb64(text), "big")


def jwks_keys(jwks: Mapping[str, Any]) -> dict[str, tuple[str, PublicKey]]:
    """``kid -> (alg, key)`` of the P-256 and RSA (>= 2048 bit) signing keys
    of a JWKS; keys of other types or uses are left out."""
    out: dict[str, tuple[str, PublicKey]] = {}
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise ValueError("a JWKS has a list 'keys'")
    for jwk in keys:
        if not isinstance(jwk, dict) or not isinstance(jwk.get("kid"), str):
            continue
        if jwk.get("use", "sig") != "sig":
            continue
        key: PublicKey
        if jwk.get("kty") == "EC" and jwk.get("crv") == "P-256":
            alg = "ES256"
            key = ec.EllipticCurvePublicNumbers(
                _int(jwk.get("x")), _int(jwk.get("y")), ec.SECP256R1()
            ).public_key()
        elif jwk.get("kty") == "RSA":
            alg = "RS256"
            key = rsa.RSAPublicNumbers(_int(jwk.get("e")), _int(jwk.get("n"))).public_key()
            if key.key_size < RSA_MIN_BITS:
                continue
        else:
            continue
        if jwk.get("alg", alg) != alg:
            continue
        out[jwk["kid"]] = (alg, key)
    return out


@dataclass
class JwksCache:
    """Keys of ``jwks_url`` per URL, fetched through the egress proxy."""

    fetch: Fetch
    clock: Callable[[], float] = time.time
    _keys: dict[str, tuple[float, dict[str, tuple[str, PublicKey]]]] = field(default_factory=dict)
    _tried: dict[str, float] = field(default_factory=dict)

    async def key(self, url: str, kid: str) -> tuple[str, PublicKey] | None:
        now = self.clock()
        cached = self._keys.get(url)
        if cached is not None and now - cached[0] < JWKS_KEEP_S and kid in cached[1]:
            return cached[1][kid]
        fresh = cached is None or now - cached[0] >= JWKS_KEEP_S
        if not fresh and now - self._tried.get(url, -1e18) < JWKS_REFETCH_S:
            return None
        self._tried[url] = now
        try:
            keys = jwks_keys(await self.fetch(url))
        except (httpx.HTTPError, ValueError, TypeError, OSError):
            # Keep the last keys; a fresh fetch is tried after JWKS_REFETCH_S.
            return cached[1].get(kid) if cached is not None else None
        self._keys[url] = (now, keys)
        return keys.get(kid)


def http_fetch(client: httpx.AsyncClient) -> Fetch:
    """HTTPS GET of a JWKS without redirects, bounded in size."""

    async def fetch(url: str) -> Mapping[str, Any]:
        if not url.startswith("https://"):
            raise ValueError("jwks_url must be https")
        async with client.stream(
            "GET", url, follow_redirects=False, timeout=5.0, headers={"accept": "application/json"}
        ) as resp:
            if resp.status_code != 200:  # noqa: PLR2004
                raise ValueError(f"jwks answered {resp.status_code}")
            body = b""
            async for chunk in resp.aiter_bytes():
                body += chunk
                if len(body) > JWKS_MAX_BYTES:
                    raise ValueError("jwks too large")
        value = json.loads(body)
        if not isinstance(value, dict):
            raise ValueError("jwks is no object")
        return value

    return fetch


@dataclass(frozen=True)
class OidcPolicy:
    issuer: str
    audience: str
    jwks_url: str = ""
    keys: tuple[tuple[str, str, PublicKey], ...] = ()
    subjects: tuple[str, ...] = ()
    actors: tuple[str, ...] = ()
    leeway_s: int = LEEWAY_DEFAULT_S

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> OidcPolicy:
        issuer, audience = config.get("issuer"), config.get("audience")
        if not isinstance(issuer, str) or not issuer.startswith("https://"):
            raise ValueError("oidc profile needs an https issuer")
        if not isinstance(audience, str) or not audience:
            raise ValueError("oidc profile needs the expected audience")
        url = config.get("jwks_url", "")
        inline = config.get("jwks")
        if bool(url) == (inline is not None):
            raise ValueError("oidc profile needs exactly one of jwks_url and jwks")
        if url and (not isinstance(url, str) or not url.startswith("https://")):
            raise ValueError("jwks_url must be https")
        keys: tuple[tuple[str, str, PublicKey], ...] = ()
        if inline is not None:
            if not isinstance(inline, dict):
                raise ValueError("jwks must be a JWK set")
            keys = tuple((kid, alg, key) for kid, (alg, key) in jwks_keys(inline).items())
            if not keys:
                raise ValueError("jwks has no ES256 or RS256 signing key")
        subjects = tuple(str(s) for s in config.get("subjects", []) if s)
        actors = tuple(str(a) for a in config.get("actors", []) if a)
        if not subjects and not actors:
            raise ValueError("oidc profile binds the subject: subjects or actors (SE-40)")
        leeway = config.get("leeway_s", LEEWAY_DEFAULT_S)
        if not isinstance(leeway, int) or not 0 <= leeway <= LEEWAY_MAX_S:
            raise ValueError(f"leeway_s from 0 to {LEEWAY_MAX_S}")
        return cls(issuer, audience, str(url or ""), keys, subjects, actors, leeway)


def _decode(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    if len(token) > TOKEN_MAX_CHARS:
        raise TokenRefusedError("token too long")
    try:
        head, body, signature = token.split(".")
        header = json.loads(_unb64(head))
        claims = json.loads(_unb64(body))
        raw = _unb64(signature)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise TokenRefusedError("malformed") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise TokenRefusedError("malformed")
    return header, claims, f"{head}.{body}".encode("ascii"), raw


def _check_signature(alg: str, key: PublicKey, message: bytes, raw: bytes) -> None:
    try:
        if alg == "ES256" and isinstance(key, ec.EllipticCurvePublicKey):
            if len(raw) != 2 * _COORD:
                raise TokenRefusedError("signature")
            der = encode_dss_signature(
                int.from_bytes(raw[:_COORD], "big"), int.from_bytes(raw[_COORD:], "big")
            )
            key.verify(der, message, ec.ECDSA(hashes.SHA256()))
            return
        if alg == "RS256" and isinstance(key, rsa.RSAPublicKey):
            key.verify(raw, message, padding.PKCS1v15(), hashes.SHA256())
            return
    except InvalidSignature as exc:
        raise TokenRefusedError("signature") from exc
    raise TokenRefusedError("algorithm of the key")


def _times(claims: Mapping[str, Any], now: float, leeway: int) -> None:
    stamps = [claims.get(k) for k in ("exp", "nbf", "iat")]
    if not all(isinstance(s, int | float) and not isinstance(s, bool) for s in stamps):
        raise TokenRefusedError("exp, nbf and iat are required")
    exp, nbf, iat = (float(s) for s in stamps)  # type: ignore[arg-type]
    if now > exp + leeway:
        raise TokenRefusedError("expired")
    if now + leeway < nbf or now + leeway < iat:
        raise TokenRefusedError("not yet valid")
    if exp - min(iat, nbf) > LIFETIME_MAX_S:
        raise TokenRefusedError("lifetime")


def _audience(claims: Mapping[str, Any], expected: str) -> bool:
    aud = claims.get("aud")
    if isinstance(aud, str):
        return aud == expected
    return isinstance(aud, list) and expected in aud


def _actor(claims: Mapping[str, Any]) -> str:
    act = claims.get("act")
    return str(act.get("sub", "")) if isinstance(act, dict) else ""


def _bound(policy: OidcPolicy, claims: Mapping[str, Any]) -> bool:
    if policy.subjects and claims.get("sub") in policy.subjects:
        return True
    actor = _actor(claims)
    # Patterns end in "@*" at most; fnmatch on the rest is exact.
    return bool(actor) and any(
        fnmatch.fnmatchcase(actor, a) if a.endswith("@*") else actor == a for a in policy.actors
    )


async def verify(
    policy: OidcPolicy,
    authorization: str,
    cache: JwksCache | None,
    now: float,
) -> dict[str, Any]:
    """The claims of a valid bearer token; else :class:`TokenRefusedError`."""
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise TokenRefusedError("no bearer token")
    header, claims, message, raw = _decode(token.strip())
    alg, kid = header.get("alg"), header.get("kid")
    if alg not in ALGORITHMS:
        raise TokenRefusedError("algorithm")
    if not isinstance(kid, str):
        raise TokenRefusedError("kid")
    found: tuple[str, PublicKey] | None = None
    for known, key_alg, key in policy.keys:
        if known == kid:
            found = (key_alg, key)
    if found is None and policy.jwks_url and cache is not None:
        found = await cache.key(policy.jwks_url, kid)
    if found is None or found[0] != alg:
        raise TokenRefusedError("unknown key")
    _check_signature(alg, found[1], message, raw)
    if claims.get("iss") != policy.issuer:
        raise TokenRefusedError("issuer")
    if not _audience(claims, policy.audience):
        raise TokenRefusedError("audience")
    _times(claims, now, policy.leeway_s)
    jti = claims.get("jti")
    if not isinstance(jti, str) or not 0 < len(jti) <= 128:  # noqa: PLR2004
        raise TokenRefusedError("jti")
    if not _bound(policy, claims):
        raise TokenRefusedError("subject")
    return claims


def caller(claims: Mapping[str, Any], body: Any) -> dict[str, Any]:
    """The verified facts handed to the workflow under ``data.caller``.

    A body in Studio's envelope must name the token's app and release;
    ``data_class`` is the class the authenticated sender declared."""
    app, release = claims.get("ty_app"), claims.get("ty_ver")
    out: dict[str, Any] = {
        "issuer": claims["iss"],
        "sub": claims.get("sub"),
        "actor": _actor(claims) or None,
        "app": app,
        "release": release,
        "tenant": claims.get("ty_tenant"),
    }
    if isinstance(body, dict) and ("app_id" in body or "release_id" in body):
        if body.get("app_id") != app or body.get("release_id") != release:
            raise TokenRefusedError("envelope names another app or release")
        if isinstance(body.get("data_class"), str):
            out["data_class"] = body["data_class"]
    return {k: v for k, v in out.items() if v is not None}
