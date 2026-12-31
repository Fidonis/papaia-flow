"""Bearer tokens of the identity provider (dev realm ``flow-dev``; ADR 0039).

M1 needs who calls and which ``flow-*`` realm roles the caller holds; the
full RBAC with folders and four-eyes rules is M2. Checks:

* JWS compact form, algorithm from :attr:`ClaimMapping.algorithms`
  (default ``RS256``; only asymmetric ones, never ``none`` or HMAC), and
  the key must fit the algorithm;
* key by ``kid`` from the JWKS of the issuer, fetched again when an unknown
  ``kid`` appears, one fetch at a time and with a pause between two
  (:class:`Jwks`);
* ``iss`` equals the configured issuer, ``aud`` contains the audience
  (``flow`` in the dev realm), ``exp`` and ``nbf`` with :data:`LEEWAY_S`,
  ``typ`` is ``Bearer`` when present (no ID or refresh tokens).

Roles, groups and the person are read through a :class:`ClaimMapping`
(ADR 0109). Its defaults are the claims of the platform's Keycloak realm
(``realm_access.roles``, ``kc_groups``, ``person_id``), so an installation
that sets nothing verifies exactly as before; another IdP names its own
claims with ``FLOW_OIDC_ROLES_CLAIM``, ``FLOW_OIDC_GROUPS_CLAIM``,
``FLOW_OIDC_PERSON_CLAIM`` and ``FLOW_OIDC_ALGORITHMS``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

log = logging.getLogger(__name__)

LEEWAY_S = 30
# The pause after a fetch of the keys. An unknown ``kid`` can be made up by
# anybody, so it bounds the fetches such tokens cause; it is also how long
# they can hide a key the issuer published right after the last fetch.
JWKS_REFRESH_S = 5.0
# The same after a fetch that failed, and how long one fetch may take.
JWKS_RETRY_S = 1.0
JWKS_TIMEOUT_S = 5.0
TOKEN_MAX_BYTES = 16 * 1024
# person_id (ADR 0069): the Keycloak user id; checked as 1 to 255 printable
# ASCII characters without spaces or quotes, the bound of the SCIM externalId
# filter of flow-directory.
PERSON_ID = re.compile(r"[!#-~]{1,255}")
ROLE_PREFIX = "flow-"
# Asymmetric algorithms only: a shared secret would let every holder of the
# JWKS sign tokens, and ``none`` signs nothing.
ALGORITHMS = frozenset({"RS256", "PS256", "PS384", "ES256", "ES384", "EdDSA"})
# SE-03: roles that never belong in a run token (checked by the exchange).
ADMIN_ROLES = frozenset({"flow-admin", "flow-breakglass", "papaia-admin", "admin"})
_CLAIM_PATH = re.compile(r"[^\s.]+(\.[^\s.]+)*")
_HASHES: dict[str, hashes.HashAlgorithm] = {
    "RS256": hashes.SHA256(),
    "PS256": hashes.SHA256(),
    "PS384": hashes.SHA384(),
    "ES256": hashes.SHA256(),
    "ES384": hashes.SHA384(),
}
_CURVES = {"ES256": ("secp256r1", 32), "ES384": ("secp384r1", 48)}
_JWK_CURVES: dict[str, ec.EllipticCurve] = {"P-256": ec.SECP256R1(), "P-384": ec.SECP384R1()}
PublicKey = rsa.RSAPublicKey | ec.EllipticCurvePublicKey | Ed25519PublicKey


class TokenError(Exception):
    pass


def _claim(claims: dict[str, Any], path: str) -> Any:
    """The claim ``path``: a top-level name as it is, else a dotted path
    through objects; ``None`` when something on the way is missing."""
    if path in claims:
        return claims[path]
    value: Any = claims
    for part in path.split("."):
        if not isinstance(value, dict):
            return None
        value = value.get(part)
    return value


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


@dataclass(frozen=True)
class ClaimMapping:
    """Where roles, groups and the person are in an access token (ADR 0109).

    The defaults reproduce the Keycloak realm of the platform exactly."""

    roles: str = "realm_access.roles"
    groups: str = "kc_groups"
    person: str = "person_id"
    algorithms: frozenset[str] = frozenset({"RS256"})
    admin_roles: frozenset[str] = ADMIN_ROLES
    # Any role of these clients is an administration role (Keycloak's
    # realm management client); absent in other IdPs, so harmless there.
    admin_clients: tuple[str, ...] = ("realm-management",)

    @classmethod
    def from_env(cls, env: dict[str, str]) -> ClaimMapping:
        """Unset or empty settings keep the default; a malformed one refuses the start."""
        default = cls()
        paths: dict[str, str] = {}
        for name, attr in (
            ("FLOW_OIDC_ROLES_CLAIM", "roles"),
            ("FLOW_OIDC_GROUPS_CLAIM", "groups"),
            ("FLOW_OIDC_PERSON_CLAIM", "person"),
        ):
            value = env.get(name, "")
            if value and not _CLAIM_PATH.fullmatch(value):
                raise ValueError(f"{name}: a claim name or a dotted path, not {value!r}")
            paths[attr] = value or getattr(default, attr)
        algorithms = default.algorithms
        if "FLOW_OIDC_ALGORITHMS" in env and env["FLOW_OIDC_ALGORITHMS"]:
            names = frozenset(a.strip() for a in env["FLOW_OIDC_ALGORITHMS"].split(","))
            if not names or not names <= ALGORITHMS:
                raise ValueError(
                    f"FLOW_OIDC_ALGORITHMS: only {', '.join(sorted(ALGORITHMS))}"
                    " (never none or HMAC)"
                )
            algorithms = names
        return cls(
            roles=paths["roles"],
            groups=paths["groups"],
            person=paths["person"],
            algorithms=algorithms,
        )

    def roles_of(self, claims: dict[str, Any]) -> list[str]:
        return _strings(_claim(claims, self.roles))

    def groups_of(self, claims: dict[str, Any]) -> frozenset[str]:
        return frozenset(_strings(_claim(claims, self.groups)))

    def person_of(self, claims: dict[str, Any]) -> str:
        person = _claim(claims, self.person)
        return person if isinstance(person, str) else ""

    def administrative(self, claims: dict[str, Any]) -> bool:
        """SE-03, T-14: an administration or break-glass role."""
        if set(self.roles_of(claims)) & self.admin_roles:
            return True
        resource = claims.get("resource_access", {})
        if not isinstance(resource, dict):
            return False
        return any(bool(resource.get(client)) for client in self.admin_clients)


DEFAULT_MAPPING = ClaimMapping()


@dataclass(frozen=True)
class Principal:
    """Who calls. ``person_id`` is the Keycloak user id (SE-12 b, ADR 0069),
    ``groups`` the full group paths of the claim ``kc_groups`` (part 3.3).
    A token with ``client_id`` and without ``person_id`` is a service
    identity (Keycloak service account)."""

    subject: str
    roles: frozenset[str]
    name: str = ""
    person_id: str = ""
    groups: frozenset[str] = frozenset()
    service: bool = False
    # ``exp`` of the token (seconds since the epoch); the broker bounds a
    # ``caller`` section by it (P-05).
    expires: float = 0.0
    # The verified token itself, for the hand-over of a ``caller`` start to
    # flow-control (SE-39 a); never printed, never stored by flow-api.
    token: str = field(default="", repr=False, compare=False)
    # OAuth scopes of the token (``scope``); a decision of an approval task
    # needs ``flow:approval.decide`` (SE-48 b).
    scopes: frozenset[str] = frozenset()
    # ``auth_time`` of the token: when the person signed in (seconds since
    # the epoch); 0 when absent. A sensitive personal setting needs a fresh
    # sign-in (ADR 0124).
    auth_time: float = 0.0
    # ``azp`` of the token: the client it was issued to, e.g. a module's
    # gateway that exchanged the person's token; empty when absent. Audit rows
    # of the platform name it (PLT-19), and a run records it as its initiator,
    # never as an identity of it (D-06).
    azp: str = ""
    # ``sid`` of the token: the session it belongs to. A person run records it,
    # so the run halts when that session is actively ended (RE-15a).
    sid: str = ""
    # The audiences of the token that the verifier accepted (its own and those
    # of ``OidcVerifier.surfaces``); empty for a principal no verifier made.
    # flow-api accepts a surface audience on its own surface only (ADR 0183).
    audiences: frozenset[str] = frozenset()

    def has_any(self, roles: frozenset[str]) -> bool:
        return bool(self.roles & roles)


def _auth_time(value: Any) -> float:
    """A numeric ``auth_time``; anything else counts as no sign-in time."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0.0
    return float(value)


