"""Per-step tokens from the IdP and the context assertion (SE-02, SE-06, SE-52,
SE-93, P-01, P-03; ADR 0056).

Replaces the audience-token stub of ADR 0036. ``flow-control`` is the only
place that acquires tokens (AR-29, SE-39 a):

* **caller**: Keycloak Standard Token Exchange V2 of a subject token of
  ``flow-engine`` itself (``azp = flow-engine``) for exactly one target
  audience, never a client of Flow (ISB-P01). A token
  issued to another client, such as one another module exchanged for the
  audience ``flow``, is never exchanged again (ISB-P01, MN-07; ADR 0129):
  Flow refuses it before the IdP is asked, and the IdP refuses it too, since
  no exchanging client is an audience. Flow never issues a token with the
  ``sub`` of a person (SE-04).
* **service**: client credentials grant of the client of the service
  identity, for exactly one target.

Both authenticate with ``private_key_jwt`` (ES256); the keys live only in
``flow-control``, one per IdP client: ``flow-engine`` has its own and every
service identity has its own (independent rotation, no shared credential;
ADR 0057). ``flow``, the audience of the API, has no credential at all.
Every answer is verified before it reaches a worker:
signature and issuer, exactly one audience equal to the target, lifetime at
most 300 s (P-01), no administration or break-glass role (SE-03, T-14), and
for ``caller`` the ``sub`` of the subject token. Exchanged tokens are never
stored.

Only providers the installation lists as OIDC resources get a token and the
context assertion (SE-93); every other provider gets neither and works over
its approved connection. Person tokens never go to an ``external`` provider.
Without a working exchange or signing key a step for an OIDC resource is not
sent (fail closed).

A test run of the console needs no delegation (FL-05, FL-15 exception;
ADR 0179): :meth:`KeycloakExchange.redeem_trial_code` redeems the code of the
silent sign-in at ``flow-engine`` (scope ``openid``, no offline session), the
custody of :mod:`papaia_flow_services.trial_sign_in` holds the access token in
memory for the test run, and :meth:`StepAuth.for_trial` exchanges it per step
like :meth:`StepAuth.for_step` does for a run.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from papaia_kit.names import exchange_scope

from papaia_flow_contract.context import TEST_MODE, ContextAssertions, jwk_thumbprint
from papaia_flow_contract_core.key_set import KeysUnavailableError
from papaia_flow_services import names
from papaia_flow_services.oidc import (
    ADMIN_ROLES,
    ALGORITHMS,
    DEFAULT_MAPPING,
    ClaimMapping,
    KeyLookup,
    OidcVerifier,
    TokenError,
    check_signature,
)
from papaia_flow_services.run_delegation import (
    DelegationError,
    DelegationVault,
    Renewed,
    SignedIn,
    check_subject,
)

if TYPE_CHECKING:
    from papaia_flow_services.declared_accounts import DeclaredAccounts
    from papaia_flow_services.trial_sign_in import TrialCustody

_log = logging.getLogger("papaia.flow.exchange")

TOKEN_EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"  # noqa: S105 - a URN
REFRESH_TOKEN_TYPE = "refresh_token"  # noqa: S105 - a token type hint, no token
ACCESS_TOKEN_TYPE = "urn:ietf:params:oauth:token-type:access_token"  # noqa: S105 - a URN
ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
TOKEN_MAX_S = 300  # P-01
OFFLINE_SCOPE = "offline_access"
LEEWAY_S = 5
CLIENT_ASSERTION_S = 60
# SE-03: roles that never belong in a run token.
FORBIDDEN_ROLES = ADMIN_ROLES
# Errors of the token endpoint that mean the subject token no longer carries
# the run (expired, logged out): the run goes to needs_reauth (SE-08).
_REAUTH_ERRORS = frozenset({"invalid_grant", "invalid_token"})
# Errors of the token endpoint to a service account's own grant: the IdP no
# longer accepts the account (locked, disabled or deleted). Its runs halt
# with identity_revoked and never act as another identity (FLO-28-A5).
_LOCKED_ERRORS = frozenset({"invalid_client", "unauthorized_client", "invalid_grant"})
# Keycloak's answer to a renewal when it holds no consent of the person for a
# scope, for example because the client began to ask for it after the grant.
_NO_CONSENT = "Client no longer has requested consent from user"
_HTTP_BAD = 400


class ExchangeError(Exception):
    """``reason``: ``refused`` (by the IdP or by the checks of Flow),
    ``reauth`` (the subject token no longer carries the run),
    ``identity_revoked`` (the person or the delegation was revoked),
    ``restore_revoked`` (a restore ended the delegation, ADR 0160) or
    ``unavailable`` (IdP not reachable or failing)."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class UnknownClientError(ExchangeError):
    """The token endpoint does not know the client itself: 401 with
    ``invalid_client`` (RFC 6749, 5.2). Keycloak answers so for a client that
    is not there or is turned off; a key it does not accept is a 400, a client
    without a service account ``unauthorized_client``."""


