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
(``HTTPS_PROXY``), without redirects, at most 64 KiB, and cached for 300 s at
most, or for 15 minutes while the address does not answer. Between two fetches
lie 30 s. Without keys nobody can judge a token: the delivery gets 503 and not
401, so its sender tries again.
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import json
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from papaia_flow_contract.key_set import (
    KeySet,
    NoKeySetError,
    Pace,
    fetch_jwks,
    listed_keys,
)

TOKEN_MAX_CHARS = 8192
LIFETIME_MAX_S = 300  # P-17
LEEWAY_DEFAULT_S = 30
LEEWAY_MAX_S = 60
# The issuers are foreign ones, one per sender (:class:`JwksCache`).
# - The pause holds after every fetch, a failed one too: strangers who send
#   made-up tokens shall not make Flow knock at somebody else's door.
# - A sender signs its tokens itself and goes on while only the address of its
#   keys is away. So a long limit costs safety for a sender that is alive; what
#   it cannot deliver meanwhile gets 503 and comes again.
# - A new key may be unknown until the pause is over. A delivery signed with it
#   gets 503 as well: many senders drop an event at 401.
# - The bound of waiting requests is one per issuer, so a slow one uses up no
#   other's.
JWKS_PACE = Pace(
    pause=30.0,
    retry=30.0,
    timeout=5.0,
    max_age=300.0,
    early=60.0,
    limit=900.0,
    waiting=20,
    unsure=True,
)
# An issuer names a handful of keys. Above these bounds checking a signature
# or reading the set would take the receiver's time from the other hooks.
JWKS_MAX_KEYS = 100
RSA_MIN_BITS = 2048
RSA_MAX_BITS = 8192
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
    """``kid -> (alg, key)`` of the P-256 and RSA (2048 to 8192 bit) signing
    keys of a JWKS; malformed entries and keys of other types or uses are left
    out."""
    out: dict[str, tuple[str, PublicKey]] = {}
    listed = listed_keys(jwks)
    if len(listed) > JWKS_MAX_KEYS:
        raise NoKeySetError(f"more than {JWKS_MAX_KEYS} keys")
    for jwk in listed:
        try:
            found = _signing_key(jwk)
        except (TypeError, ValueError):
            continue
        if found is not None and isinstance(jwk.get("kid"), str):
            out[jwk["kid"]] = found
    return out


def _signing_key(jwk: Mapping[str, Any]) -> tuple[str, PublicKey] | None:
    if jwk.get("use", "sig") != "sig":
        return None
    key: PublicKey
    if jwk.get("kty") == "EC" and jwk.get("crv") == "P-256":
        alg = "ES256"
        key = ec.EllipticCurvePublicNumbers(
            _int(jwk.get("x")), _int(jwk.get("y")), ec.SECP256R1()
        ).public_key()
    elif jwk.get("kty") == "RSA":
        alg = "RS256"
        n = _int(jwk.get("n"))
        if not RSA_MIN_BITS <= n.bit_length() <= RSA_MAX_BITS:
            return None
        key = rsa.RSAPublicNumbers(_int(jwk.get("e")), n).public_key()
    else:
        return None
    return (alg, key) if jwk.get("alg", alg) == alg else None


@dataclass
class JwksCache:
    """Keys of the issuers of the hooks, per ``jwks_url``, fetched through the
    egress proxy. Every issuer has its own :class:`KeySet`: its own fetch,
    pause and bound of waiting requests, so none holds up another."""

    fetch: Fetch
    clock: Callable[[], float] = time.monotonic
    _sets: dict[str, KeySet[tuple[str, PublicKey]]] = field(default_factory=dict)

    async def key(self, url: str, kid: str) -> tuple[str, PublicKey] | None:
        """None: the issuer names no such key. Raises
        :class:`KeysUnavailableError` while there are none to judge by, or
        none fresh enough to call a ``kid`` unknown."""
        if url not in self._sets:
            name = urlsplit(url).hostname or "a sender"
            self._sets[url] = KeySet(partial(self._read, url), JWKS_PACE, name, self.clock)
        return await self._sets[url].get(kid)

    async def _read(self, url: str) -> dict[str, tuple[str, PublicKey]]:
        return jwks_keys(await self.fetch(url))

    def keep(self, urls: Iterable[str]) -> None:
        """Forget the keys of every address no hook names any more."""
        named = set(urls)
        self._sets = {url: keys for url, keys in self._sets.items() if url in named}


def http_fetch(client: httpx.AsyncClient) -> Fetch:
    """HTTPS GET of a JWKS (:func:`fetch_jwks`)."""

    async def fetch(url: str) -> Mapping[str, Any]:
        if not url.startswith("https://"):
            raise NoKeySetError("jwks_url must be https")
        return await fetch_jwks(client, url)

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
    """The claims of a valid bearer token; else :class:`TokenRefusedError`, or
    :class:`KeysUnavailableError` while nobody can tell."""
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