def _azp(value: Any) -> str:
    """The authorised party as a client id; anything else counts as none."""
    if isinstance(value, str) and 0 < len(value) <= 255 and value.isprintable():  # noqa: PLR2004
        return value
    return ""


_SID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@|+-]{0,254}")


def _sid(value: Any) -> str:
    """The session id as an identifier; anything else counts as none."""
    return value if isinstance(value, str) and _SID.fullmatch(value) else ""


def _b64(part: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError) as exc:
        raise TokenError("malformed token") from exc


def _int(value: str) -> int:
    return int.from_bytes(_b64(value), "big")


def rsa_key(jwk: dict[str, Any]) -> rsa.RSAPublicKey:
    if jwk.get("kty") != "RSA":
        raise TokenError("not an RSA key")
    return rsa.RSAPublicNumbers(_int(jwk["e"]), _int(jwk["n"])).public_key()


def public_key(jwk: dict[str, Any]) -> PublicKey | None:
    """An RSA, EC (P-256, P-384) or Ed25519 key of a JWKS; None for any
    other or malformed key, so one bad entry does not hide the others."""
    try:
        kty = jwk.get("kty")
        if kty == "RSA":
            return rsa_key(jwk)
        if kty == "EC" and jwk.get("crv") in _JWK_CURVES:
            curve = _JWK_CURVES[str(jwk["crv"])]
            return ec.EllipticCurvePublicNumbers(_int(jwk["x"]), _int(jwk["y"]), curve).public_key()
        if kty == "OKP" and jwk.get("crv") == "Ed25519":
            return Ed25519PublicKey.from_public_bytes(_b64(str(jwk["x"])))
    except (KeyError, ValueError, TypeError, TokenError):
        return None
    return None