def _client_unknown(answer: httpx.Response) -> bool:
    if answer.status_code != HTTPStatus.UNAUTHORIZED:
        return False
    try:
        body = answer.json()
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("error") == "invalid_client"


@dataclass(frozen=True)
class IdentityKey:
    """``private_key_jwt`` key of one IdP client."""

    key: ec.EllipticCurvePrivateKey = field(repr=False)
    kid: str


def public_thumbprint(key: ec.EllipticCurvePrivateKey) -> str:
    return jwk_thumbprint(ContextAssertions(key, "", "", "").jwks()["keys"][0])


def load_identity_keys(directory: Path) -> dict[str, IdentityKey]:
    """Keys of the service identities: ``<identity>.pem`` with the ``kid`` from
    ``<identity>-jwks.json`` (written by ``flow-pki idp-identity``). Two
    identities with the same key are refused (ADR 0057)."""
    out: dict[str, IdentityKey] = {}
    seen: dict[str, str] = {}
    for pem in sorted(directory.glob("*.pem")):
        identity = pem.stem
        key = serialization.load_pem_private_key(pem.read_bytes(), None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError(f"{pem}: expected an EC private key")
        jwks = json.loads((directory / f"{identity}-jwks.json").read_text("utf-8"))
        kid = str(jwks["keys"][0]["kid"])
        thumb = public_thumbprint(key)
        if thumb in seen:
            raise ValueError(f"service identities {seen[thumb]} and {identity} share a key")
        seen[thumb] = identity
        out[identity] = IdentityKey(key, kid)
    return out


@dataclass(frozen=True)
class StepToken:
    token: str = field(repr=False)
    subject: str
    expires: float


@dataclass(frozen=True)
class TrialToken:
    """The access token of ``flow-engine`` for the person of a test run
    (ADR 0179); held in memory only, never stored or logged."""

    token: str = field(repr=False)
    subject: str
    expires: float


@runtime_checkable
class TrialRedeemer(Protocol):
    """The IdP side of the silent sign-in of a test run
    (:meth:`KeycloakExchange.redeem_trial_code`)."""

    async def redeem_trial_code(
        self, code: str, *, verifier: str, redirect_uri: str, nonce: str, subject: str
    ) -> TrialToken: ...


@runtime_checkable
class StepTokenSource(Protocol):
    """Where per-step tokens come from (ADR 0109). :class:`KeycloakExchange`
    is the adapter of the platform; another IdP brings its own. A source
    returns a token with exactly one audience, checked as
    :meth:`KeycloakExchange._check` does, or raises :class:`ExchangeError`
    with ``refused``, ``reauth`` or ``unavailable``."""

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken: ...

    async def for_service(self, identity: str, audience: str) -> StepToken: ...


def parse_resources(text: str) -> dict[str, str]:
    """``FLOW_OIDC_RESOURCES``: ``provider=audience`` pairs, comma separated.

    The installation decides which providers are OIDC resources; a provider
    cannot declare itself one."""
    out: dict[str, str] = {}
    for item in filter(None, (p.strip() for p in text.split(","))):
        provider, sep, audience = item.partition("=")
        if not sep or not provider.strip() or not audience.strip():
            raise ValueError(f"OIDC resource {item!r}: expected provider=audience")
        out[provider.strip()] = audience.strip()
    return out


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int | float)


