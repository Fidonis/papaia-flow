"""Test issuer for the console sign-in: code flow with PKCE, refresh, RP-initiated
logout and back-channel logout, in memory. Tests only; never part of an image.

The issuer knows one client, ``flow-console``, which authenticates with
``private_key_jwt`` (ES256) under a key the test hands in. Persons sign in on a
small form; a second authorization with the issuer's session cookie needs no
form (single sign-on). The client may ask for ``aud-flow`` and, while
``decision_scope`` is set (``flow-console`` among the decision clients), for
``flow:approval.decide``; any other scope is refused with ``invalid_scope``,
as Keycloak does. The access token carries the scope asked for. A refresh
token is good for one use, as in a realm with ``revokeRefreshToken`` and reuse
0: a second use is refused and ends the session of the client, so the tokens
of the first use renew nothing any more. Ending the
session at ``/logout`` (in the browser, or from the client's server with its
refresh token and client authentication) sends a logout token to the client's
back-channel address through ``deliver``.

With ``engine_jwks`` the issuer knows ``flow-engine`` too, for the silent
sign-in of a test run (ADR 0179): ``prompt=none`` answers a code with the
issuer session, else ``error=login_required``; the code gives an access token
of ``flow-engine`` (no audience), an ID token with ``auth_time`` and a refresh
token, an offline one with ``engine_offline``. ``/revoke`` records
revocations.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from html import escape
from typing import Any
from urllib.parse import parse_qsl, urlencode

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from papaia_flow_services.oidc import TokenError, check_signature, public_key

ISSUER = "https://issuer.console.test/realms/papaia"
CLIENT = "flow-console"
ENGINE = "flow-engine"
DECISION_SCOPE = "flow:approval.decide"
SIGN_IN_SCOPE = "openid aud-flow"
SSO_COOKIE = "issuer_sso"
BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"


@dataclass(frozen=True)
class Person:
    sub: str
    name: str
    roles: tuple[str, ...]


PERSONS = {
    # Anna holds a role of Studio too: the switcher shows Flow and Studio (FLO-02-A2).
    "anna": Person("u-anna", "Anna Albrecht", ("flow-member", "flow-author", "studio-member")),
    "carla": Person("u-carla", "Carla Conrad", ("offline_access",)),
    # Ben is a second person with a role of Flow: he decides Anna's approvals.
    "ben": Person("u-ben", "Ben Berger", ("flow-member",)),
    # Dana administers Flow: the pages of "Verwaltung" (FLOW-063) and the
    # technical details of a run (FLOW-066).
    "dana": Person("u-dana", "Dana Dietrich", ("flow-member", "flow-admin")),
}


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _num(n: int) -> str:
    return b64(n.to_bytes((n.bit_length() + 7) // 8, "big"))


@dataclass
class Grant:
    person: Person
    challenge: str
    redirect_uri: str
    nonce: str
    sid: str
    scope: str = SIGN_IN_SCOPE
    client: str = CLIENT


@dataclass
class ConsoleIssuer:
    """``console_jwks``: the public JWKS of the console's client key."""

    console_jwks: dict[str, Any]
    redirect_uri: str
    backchannel_uri: str = ""
    issuer: str = ISSUER
    base_url: str = ISSUER
    lifetime: int = 300
    # Idle time of the issuer session: ``refresh_expires_in`` of every answer.
    idle: int = 1800
    # Seconds a renewal takes, so that requests at the same time overlap.
    renewal_s: float = 0.0
    # False: the end-session endpoint refuses a sign-out from the server.
    server_logout: bool = True
    # False: flow-console is not among the decision clients of the realm.
    decision_scope: bool = True
    clock: Callable[[], float] = time.time
    deliver: Callable[[str, str], Awaitable[None]] | None = None
    # flow-engine (silent sign-in of a test run): its public JWKS and redirect.
    engine_jwks: dict[str, Any] | None = None
    engine_redirect: str = ""
    # True: the sign-in at flow-engine grants an offline session.
    engine_offline: bool = False
    # Set: every authorization of flow-engine ends with this error.
    engine_error: str = ""
    revocations: list[dict[str, str]] = field(default_factory=list)
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(public_exponent=65537, key_size=2048)
    )
    kid: str = "issuer-1"
    authorize_requests: list[dict[str, str]] = field(default_factory=list)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    logouts: list[dict[str, str]] = field(default_factory=list)
    server_logouts: list[dict[str, str]] = field(default_factory=list)
    _codes: dict[str, Grant] = field(default_factory=dict)
    _refresh: dict[str, Grant] = field(default_factory=dict)
    # Refresh tokens already used, with the session they belong to.
    _used: dict[str, str] = field(default_factory=dict)
    _sso: dict[str, tuple[Person, str]] = field(default_factory=dict)
    _seen_assertions: set[str] = field(default_factory=set)

    # -- tokens -------------------------------------------------------------------

    def sign(self, claims: dict[str, Any], typ: str = "JWT") -> str:
        head = b64(json.dumps({"alg": "RS256", "kid": self.kid, "typ": typ}).encode())
        body = b64(json.dumps(claims).encode())
        sig = self.key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{head}.{body}.{b64(sig)}"

    def jwks(self) -> dict[str, Any]:
        pub = self.key.public_key().public_numbers()
        jwk = {"kty": "RSA", "kid": self.kid, "use": "sig", "alg": "RS256"}
        return {"keys": [jwk | {"n": _num(pub.n), "e": _num(pub.e)}]}

    def access_token(self, grant: Grant, lifetime: int | None = None) -> str:
        now = int(self.clock())
        return self.sign(
            {
                "iss": self.issuer,
                "sub": grant.person.sub,
                "aud": ["flow"],
                "azp": CLIENT,
                "typ": "Bearer",
                "iat": now,
                "exp": now + (lifetime or self.lifetime),
                "sid": grant.sid,
                "person_id": "P-" + grant.person.sub,
                "preferred_username": grant.person.sub,
                "scope": grant.scope,
                "realm_access": {"roles": list(grant.person.roles)},
            }
        )

    def id_token(self, grant: Grant, **override: Any) -> str:
        now = int(self.clock())
        claims = {
            "iss": self.issuer,
            "sub": grant.person.sub,
            "aud": CLIENT,
            "azp": CLIENT,
            "typ": "ID",
            "iat": now,
            "exp": now + self.lifetime,
            "nonce": grant.nonce,
            "sid": grant.sid,
            "name": grant.person.name,
            "realm_access": {"roles": list(grant.person.roles)},
        } | override
        return self.sign({k: v for k, v in claims.items() if v is not None})

    def logout_token(self, *, sid: str | None = None, sub: str | None = None, **extra: Any) -> str:
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": CLIENT,
            "iat": int(self.clock()),
            "jti": secrets.token_hex(8),
            "events": {BACKCHANNEL_EVENT: {}},
        }
        if sid is not None:
            claims["sid"] = sid
        if sub is not None:
            claims["sub"] = sub
        return self.sign(claims | extra, typ="logout+jwt")

    def session_of(self, person: str) -> str:
        """The issuer session id of ``person``'s current sign-in."""
        for found, sid in self._sso.values():
            if found.sub == PERSONS[person].sub:
                return sid
        raise KeyError(person)

    # -- client authentication ----------------------------------------------------

    def _client_ok(self, form: dict[str, str]) -> bool:
        client = form.get("client_id")
        jwks = {CLIENT: self.console_jwks, ENGINE: self.engine_jwks}.get(str(client))
        if jwks is None or form.get("client_assertion_type") != (
            "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
        ):
            return False
        assertion = form.get("client_assertion", "")
        try:
            head_b64, body_b64, sig_b64 = assertion.split(".")
            header = json.loads(_unb64(head_b64))
            claims = json.loads(_unb64(body_b64))
            jwk = next(k for k in jwks["keys"] if k.get("kid") == header.get("kid"))
            key = public_key(jwk)
            if not isinstance(key, ec.EllipticCurvePublicKey) or header.get("alg") != "ES256":
                return False
            check_signature("ES256", key, _unb64(sig_b64), f"{head_b64}.{body_b64}".encode())
        except (ValueError, StopIteration, TokenError, KeyError):
            return False
        fresh = claims.get("jti") not in self._seen_assertions
        self._seen_assertions.add(str(claims.get("jti")))
        return (
            fresh
            and claims.get("iss") == client
            and claims.get("sub") == client
            and claims.get("aud") == self.issuer
            and int(claims.get("exp", 0)) >= self.clock()
        )

    # -- endpoints ----------------------------------------------------------------

    async def discovery(self, _request: Request) -> Response:
        return JSONResponse(
            {
                "issuer": self.issuer,
                "authorization_endpoint": self.base_url + "/authorize",
                "token_endpoint": self.base_url + "/token",
                "jwks_uri": self.base_url + "/jwks",
                "end_session_endpoint": self.base_url + "/logout",
            }
        )

    async def keys(self, _request: Request) -> Response:
        return JSONResponse(self.jwks())

    def _issue_code(self, person: Person, params: dict[str, str], sid: str) -> Response:
        code = secrets.token_urlsafe(24)
        self._codes[code] = Grant(
            person,
            params["code_challenge"],
            params["redirect_uri"],
            params.get("nonce", ""),
            sid,
            " ".join(params.get("scope", "").split()),
            params.get("client_id", CLIENT),
        )
        query = urlencode({"code": code, "state": params.get("state", "")})
        return RedirectResponse(params["redirect_uri"] + "?" + query, status_code=302)

    def _engine_authorize(self, request: Request, params: dict[str, str]) -> Response:
        """``flow-engine``: the silent sign-in of a test run (``prompt=none``)."""
        if (
            self.engine_jwks is None
            or params.get("redirect_uri") != self.engine_redirect
            or params.get("response_type") != "code"
            or params.get("code_challenge_method") != "S256"
            or not params.get("code_challenge")
        ):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        state = params.get("state", "")
        if not set(params.get("scope", "").split()) <= {"openid", "offline_access"}:
            error = "invalid_scope"
        elif self.engine_error:
            error = self.engine_error
        else:
            known = self._sso.get(request.cookies.get(SSO_COOKIE, ""))
            if known is not None:
                return self._issue_code(known[0], params, known[1])
            error = "login_required" if params.get("prompt") == "none" else "interaction_required"
        query = urlencode({"error": error, "state": state})
        return RedirectResponse(self.engine_redirect + "?" + query, status_code=302)

    def _engine_tokens(self, grant: Grant) -> dict[str, Any]:
        now = int(self.clock())
        scope = grant.scope + (" offline_access" if self.engine_offline else "")
        common = {"iss": self.issuer, "sub": grant.person.sub, "azp": ENGINE, "iat": now}
        return {
            "access_token": self.sign(
                common
                | {"typ": "Bearer", "exp": now + self.lifetime, "sid": grant.sid, "scope": scope}
            ),
            "id_token": self.sign(
                common
                | {
                    "aud": ENGINE,
                    "typ": "ID",
                    "exp": now + self.lifetime,
                    "nonce": grant.nonce,
                    "sid": grant.sid,
                    "auth_time": now - 60,
                }
            ),
            "refresh_token": self.sign(
                common
                | {
                    "aud": self.issuer,
                    "typ": "Offline" if self.engine_offline else "Refresh",
                    "jti": secrets.token_hex(8),
                }
            ),
            "token_type": "Bearer",
            "expires_in": self.lifetime,
            "scope": scope,
        }

    async def revoke(self, request: Request) -> Response:
        form = dict(parse_qsl((await request.body()).decode()))
        if not self._client_ok(form):
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        self.revocations.append({"client_id": form["client_id"], "token": form.get("token", "")})
        return Response(status_code=200)

    async def authorize(self, request: Request) -> Response:
        params = dict(request.query_params)
        self.authorize_requests.append(params)
        if params.get("client_id") == ENGINE:
            return self._engine_authorize(request, params)
        if (
            params.get("client_id") != CLIENT
            or params.get("redirect_uri") != self.redirect_uri
            or params.get("response_type") != "code"
            or params.get("code_challenge_method") != "S256"
            or not params.get("code_challenge")
            or "openid" not in params.get("scope", "").split()
        ):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        allowed = {"openid", "aud-flow"} | ({DECISION_SCOPE} if self.decision_scope else set())
        if not set(params["scope"].split()) <= allowed:
            query = urlencode({"error": "invalid_scope", "state": params.get("state", "")})
            return RedirectResponse(self.redirect_uri + "?" + query, status_code=302)
        known = self._sso.get(request.cookies.get(SSO_COOKIE, ""))
        if known is not None:
            return self._issue_code(known[0], params, known[1])
        hidden = "".join(
            f'<input type="hidden" name="{escape(k)}" value="{escape(v)}">'
            for k, v in params.items()
        )
        buttons = "".join(
            f'<button name="person" value="{key}">{escape(p.name)}</button>'
            for key, p in PERSONS.items()
        )
        page = (
            "<!doctype html><title>Sign in</title><h1>Sign in</h1>"
            f'<form method="post" action="{self.base_url}/authorize">{hidden}{buttons}</form>'
        )
        return HTMLResponse(page)

    async def sign_in(self, request: Request) -> Response:
        form = dict(parse_qsl((await request.body()).decode()))
        person = PERSONS.get(form.pop("person", ""))
        if person is None or form.get("redirect_uri") != self.redirect_uri:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        cookie, sid = secrets.token_urlsafe(16), secrets.token_hex(12)
        self._sso[cookie] = (person, sid)
        answer = self._issue_code(person, form, sid)
        answer.set_cookie(SSO_COOKIE, cookie, httponly=True, samesite="lax")
        return answer

    def _tokens(self, grant: Grant, *, with_id: bool) -> dict[str, Any]:
        refresh = secrets.token_urlsafe(32)
        self._refresh[refresh] = grant
        out: dict[str, Any] = {
            "access_token": self.access_token(grant),
            "token_type": "Bearer",
            "expires_in": self.lifetime,
            "refresh_token": refresh,
            "refresh_expires_in": self.idle,
        }
        if with_id:
            out["id_token"] = self.id_token(grant)
        return out

    async def token(self, request: Request) -> Response:  # noqa: PLR0911 - one answer per grant
        form = dict(parse_qsl((await request.body()).decode()))
        self.token_requests.append(form)
        if not self._client_ok(form):
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        if form.get("grant_type") == "authorization_code":
            grant = self._codes.pop(form.get("code", ""), None)
            verifier = form.get("code_verifier", "")
            if (
                grant is None
                or grant.client != form.get("client_id")
                or grant.redirect_uri != form.get("redirect_uri")
                or b64(hashlib.sha256(verifier.encode()).digest()) != grant.challenge
            ):
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            if grant.client == ENGINE:
                return JSONResponse(self._engine_tokens(grant))
            return JSONResponse(self._tokens(grant, with_id=True))
        if form.get("grant_type") == "refresh_token":
            token = form.get("refresh_token", "")
            grant = self._refresh.pop(token, None)
            if grant is not None:
                self._used[token] = grant.sid
            await asyncio.sleep(self.renewal_s)
            if grant is None and token in self._used:
                # Keycloak: "Maximum allowed refresh token reuse exceeded"; the
                # client leaves the session, whatever tokens it holds.
                sid = self._used[token]
                self._refresh = {r: g for r, g in self._refresh.items() if g.sid != sid}
            alive = grant is not None and any(sid == grant.sid for _, sid in self._sso.values())
            if grant is None or not alive:
                return JSONResponse({"error": "invalid_grant"}, status_code=400)
            return JSONResponse(self._tokens(grant, with_id=False))
        return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

    async def end_session(self, sid: str, sub: str) -> None:
        """End the issuer session ``sid`` and tell the console (back channel)."""
        self._sso = {c: v for c, v in self._sso.items() if v[1] != sid}
        self._refresh = {r: g for r, g in self._refresh.items() if g.sid != sid}
        if self.deliver is not None and self.backchannel_uri:
            await self.deliver(self.backchannel_uri, self.logout_token(sid=sid, sub=sub))

    async def logout(self, request: Request) -> Response:
        params = dict(request.query_params)
        self.logouts.append(params)
        known = self._sso.get(request.cookies.get(SSO_COOKIE, ""))
        if known is not None:
            await self.end_session(known[1], known[0].sub)
        target = params.get("post_logout_redirect_uri", "")
        answer: Response = (
            RedirectResponse(target, status_code=302)
            if target
            else HTMLResponse("<!doctype html><title>Signed out</title><p>Signed out</p>")
        )
        answer.delete_cookie(SSO_COOKIE)
        return answer

    async def logout_from_server(self, request: Request) -> Response:
        """End the session of a refresh token for an authenticated client."""
        form = dict(parse_qsl((await request.body()).decode()))
        self.server_logouts.append(form)
        if not self.server_logout:
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        if not self._client_ok(form):
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        grant = self._refresh.get(form.get("refresh_token", ""))
        if grant is None:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        await self.end_session(grant.sid, grant.person.sub)
        return Response(status_code=204)

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route("/.well-known/openid-configuration", self.discovery),
                Route("/jwks", self.keys),
                Route("/authorize", self.authorize, methods=["GET"]),
                Route("/authorize", self.sign_in, methods=["POST"]),
                Route("/token", self.token, methods=["POST"]),
                Route("/revoke", self.revoke, methods=["POST"]),
                Route("/logout", self.logout, methods=["GET"]),
                Route("/logout", self.logout_from_server, methods=["POST"]),
            ]
        )