def check_signature(alg: str, key: PublicKey, signature: bytes, data: bytes) -> None:
    """Raises :class:`TokenError` unless ``signature`` is a valid signature
    of ``data`` by ``key`` with ``alg``, and ``key`` fits ``alg``."""
    try:
        if alg == "RS256" and isinstance(key, rsa.RSAPublicKey):
            key.verify(signature, data, padding.PKCS1v15(), _HASHES[alg])
        elif alg in {"PS256", "PS384"} and isinstance(key, rsa.RSAPublicKey):
            h = _HASHES[alg]
            key.verify(signature, data, padding.PSS(padding.MGF1(h), h.digest_size), h)
        elif alg in _CURVES and isinstance(key, ec.EllipticCurvePublicKey):
            curve, size = _CURVES[alg]
            if key.curve.name != curve or len(signature) != 2 * size:
                raise TokenError("key does not fit the algorithm")
            r = int.from_bytes(signature[:size], "big")
            s = int.from_bytes(signature[size:], "big")
            key.verify(encode_dss_signature(r, s), data, ec.ECDSA(_HASHES[alg]))
        elif alg == "EdDSA" and isinstance(key, Ed25519PublicKey):
            key.verify(signature, data)
        else:
            raise TokenError("key does not fit the algorithm")
    except InvalidSignature as exc:
        raise TokenError("bad signature") from exc


KeyLookup = Callable[[str], Awaitable[PublicKey | None]]


@dataclass
class Jwks:
    """Signing keys of the issuer, fetched from its JWKS address.

    A known ``kid`` is answered at once. For an unknown one there is one fetch
    at a time: a request that arrives meanwhile waits for it, at most
    :data:`JWKS_TIMEOUT_S`, instead of taking a new key for no key. Between
    two fetches lies a pause, so made-up ``kid`` values cause no storm. A
    failed fetch keeps the keys that are known; while there are none, nobody
    can judge a token, and the caller gets the error and no refusal."""

    url: str
    http: httpx.AsyncClient
    clock: Callable[[], float] = time.monotonic
    _keys: dict[str, PublicKey] = field(default_factory=dict)
    _next: float = float("-inf")
    _running: asyncio.Task[None] | None = None

    async def __call__(self, kid: str) -> PublicKey | None:
        if kid not in self._keys:
            if self._running is None and self.clock() >= self._next:
                self._running = asyncio.create_task(self._refresh())
            if self._running is not None:
                # A task of its own: a request that is given up ends it for nobody.
                await asyncio.shield(self._running)
            if not self._keys:
                raise httpx.TransportError("the signing keys of the issuer are not available")
        return self._keys.get(kid)

    async def _refresh(self) -> None:
        pause = JWKS_RETRY_S
        try:
            async with asyncio.timeout(JWKS_TIMEOUT_S):
                self._keys = await self._fetch()
            pause = JWKS_REFRESH_S
        except (httpx.HTTPError, TimeoutError, ValueError) as exc:
            log.warning("signing keys of the issuer not fetched: %s", type(exc).__name__)
        finally:
            self._next = self.clock() + pause
            self._running = None

    async def _fetch(self) -> dict[str, PublicKey]:
        answer = await self.http.get(self.url)
        answer.raise_for_status()
        body = answer.json()
        listed = body.get("keys") if isinstance(body, dict) else None
        keys = {}
        for jwk in listed if isinstance(listed, list) else []:
            key = public_key(jwk) if isinstance(jwk, dict) else None
            if key is not None and jwk.get("use", "sig") == "sig" and "kid" in jwk:
                keys[str(jwk["kid"])] = key
        if not keys:
            raise ValueError("no usable key")
        return keys