def _unpadded(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _claims_of(token: str) -> dict[str, Any]:
    body = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    if not isinstance(claims, dict):
        raise ValueError("claims are no object")
    return claims


def _scope(audience: str, platform: bool) -> str:
    try:
        checked = names.check_audience(audience)
        return exchange_scope(checked) if platform else checked
    except (TypeError, ValueError) as exc:
        raise ExchangeError("refused", str(exc)) from exc


def _forbidden(claims: dict[str, Any], mapping: ClaimMapping = DEFAULT_MAPPING) -> bool:
    return mapping.administrative(claims)


def _session_over(body: object) -> bool:
    """Whether the refusal of a renewal says that the offline session ended:
    only then is the delegation over."""
    if not isinstance(body, dict):
        return False
    error = body.get("error")
    return error == "invalid_grant" or (
        error == "invalid_scope" and body.get("error_description") == _NO_CONSENT
    )


@dataclass
class KeycloakExchange:
    token_url: str
    issuer: str
    client_id: str
    client_key: ec.EllipticCurvePrivateKey = field(repr=False)
    kid: str
    keys: KeyLookup
    http: httpx.AsyncClient
    clock: Callable[[], float] = time.time
    identity_keys: Mapping[str, IdentityKey] = field(default_factory=dict, repr=False)
    mapping: ClaimMapping = DEFAULT_MAPPING
    api_audience: str = names.API
    # The realm of the platform names the client scope of an audience
    # ``aud-<audience>`` (the kit's ``exchange_scope``).
    platform_scopes: bool = False

    def _key_of(self, client_id: str) -> IdentityKey:
        if client_id == self.client_id:
            return IdentityKey(self.client_key, self.kid)
        found = self.identity_keys.get(client_id)
        if found is None:
            # No shared fallback: a service identity without its own key gets
            # no token (ADR 0057, fail closed).
            raise ExchangeError("refused", "no key of the service identity")
        return found

    def _client_assertion(self, client_id: str) -> str:
        own = self._key_of(client_id)
        signer = ContextAssertions(own.key, own.kid, client_id, "")
        now = int(self.clock())
        return signer.sign_claims(
            {
                "iss": client_id,
                "sub": client_id,
                "aud": self.issuer,
                "jti": str(uuid.uuid4()),
                "iat": now,
                "exp": now + CLIENT_ASSERTION_S,
            },
            typ="JWT",
        )

    async def _request(
        self, form: dict[str, str], client_id: str, audience: str, subject: str | None
    ) -> StepToken:
        form |= {
            "client_id": client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._client_assertion(client_id),
        }
        try:
            answer = await self.http.post(self.token_url, data=form)
        except httpx.HTTPError as exc:
            raise ExchangeError("unavailable", type(exc).__name__) from exc
        if answer.status_code >= 500:  # noqa: PLR2004
            raise ExchangeError("unavailable", str(answer.status_code))
        try:
            body = answer.json()
        except json.JSONDecodeError as exc:
            raise ExchangeError("unavailable", "no JSON") from exc
        if answer.status_code >= _HTTP_BAD:
            error = str(body.get("error", "")) if isinstance(body, dict) else ""
            raise ExchangeError("reauth" if error in _REAUTH_ERRORS else "refused", error)
        if not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
            raise ExchangeError("refused", "no access token")
        return await self._check(body["access_token"], audience, subject)

    async def _check(self, raw: str, audience: str, subject: str | None) -> StepToken:
        try:
            principal = await OidcVerifier(
                self.issuer, audience, self.keys, self.clock, self.mapping
            ).verify(raw)
        except TokenError as exc:
            raise ExchangeError("refused", str(exc)) from exc
        except KeysUnavailableError as exc:
            raise ExchangeError("unavailable", str(exc)) from exc
        body = raw.split(".")[1]
        claims: dict[str, Any] = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        aud = claims.get("aud")
        if aud not in (audience, [audience]):
            raise ExchangeError("refused", "more than one audience")  # SE-02
        if principal.expires - self.clock() > TOKEN_MAX_S + LEEWAY_S:
            raise ExchangeError("refused", "lifetime above P-01")
        if _forbidden(claims, self.mapping):
            raise ExchangeError("refused", "administration role in a run token")  # T-14
        if subject is not None and principal.subject != subject:
            raise ExchangeError("refused", "another subject")
        return StepToken(raw, principal.subject, principal.expires)

    def _own(self, subject_token: str) -> None:
        """MN-07: only an own token of the exchanging client is a subject.

        The claims are read, not verified: the IdP verifies the subject token;
        this check only keeps a foreign token from ever being sent."""
        try:
            claims = _claims_of(subject_token)
        except (ValueError, IndexError) as exc:
            raise ExchangeError("refused", "MN-07: unreadable subject token") from exc
        if claims.get("azp") != self.client_id:
            raise ExchangeError(
                "refused",
                f"MN-07: a token of another client is not exchanged again ({self.api_audience})",
            )

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        self._own(subject_token)
        form = {
            "grant_type": TOKEN_EXCHANGE,
            "subject_token": subject_token,
            "subject_token_type": ACCESS_TOKEN_TYPE,
            "requested_token_type": ACCESS_TOKEN_TYPE,
            "audience": audience,
            "scope": _scope(audience, self.platform_scopes),
        }
        return await self._request(form, self.client_id, audience, subject)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        if identity in {self.client_id, self.api_audience}:
            raise ExchangeError("refused", "a client of Flow is not a service identity")
        form = {"grant_type": "client_credentials", "scope": _scope(audience, self.platform_scopes)}
        try:
            step = await self._request(form, identity, audience, None)
        except ExchangeError as exc:
            if exc.reason in {"refused", "reauth"} and exc.detail in _LOCKED_ERRORS:
                raise ExchangeError("identity_revoked", "service account not accepted") from exc
            raise
        # FL-14: the token of a service step is issued to the declared
        # account itself, never to another client.
        claims = _claims_of(step.token)
        if claims.get("azp", claims.get("client_id")) != identity:
            raise ExchangeError("refused", "token of another client")
        return step

    def _revocation_url(self) -> str:
        if not self.token_url.endswith("/token"):
            raise DelegationError(
                "unavailable", "no revocation endpoint next to the token endpoint"
            )
        return self.token_url[: -len("token")] + "revoke"

    async def renew(self, refresh_token: str, *, subject: str) -> Renewed:
        """Renewal of a delegation (FL-15, D-09): refresh grant of the offline
        token of ``flow-engine``. The access token must be issued to
        ``flow-engine`` for the person, at most 300 s long (P-01); it is
        only the subject of the exchange that follows and never stored."""
        form = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._client_assertion(self.client_id),
        }
        try:
            answer = await self.http.post(self.token_url, data=form)
        except httpx.HTTPError as exc:
            raise DelegationError("unavailable", type(exc).__name__) from exc
        if answer.status_code >= 500:  # noqa: PLR2004
            raise DelegationError("unavailable", str(answer.status_code))
        try:
            body = answer.json()
        except ValueError as exc:  # also a page in another encoding
            raise DelegationError("unavailable", f"{answer.status_code}, no JSON") from exc
        if answer.status_code >= _HTTP_BAD:
            error = str(body.get("error", "")) if isinstance(body, dict) else ""
            if _session_over(body):
                raise DelegationError("reauth", error[:64])
            # A wrong client key, too many requests or a proxy in between say
            # nothing about the session: the delegation is kept.
            raise DelegationError("unavailable", f"{answer.status_code} {error[:64]}".strip())
        access = body.get("access_token") if isinstance(body, dict) else None
        renewal = body.get("refresh_token") if isinstance(body, dict) else None
        if not isinstance(access, str) or not isinstance(renewal, str):
            raise DelegationError("reauth", "no token pair")
        try:
            claims = _claims_of(access)
        except (ValueError, IndexError) as exc:
            raise DelegationError("reauth", "unreadable access token") from exc
        exp = claims.get("exp")
        if (
            claims.get("azp") != self.client_id
            or claims.get("sub") != subject
            or isinstance(exp, bool)
            or not isinstance(exp, int | float)
            or exp - self.clock() > TOKEN_MAX_S + LEEWAY_S
        ):
            raise DelegationError("reauth", "access token not of flow-engine for the person")
        return Renewed(access, renewal)

    async def revoke(self, refresh_token: str) -> None:
        """RFC 7009 revocation of an offline token at the end of a delegation."""
        form = {
            "token": refresh_token,
            "token_type_hint": REFRESH_TOKEN_TYPE,
            "client_id": self.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._client_assertion(self.client_id),
        }
        try:
            answer = await self.http.post(self._revocation_url(), data=form)
        except httpx.HTTPError as exc:
            raise DelegationError("unavailable", type(exc).__name__) from exc
        if answer.status_code >= _HTTP_BAD:
            raise DelegationError("unavailable", str(answer.status_code))

    async def redeem_code(
        self, code: str, *, verifier: str, redirect_uri: str, nonce: str
    ) -> SignedIn:
        """The code of a delegation grant (FL-15, ADR 0139): authorization
        code grant of ``flow-engine`` with the PKCE verifier and
        ``private_key_jwt``. The ID token names the person and the sign-in
        time; it must be signed by the issuer for ``flow-engine`` and carry
        the nonce of this grant. The refresh token must be an offline one:
        a delegation outlives the session it was granted in."""
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "client_id": self.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._client_assertion(self.client_id),
        }
        try:
            answer = await self.http.post(self.token_url, data=form)
        except httpx.HTTPError as exc:
            raise DelegationError("unavailable", type(exc).__name__) from exc
        if answer.status_code >= 500:  # noqa: PLR2004
            raise DelegationError("unavailable", str(answer.status_code))
        try:
            body = answer.json()
        except json.JSONDecodeError as exc:
            raise DelegationError("unavailable", "no JSON") from exc
        if answer.status_code >= _HTTP_BAD or not isinstance(body, dict):
            error = str(body.get("error", "")) if isinstance(body, dict) else ""
            raise DelegationError("invalid", f"code refused: {error[:64]}")
        id_token, renewal = body.get("id_token"), body.get("refresh_token")
        if not isinstance(id_token, str) or not isinstance(renewal, str):
            raise DelegationError("invalid", "no ID token or no refresh token")
        if "offline_access" not in str(body.get("scope") or "").split():
            raise DelegationError("invalid", "the sign-in granted no offline session")
        claims = await self._id_claims(id_token, nonce)
        return SignedIn(check_subject(claims["sub"]), float(claims["auth_time"]), renewal)

    async def _signed(self, raw: str) -> dict[str, Any]:
        """The claims of a token the issuer's key signed; ``TokenError`` or
        ``ValueError`` otherwise."""
        head_b64, body_b64, sig_b64 = raw.split(".")
        header = json.loads(_unpadded(head_b64))
        claims = _claims_of(raw)
        alg = header.get("alg") if isinstance(header, dict) else None
        if not isinstance(alg, str) or alg not in self.mapping.algorithms & ALGORITHMS:
            raise TokenError("algorithm not allowed")
        key = await self.keys(str(header.get("kid", "")))
        if key is None:
            raise TokenError("unknown key")
        check_signature(alg, key, _unpadded(sig_b64), f"{head_b64}.{body_b64}".encode("ascii"))
        return claims

    async def _id_claims(self, raw: str, nonce: str) -> dict[str, Any]:
        """Signature, issuer, audience and ``azp`` (``flow-engine``), lifetime,
        nonce and a numeric ``auth_time`` of an ID token."""
        try:
            claims = await self._signed(raw)
        except (TokenError, ValueError, UnicodeDecodeError) as exc:
            raise DelegationError("invalid", f"ID token: {exc}") from exc
        except KeysUnavailableError as exc:
            raise DelegationError("unavailable", str(exc)) from exc
        now = self.clock()
        aud = claims.get("aud")
        audiences = aud if isinstance(aud, list) else [aud]
        exp: Any = claims.get("exp")
        auth_time = claims.get("auth_time")
        checks = (
            ("issuer", claims.get("iss") == self.issuer),
            (
                "audience",
                self.client_id in audiences
                and claims.get("azp", self.client_id) == self.client_id
                and (len(audiences) == 1 or "azp" in claims),
            ),
            ("type", claims.get("typ", "ID") == "ID"),
            ("expired", _number(exp) and exp + LEEWAY_S >= now),
            ("nonce", claims.get("nonce") == nonce),
            ("auth_time", _number(auth_time)),
        )
        for problem, ok in checks:
            if not ok:
                raise DelegationError("invalid", f"ID token: {problem}")
        try:
            check_subject(claims.get("sub"))
        except DelegationError as exc:
            raise DelegationError("invalid", "ID token: subject") from exc
        return claims

    async def redeem_trial_code(
        self, code: str, *, verifier: str, redirect_uri: str, nonce: str, subject: str
    ) -> TrialToken:
        """The code of the silent sign-in of a test run (FL-05, FL-15
        exception; ADR 0179): authorization code grant of ``flow-engine`` with
        the PKCE verifier and ``private_key_jwt``, scope ``openid`` only.

        The ID token must be the issuer's for ``flow-engine`` with the nonce of
        the start and name ``subject``, the person of the console session. The
        access token must be the issuer's, issued to ``flow-engine`` for the
        same person, with at most one audience (SE-02), no ``offline_access``
        and at most :data:`TOKEN_MAX_S` long (P-01). It is only the subject of
        the exchange per step, whose answer :meth:`_check` checks for
        administration roles (SE-03), as for the renewal of a delegation.
        An offline session is refused and its refresh token revoked (sicherheit
        1.10); any other refresh token is dropped here. Raises
        :class:`ExchangeError` ``refused`` or ``unavailable``."""
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "client_id": self.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._client_assertion(self.client_id),
        }
        try:
            answer = await self.http.post(self.token_url, data=form)
        except httpx.HTTPError as exc:
            raise ExchangeError("unavailable", type(exc).__name__) from exc
        if answer.status_code >= 500:  # noqa: PLR2004
            raise ExchangeError("unavailable", str(answer.status_code))
        try:
            body = answer.json()
        except json.JSONDecodeError as exc:
            raise ExchangeError("unavailable", "no JSON") from exc
        if answer.status_code >= _HTTP_BAD or not isinstance(body, dict):
            error = str(body.get("error", "")) if isinstance(body, dict) else ""
            raise ExchangeError("refused", error[:64] or str(answer.status_code))
        access, id_token = body.get("access_token"), body.get("id_token")
        renewal = body.get("refresh_token")
        if await self._offline(body, access, renewal):
            raise ExchangeError("refused", "an offline session is never kept for a test run")
        if not isinstance(access, str) or not isinstance(id_token, str):
            raise ExchangeError("refused", "no access token or no ID token")
        try:
            claims = await self._id_claims(id_token, nonce)
        except DelegationError as exc:
            reason = "unavailable" if exc.reason == "unavailable" else "refused"
            raise ExchangeError(reason, str(exc)) from exc
        if claims.get("sub") != subject:
            raise ExchangeError("refused", "ID token of another person")
        return TrialToken(access, subject, await self._trial_access(access, subject))

    async def _offline(self, body: Mapping[str, Any], access: object, renewal: object) -> bool:
        """Whether the answer carries an offline session; its refresh token is
        then revoked at once, never kept (sicherheit 1.10)."""
        scopes = str(body.get("scope") or "").split()
        offline = OFFLINE_SCOPE in scopes
        for raw in (access, renewal):
            if not isinstance(raw, str):
                continue
            try:
                claims = _claims_of(raw)
            except (ValueError, IndexError, UnicodeDecodeError):
                continue
            offline |= claims.get("typ") == "Offline"
            offline |= OFFLINE_SCOPE in str(claims.get("scope") or "").split()
        if offline and isinstance(renewal, str):
            try:
                await self.revoke(renewal)
            except DelegationError as exc:
                _log.warning("offline token of a test run not revoked: %s", exc.reason)
        return offline

    async def _trial_access(self, raw: str, subject: str) -> float:
        """The checks of the access token of a test run; its expiry."""
        try:
            claims = await self._signed(raw)
        except (TokenError, ValueError, IndexError, UnicodeDecodeError) as exc:
            raise ExchangeError("refused", f"access token: {exc}") from exc
        except KeysUnavailableError as exc:
            raise ExchangeError("unavailable", str(exc)) from exc
        aud = claims.get("aud")
        audiences = [] if aud is None else aud if isinstance(aud, list) else [aud]
        exp: Any = claims.get("exp")
        now = self.clock()
        checks = (
            ("issuer", claims.get("iss") == self.issuer),
            ("client", claims.get("azp") == self.client_id),
            ("subject", claims.get("sub") == subject),
            ("type", claims.get("typ", "Bearer") == "Bearer"),
            ("audience", len(audiences) <= 1),  # SE-02
            ("expired", _number(exp) and exp + LEEWAY_S >= now),
            ("lifetime", _number(exp) and exp - now <= TOKEN_MAX_S + LEEWAY_S),  # P-01
        )
        for problem, ok in checks:
            if not ok:
                raise ExchangeError("refused", f"access token: {problem}")
        return float(exp)

    async def own_token(self) -> str:
        """Client credentials token of the client itself, for the reads of
        the directory reconciliation (ADR 0061); never handed to a worker.
        Raises :class:`UnknownClientError` when the IdP has no such client."""
        form = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._client_assertion(self.client_id),
        }
        try:
            answer = await self.http.post(self.token_url, data=form)
        except httpx.HTTPError as exc:
            raise ExchangeError("unavailable", type(exc).__name__) from exc
        if answer.status_code >= _HTTP_BAD:
            kind = UnknownClientError if _client_unknown(answer) else ExchangeError
            raise kind("refused", str(answer.status_code))
        body = answer.json()
        if not isinstance(body, dict) or not isinstance(body.get("access_token"), str):
            raise ExchangeError("refused", "no access token")
        return str(body["access_token"])


class SubjectSource(Protocol):
    async def subject(self, run_id: int) -> str | None: ...


@dataclass(frozen=True)
class StepCredentials:
    """What a worker hands the provider: bearer token and context assertion,
    or ``refused`` with the reason (the step is not sent)."""

    token: str | None = field(default=None, repr=False)
    context: str | None = field(default=None, repr=False)
    refused: str | None = None


def _subject_of(token: str) -> str:
    body = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    return str(claims.get("sub", ""))


class ServiceEntries(Protocol):
    """``provider`` to ``(audience, admitted callers)`` of the entries that
    offer service identities only (:class:`platform_catalog.ServiceTargets`)."""

    def get(self, provider: str) -> tuple[str, frozenset[str]] | None: ...

    def admits(self, provider: str, account: str) -> bool: ...


@dataclass
class StepAuth:
    # provider -> audience; live in flow-control (ADR 0196).
    resources: Mapping[str, str]
    exchange: StepTokenSource | None
    assertions: ContextAssertions | None
    vault: SubjectSource | None
    # Delegation flow.run with renewal per step (FL-15, ADR 0137); when set
    # it replaces the custody of the start token for person runs.
    delegations: DelegationVault | None = None
    # The accounts Flow declares (ADR 0169); None outside the platform.
    declared: DeclaredAccounts | None = None
    # Tokens of test runs from the silent sign-in (ADR 0179); None: a step of
    # a test run gets no token.
    trials: TrialCustody | None = None
    # Entries that offer service identities only (ADR 0239): provider to
    # (audience, callers the entry admits). Kept apart from ``resources``:
    # a service run gets a token for them only as an admitted account, a
    # person run and a test run none.
    service_targets: ServiceEntries | None = None

    async def _delegated(self, run_id: int, audience: str) -> str:
        assert self.delegations is not None  # noqa: S101 - checked by the caller
        try:
            return await self.delegations.subject(run_id, audience)
        except DelegationError as exc:
            reason = {
                "identity_revoked": "identity_revoked",
                "restore_revoked": "restore_revoked",
                "reauth": "reauth",
                "delegation_required": "reauth",
                "unavailable": "unavailable",
            }.get(exc.reason, "refused")
            raise ExchangeError(reason, exc.reason) from exc

    @staticmethod
    def acts_as(run_as: dict[str, Any], identity: tuple[str, str] | None) -> bool:
        """The run record decides (FL-14, D-06): a person run takes person
        steps, a service run the steps of exactly its declared account."""
        if identity is None:
            return True
        kind, subject = identity
        if run_as.get("mode") in ("caller", "owner"):
            # A run as the owner is a person run of the owner (ADR 0214).
            return kind == "person" and bool(subject)
        return kind == "service" and run_as.get("identity") == subject

    async def _token(
        self, run_id: int, run_as: dict[str, Any], audience: str, exchange: StepTokenSource
    ) -> StepToken:
        if run_as.get("mode") in ("caller", "owner") and self.delegations is not None:
            subject_token = await self._delegated(run_id, audience)
            return await exchange.for_caller(
                subject_token, audience, subject=_subject_of(subject_token)
            )
        if run_as.get("mode") == "caller":
            subject = await self.vault.subject(run_id) if self.vault is not None else None
            if subject is None:
                raise ExchangeError("reauth", "no subject token")
            return await exchange.for_caller(subject, audience, subject=_subject_of(subject))
        if run_as.get("mode") == "owner":
            # The owner's runs exist only with the delegation (ADR 0214).
            raise ExchangeError("reauth", "no delegation for a run as the owner")
        identity = run_as.get("identity")
        if run_as.get("mode") != "service" or not isinstance(identity, str) or not identity:
            raise ExchangeError("refused", "run identity without a token source")
        return await exchange.for_service(identity, audience)

    def _service_audience(self, provider: str, run_as: dict[str, Any]) -> str | None:
        """The audience of a service-only entry for a service run whose account
        the entry admits (ADR 0239); None for every other run and account."""
        found = self.service_targets.get(provider) if self.service_targets is not None else None
        account = run_as.get("identity")
        if (
            found is None
            or run_as.get("mode") != "service"
            or not isinstance(account, str)
            or account not in found[1]
        ):
            return None
        return found[0]

    async def for_step(  # noqa: PLR0913, PLR0911 - the facts of one call, one return per outcome
        self,
        *,
        provider: str,
        trust: str,
        run_as: dict[str, Any],
        run_id: int,
        workflow: str,
        digest: str,
        scope: str,
        until: float,
        identity: tuple[str, str] | None = None,
        service_entries: bool = False,
    ) -> StepCredentials:
        """``identity`` is ``(identity_kind, subject)`` of the run record; a
        person step gets a token of that person only (FLO-27-A2).
        ``service_entries`` True includes the entries that offer service
        identities only (ADR 0239). Only the claim of a step, after the link
        gate ran, passes it; every other caller (a delivery, a compensation,
        a caller that forgets it) gets no token for such an entry."""
        audience = self.resources.get(provider)
        if audience is None and service_entries:
            audience = self._service_audience(provider, run_as)
        if audience is None:
            return StepCredentials()
        if run_as.get("mode") != "service" and trust == "external":
            return StepCredentials(refused="identity")  # SE-93
        if not self.acts_as(run_as, identity):
            return StepCredentials(refused="identity")
        account = run_as.get("identity") if run_as.get("mode") == "service" else None
        if self.declared is not None and account not in (None, *self.declared.accounts):
            # PLT-15: an account the manifest does not declare gets no token.
            return StepCredentials(refused="identity")
        if self.exchange is None or self.assertions is None:
            return StepCredentials(refused="token")
        try:
            step = await self._token(run_id, run_as, audience, self.exchange)
            if (
                identity is not None
                and identity[0] == "person"
                and (self.delegations is not None or step.subject)
                and step.subject != identity[1]
            ):
                # The delegation is held per run subject (FL-15): never a call
                # as someone else, whatever the source handed out. Without the
                # delegation the same holds whenever the token names a subject.
                raise ExchangeError("refused", "token of another person")
        except ExchangeError as exc:
            if exc.reason in {"reauth", "identity_revoked", "restore_revoked"}:
                return StepCredentials(refused=exc.reason)
            if exc.reason == "unavailable":
                return StepCredentials(refused="token_unavailable")
            return StepCredentials(refused="token")
        context = self.assertions.issue(
            audience=audience,
            subject=step.subject,
            workflow=workflow,
            digest=digest,
            scope=scope,
            bearer=step.token,
            until=min(until, step.expires),
        )
        return StepCredentials(token=step.token, context=context)

    async def for_trial(  # noqa: PLR0911, PLR0913 - the facts of one call, one return per outcome
        self,
        trial: str,
        *,
        provider: str,
        trust: str,
        identity: tuple[str, str],
        workflow: str,
        digest: str,
        scope: str,
        until: float,
    ) -> StepCredentials:
        """Token and context assertion of a step of the test run ``trial``
        (FL-05, FL-15 exception; ADR 0179). The checks of :meth:`for_step`
        without a run: ``identity`` is ``(kind, subject)`` of the step. A person
        step gets the held token of the test run's person exchanged for exactly
        its audience, and only while the test run holds it; an ``external``
        provider gets no person token (SE-93). A service step takes the token
        of its declared account as in a run. No run record is read. The
        context assertion says ``ty_mode: test`` (ADR 0180)."""
        audience = self.resources.get(provider)
        if audience is None:
            return StepCredentials()
        kind, subject = identity
        holder = self.trials.holder(trial) if self.trials is not None else None
        if holder is None:
            return StepCredentials(refused="reauth")
        if kind == "person" and (trust == "external" or subject != holder):
            return StepCredentials(refused="identity")
        if kind not in ("person", "service") or not subject:
            return StepCredentials(refused="identity")
        if (
            kind == "service"
            and self.declared is not None
            and subject not in self.declared.accounts
        ):
            return StepCredentials(refused="identity")  # PLT-15
        if self.exchange is None or self.assertions is None or self.trials is None:
            return StepCredentials(refused="token")
        try:
            if kind == "person":
                held = self.trials.token(trial, subject=subject)
                step = await self.exchange.for_caller(held, audience, subject=subject)
                if step.subject != subject:
                    raise ExchangeError("refused", "token of another person")
            else:
                step = await self.exchange.for_service(subject, audience)
        except ExchangeError as exc:
            if exc.reason in {"reauth", "identity_revoked"}:
                return StepCredentials(refused=exc.reason)
            if exc.reason == "unavailable":
                return StepCredentials(refused="token_unavailable")
            return StepCredentials(refused="token")
        context = self.assertions.issue(
            audience=audience,
            subject=step.subject,
            workflow=workflow,
            digest=digest,
            scope=scope,
            bearer=step.token,
            until=min(until, step.expires),
            mode=TEST_MODE,
        )
        return StepCredentials(token=step.token, context=context)


AsyncKeys = Callable[[str], Awaitable[Any]]