@dataclass
class OidcVerifier:
    issuer: str
    audience: str
    keys: KeyLookup
    clock: Callable[[], float] = time.time
    mapping: ClaimMapping = DEFAULT_MAPPING
    # Further audiences a token may carry instead of ``audience``: the
    # audiences of flow-api's catalog entries flow.use and flow.me (ADR 0183).
    # Which route takes which is flow-api's decision (``Principal.audiences``).
    surfaces: frozenset[str] = frozenset()

    async def verify(self, token: str) -> Principal:
        if len(token) > TOKEN_MAX_BYTES or token.count(".") != 2:  # noqa: PLR2004
            raise TokenError("malformed token")
        head_b64, body_b64, sig_b64 = token.split(".")
        try:
            header = json.loads(_b64(head_b64))
            claims = json.loads(_b64(body_b64))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise TokenError("malformed token") from exc
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise TokenError("malformed token")
        alg = header.get("alg")
        if not isinstance(alg, str) or alg not in self.mapping.algorithms or alg not in ALGORITHMS:
            raise TokenError("algorithm not allowed")
        key = await self.keys(str(header.get("kid", "")))
        if key is None:
            raise TokenError("unknown key")
        check_signature(alg, key, _b64(sig_b64), f"{head_b64}.{body_b64}".encode("ascii"))
        accepted = self._check(claims)
        roles = self.mapping.roles_of(claims)
        person_id = self.mapping.person_of(claims)
        if person_id and not PERSON_ID.fullmatch(person_id):
            # Stable suite identifier (ADR 0069); never free text.
            raise TokenError("invalid person_id")
        if person_id and isinstance(claims.get("client_id"), str):
            # The user id mapper also fits service accounts (ADR 0069): the
            # person scope belongs only to clients of persons.
            raise TokenError("token is both person and service")
        return Principal(
            subject=str(claims["sub"]),
            roles=frozenset(r for r in roles if r.startswith(ROLE_PREFIX)),
            name=str(claims.get("preferred_username", "")),
            person_id=person_id,
            groups=self.mapping.groups_of(claims),
            service=not person_id and isinstance(claims.get("client_id"), str),
            expires=float(claims["exp"]),
            token=token,
            scopes=frozenset(str(claims.get("scope") or "").split()),
            auth_time=_auth_time(claims.get("auth_time")),
            azp=_azp(claims.get("azp")),
            sid=_sid(claims.get("sid")),
            audiences=accepted,
        )

    def _check(self, claims: dict[str, Any]) -> frozenset[str]:
        """The accepted audiences of ``claims``; TokenError for any defect."""
        now = self.clock()
        if claims.get("iss") != self.issuer:
            raise TokenError("wrong issuer")
        aud = claims.get("aud")
        audiences = aud if isinstance(aud, list) else [aud]
        accepted = frozenset(
            a for a in audiences if isinstance(a, str) and a in {self.audience, *self.surfaces}
        )
        if not accepted:
            raise TokenError("wrong audience")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or exp + LEEWAY_S < now:
            raise TokenError("expired")
        nbf = claims.get("nbf", 0)
        if not isinstance(nbf, (int, float)) or nbf - LEEWAY_S > now:
            raise TokenError("not yet valid")
        if claims.get("typ", "Bearer") != "Bearer":
            raise TokenError("not an access token")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise TokenError("no subject")
        return accepted
