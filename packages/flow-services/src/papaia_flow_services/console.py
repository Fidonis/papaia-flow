"""Sign-in of persons to the console: flow-api as backend for frontend (FL-01, FL-12, ADR 0147).

The console (``apps/console``) talks only to flow-api under its own origin.
flow-api runs the authorization code flow of the client ``flow-console``
(PKCE ``S256``, client authentication ``private_key_jwt``, scope ``openid
aud-flow``; the default scopes come from the realm) and keeps the tokens
server-side. The browser holds the cookie ``__Host-flow_session`` only
(``Secure``, ``HttpOnly``, ``SameSite=Lax``, path ``/``); no token ever
reaches it (FLO-01-A4, PLT-29-A2).

The gateway puts the console in front of the API:

* ``/auth/login``, ``/auth/callback``, ``/auth/session``, ``/auth/logout``
  and ``/auth/backchannel-logout`` are the sign-in routes; ``/auth/tasks``
  is 'Meine Aufgaben' of the session: one list from Flow, Data and Studio
  (:mod:`console_tasks`, FL-23);
* a call to ``/api/`` or ``/mcp/`` with the session cookie and without an
  ``Authorization`` header reaches the API with the person's access token
  (audience ``flow``); the API checks the rights as for every other bearer
  token. A writing call needs the synchronizer token of the session in
  ``X-Flow-CSRF`` and the console's origin (``Origin`` or
  ``Sec-Fetch-Site: same-origin``). A request with its own bearer token
  passes unchanged;
* every other path is a page of the console: without a session it leads to
  the sign-in, with a session it is the kit's frame with the console's
  bundle (or flow-api's own help and specimen page) in ``main``, under the
  console's content policy (403 for a person without a ``flow-*`` role,
  whom the frame shows "Kein Zugang"; :mod:`console_shell`, ADR 0148);
* ``POST /auth/decision`` decides an approval or form step (FLO-09, FLO-10-A4):
  the decision of the page is kept server-side and the browser is sent to
  the identity provider once more, with the scope ``flow:approval.decide``
  added to ``openid aud-flow``. The callback redeems the code, checks that
  the token is the same person's and carries the scope, sends the one
  decision to the API with it and forgets the tokens; the page reads the
  result once at ``GET /auth/decision/<id>``. The session's own token never
  carries the scope (SE-48 b), and the API accepts a token with it on the
  decision alone;
* ``POST /auth/test-run`` starts a test run (FL-05, FLO-06; ADR 0179): the
  request of the page is kept server-side and the browser is sent once to the
  identity provider for ``flow-engine`` with ``prompt=none``, scope
  ``openid``, PKCE ``S256``, ``state`` and ``nonce``. The answer comes back at
  ``/auth/test-run/callback`` without a sign-in page; flow-api checks state and
  session and hands the code and the verifier to flow-control, which redeems
  it with the key of ``flow-engine`` and holds the token for the test run
  (:mod:`trial_sign_in`). The console's client never holds a token of
  ``flow-engine``. The test run then goes to the API with the session's token,
  flow-control drops the held token, and the page reads the result once at
  ``GET /auth/test-run/<id>``. ``login_required`` or ``interaction_required``
  asks the person to sign in again and starts nothing;
* ``/_kit/<kit version>/…`` are the stylesheet, script, symbols and fonts of
  the vendored kit, and ``POST /_kit/sidebar``, ``/_kit/appearance`` and
  ``/_kit/language`` the forms of the frame (``pk_csrf`` and the console's
  origin; ``303`` back to the page of the console they came from).

Signing out deletes the session and ends the session at the identity
provider from the server: a ``POST`` of the refresh token to the end-session
endpoint with the client authentication. Only if the identity provider
refuses that does the browser go to the end-session endpoint itself, with
``client_id`` and ``post_logout_redirect_uri`` and never with a token
(PLT-29-A2). A back-channel logout of the identity provider ends every
console session of the signed-out session. Every renewal of the access token
moves the end of the session by the idle time the identity provider names,
never past :data:`SESSION_MAX_S` after the sign-in. One request at a time
renews a session, whichever replica it reached; the others wait for its result,
because an identity provider that takes a refresh token only once ends the
session when it sees it again (ADR 0178, addendum 1).

Sessions, sign-ins and decisions waiting for their callback, the answers to
decisions and used logout tokens live in the database, sealed with a key
derived from a cookie of the browser (:mod:`console_state`, ADR 0178): every
replica of flow-api accepts a session another replica started, and a restart
keeps it. In the stack the language and the appearance come from the core
service ``prefs`` (:mod:`console_prefs`) and the frame's forms write there;
standalone they are the choices kept in the session. Environment:
``FLOW_CONSOLE_CLIENT_KEY`` (PEM of the client key of ``flow-console``, its
``kid`` from ``<name>-jwks.json`` next to it, as ``flow-pki idp-identity``
writes them) turns the console on;
``FLOW_CONSOLE_URL`` (the console's origin), ``FLOW_OIDC_ISSUER``,
``FLOW_CONSOLE_AUTHORIZE_URL``, ``FLOW_IDP_TOKEN_URL``, ``FLOW_OIDC_JWKS_URL``
and the optional ``FLOW_CONSOLE_LOGOUT_URL`` (missing endpoints come from the
discovery document, ADR 0109), ``FLOW_CONSOLE_DIR`` (the built console) and
``FLOW_CONSOLE_CONTACT`` (where persons without access ask for it),
``FLOW_INSTALLATION_NAME`` and the optional ``FLOW_INSTALLATION_SUFFIX`` (name
and suffix of the brand in the frame without a platform catalog) and
``FLOW_PLATFORM_CATALOG`` (the catalog for switcher and brand; its
``branding`` is read again on every page, its logo ``brand-logo`` next to it
served under ``/_kit/brand/logo`` after the digest check), ``FLOW_PREFS_URL``
(the core service ``prefs``) and the optional ``FLOW_PREFS_COOKIE_DOMAIN``
(the domain of the shared cookie ``pk_ui``; host only without it).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from dataclasses import fields as fields_of
from pathlib import Path
from typing import Any, NoReturn, Protocol
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import asyncpg
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from markupsafe import Markup
from papaia_kit import ui_dist_dir
from papaia_kit.catalog import Catalog, ServicesReader
from papaia_kit.correlation import CORRELATION_HEADER
from papaia_kit.ui.edge import csp_style_source, fill_edge_page
from papaia_kit.ui.messages import no_access_texts
from papaia_kit.ui.prefs import (
    appearance_change,
    language_change,
    language_from_accept,
    sidebar_set_cookie,
)
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection, Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from papaia_flow_access.model import CHECK_ROLES
from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_contract_core.key_set import KeysUnavailableError
from papaia_flow_services import (
    console_shell,
    console_studio_apps,
    console_tasks,
    names,
    platform_audit,
    trace_notice,
    trial,
)
from papaia_flow_services.console_prefs import AuditSink, ConsolePrefs, PreferencesError
from papaia_flow_services.console_state import ConsoleState, PgRows
from papaia_flow_services.exchange import ASSERTION_TYPE, CLIENT_ASSERTION_S
from papaia_flow_services.oidc import (
    ALGORITHMS,
    DEFAULT_MAPPING,
    LEEWAY_S,
    TOKEN_MAX_BYTES,
    ClaimMapping,
    Jwks,
    OidcVerifier,
    Principal,
    TokenError,
    check_signature,
)
from papaia_flow_services.problems import ApiError, language, problem
from papaia_flow_services.trial_sign_in import CALLBACK_PATH as TRIAL_CALLBACK
from papaia_flow_services.trial_sign_in import FAILED as TRIAL_FAILED
from papaia_flow_services.trial_sign_in import SCOPE as TRIAL_SCOPE
from papaia_flow_services.trial_sign_in import SIGN_IN_REQUIRED as TRIAL_SIGN_IN

log = logging.getLogger("papaia.flow.console")

SESSION_COOKIE = "__Host-flow_session"
LOGIN_COOKIE = "__Host-flow_login"
CSRF_HEADER = "x-flow-csrf"
# Longest list of notices kept with a decision; a longer one is cut and so not valid.
NOTICE_MAX = 2000
# Default scopes (``openid papaia-person``) come from the realm; the audience
# of the API is an optional scope and asked for here (RE-97).
SCOPE = f"openid {names.API_SCOPE}"
# The scope that decides an approval (SE-48 b): asked for one decision only,
# never for the session (ADR 0147).
DECIDE = "flow:approval.decide"
DECISION_SCOPE = f"{SCOPE} {DECIDE}"
DECISION_TTL_S = 300
DECISION_LIMIT = 10_000
RESULT_TTL_S = 120
# How long a running test run is followed at most: model steps take their time.
TRIAL_RUN_S = 900
DECISION_FIELDS = frozenset({"task", "outcome", "parameter_hash", "form", "comment"})
# The comment of a decision (FLO-09-A1), optional; flow-api and flow-control check it again.
COMMENT_MAX = 1000
DECISION_MAX_BYTES = 32 * 1024
DECISION_FORM_MAX_BYTES = 16 * 1024
TASK_MAX = 10**18 - 1
OUTCOME_MAX = 64
HASH_MAX = 128
KEY_MAX = 255
BACKCHANNEL_EVENT = "http://schemas.openid.net/event/backchannel-logout"
# Bundles of Vite and the kit's files carry no inline script or style: 'self'
# is enough. form-action also names the end-session endpoint: the sign-out
# form of the frame may be redirected there (content_policy()).
CONSOLE_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
CONSOLE_HEADERS = (
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)
SIGNED_OUT_PATH = "/_kit/signed-out"
# The kit's signed-out page embeds its one stylesheet and loads nothing.
SIGNED_OUT_POLICY = (
    "default-src 'none'; script-src 'none'; style-src {style}; img-src data:; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
LOGIN_TTL_S = 600
LOGIN_LIMIT = 10_000
SESSION_LIMIT = 10_000
# The longest a session lives, whatever the identity provider allows.
SESSION_MAX_S = 12 * 3600
RENEW_MARGIN_S = 30
# The longest a renewal may take, and how long the other requests of the
# session wait for it before they give the session up (longer than the first).
RENEW_TIMEOUT_S = 20.0
RENEW_LEASE_S = 30.0
RENEW_POLL_S = 0.05
# Fields of a session one request changes together. A save lays only its own
# group onto the newest row when another replica saved first (ADR 0178).
TOKEN_FIELDS = ("access_token", "refresh_token", "expires", "ends", "roles", "renewing")
FRAME_FIELDS = ("locale", "appearance", "prefs", "prefs_retry")
# Added to the page a frame form returns to when prefs did not store the choice.
FRAME_UNSAVED = "pk_notice=frame-unsaved"
SAVE_ATTEMPTS = 5
LOGOUT_MAX_AGE_S = 300
RETURN_MAX = 512
CONTACT_MAX = 200
# The logo of the brand next to the catalog (platform-services 2.1).
LOGO_FILE = "brand-logo"
LOGO_PATH = "/_kit/brand/logo"
LOGO_MAX_BYTES = 512 * 1024
LOGO_POLICY = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
_PNG = b"\x89PNG\r\n\x1a\n"
_SVG_START = re.compile(rb"\s*(<\?xml[^>]*>\s*)?<svg[\s>]")
_SVG_ACTIVE = re.compile(
    rb"<script|\bon[a-z]+\s*=|javascript:|<foreignobject|<iframe|<embed|<object", re.I
)
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_DOMAIN = re.compile(rf"(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*")
INSTALLATION_MAX = 60
DEFAULT_INSTALLATION = "papaia"
NAME_MAX = 200
FORM_MAX_BYTES = 16 * 1024
HTTP_TIMEOUT_S = 10.0
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
API_PREFIXES = ("/api/", "/mcp/", "/.well-known/")
API_PATHS = frozenset({"/healthz", "/readyz"})
ASSET_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".woff2": "font/woff2",
}
_ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,100}(\.[A-Za-z0-9_-]{1,20}){1,3}")
_PARAM = re.compile(r"[A-Za-z0-9._~+/=-]{1,2048}")
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
# The test run with the silent sign-in at flow-engine (ADR 0179).
TRIAL_TTL_S = 300
TRIAL_LIMIT = 256
TRIAL_MAX_BYTES = 512 * 1024
TRIAL_DEFINITION_MAX = 256 * 1024
TRIAL_FIELDS = frozenset({"workflow", "definition", "page", *trial.FIELDS})
# The page of the console a test run comes back to: the test page, or the
# editor, which shows the result on its canvas. Never sent to the API.
TRIAL_PAGES = {"test": "test", "editor": "edit"}
# The answer of the identity provider (RFC 6749 4.1.2, RFC 9207 ``iss``).
TRIAL_CALLBACK_FIELDS = frozenset(
    {"state", "code", "error", "error_description", "error_uri", "iss", "session_state"}
)
# The person must sign in again; nothing falls back to a delegation.
TRIAL_SIGN_IN_ERRORS = frozenset({"login_required", "interaction_required"})
_WORKFLOW = re.compile(r"[a-z][a-z0-9-]{0,62}")
_ERROR_CLASS = re.compile(r"[a-z_]{1,64}")
_HTTP_OK = 200
# Longest wait of a page for the count of unread messages.
UNREAD_S = 1.0
_HTTP_NO_CONTENT = 204


class TrialControl(Protocol):
    """flow-control, as far as the test run's token goes (``commands.ControlPort``)."""

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any: ...


class ConsoleConfigError(ValueError):
    """A setting of the console does not fit; the message names it."""


class RefusalError(Exception):
    """A request the console refuses, as an error of the API catalogue."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.error = ApiError(code, detail)


# -- configuration -------------------------------------------------------------------


@dataclass(frozen=True)
class ConsoleConfig:
    url: str
    issuer: str
    authorize_url: str
    token_url: str
    jwks_url: str
    key: ec.EllipticCurvePrivateKey = field(repr=False)
    kid: str
    logout_url: str = ""
    static_dir: Path | None = None
    contact: str = ""
    client_id: str = names.CONSOLE
    installation: str = DEFAULT_INSTALLATION
    installation_suffix: str = ""
    catalog_path: Path | None = None
    prefs_url: str = ""
    prefs_cookie_domain: str | None = None

    @property
    def redirect_uri(self) -> str:
        return self.url + "/auth/callback"


def content_policy(config: ConsoleConfig) -> str:
    """The content policy of the console's pages for ``config``."""
    if not config.logout_url:
        return CONSOLE_POLICY
    parts = urlsplit(config.logout_url)
    return CONSOLE_POLICY.replace(
        "form-action 'self'", f"form-action 'self' {parts.scheme}://{parts.netloc}"
    )


def _origin(name: str, value: str) -> str:
    """An origin without path, query or fragment; ``http`` only on loopback."""
    parts = urlsplit(value)
    if parts.path not in ("", "/") or parts.query or parts.fragment or not parts.hostname:
        raise ConsoleConfigError(f"{name} must be an origin (scheme, host, port)")
    loopback = parts.hostname in _LOOPBACK
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ConsoleConfigError(f"{name} must be https (http only on loopback)")
    return f"{parts.scheme}://{parts.netloc}"


def _address(env: Mapping[str, str], name: str, *, required: bool = True) -> str:
    value = env.get(name, "")
    if not value:
        if required:
            raise ConsoleConfigError(f"{name} is missing")
        return ""
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.netloc or parts.fragment:
        raise ConsoleConfigError(f"{name} is not an http(s) address")
    return value


def _client_key(path_text: str) -> tuple[ec.EllipticCurvePrivateKey, str]:
    path = Path(path_text)
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), None)
        jwks = json.loads(path.with_name(path.stem + "-jwks.json").read_text("utf-8"))
        kid = str(jwks["keys"][0]["kid"])
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ConsoleConfigError(
            f"FLOW_CONSOLE_CLIENT_KEY: key or its -jwks.json unreadable ({type(exc).__name__})"
        ) from exc
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ConsoleConfigError("FLOW_CONSOLE_CLIENT_KEY must be a P-256 key (ES256)")
    return key, kid


def config_from_env(env: Mapping[str, str], *, resolved: bool = True) -> ConsoleConfig | None:
    """The console's settings; None (no console) without ``FLOW_CONSOLE_CLIENT_KEY``.

    ``resolved=False`` is the check at the start, before the discovery
    document filled the endpoints (ADR 0109): a missing endpoint address
    passes, one that is set must still fit.
    """
    if not env.get("FLOW_CONSOLE_CLIENT_KEY"):
        return None
    client_id = env.get("FLOW_CONSOLE_CLIENT_ID", names.CONSOLE)
    if client_id != names.CONSOLE:
        # Only the console's own client signs persons in here (RE-01, RE-97).
        raise ConsoleConfigError(f"FLOW_CONSOLE_CLIENT_ID must be {names.CONSOLE}")
    key, kid = _client_key(env["FLOW_CONSOLE_CLIENT_KEY"])
    contact = env.get("FLOW_CONSOLE_CONTACT", "")
    if len(contact) > CONTACT_MAX or not contact.isprintable():
        raise ConsoleConfigError(
            f"FLOW_CONSOLE_CONTACT: at most {CONTACT_MAX} printable characters"
        )
    static = env.get("FLOW_CONSOLE_DIR", "")
    if static and not (Path(static) / ".vite" / "manifest.json").is_file():
        raise ConsoleConfigError("FLOW_CONSOLE_DIR holds no built console (.vite/manifest.json)")
    installation = env.get("FLOW_INSTALLATION_NAME", DEFAULT_INSTALLATION)
    if not 0 < len(installation) <= INSTALLATION_MAX or not installation.isprintable():
        raise ConsoleConfigError(
            f"FLOW_INSTALLATION_NAME: 1 to {INSTALLATION_MAX} printable characters"
        )
    suffix = env.get("FLOW_INSTALLATION_SUFFIX", "")
    if suffix and (
        len(suffix) > INSTALLATION_MAX or not suffix.isprintable() or suffix != suffix.strip()
    ):
        raise ConsoleConfigError(
            f"FLOW_INSTALLATION_SUFFIX: empty or 1 to {INSTALLATION_MAX} printable characters"
            " without leading or trailing spaces"
        )
    catalog = env.get("FLOW_PLATFORM_CATALOG", "").strip()
    domain = env.get("FLOW_PREFS_COOKIE_DOMAIN", "").strip()
    if domain and not _DOMAIN.fullmatch(domain):
        raise ConsoleConfigError("FLOW_PREFS_COOKIE_DOMAIN must be a lower-case host name")
    issuer = env.get("FLOW_OIDC_ISSUER", "")
    if not issuer:
        raise ConsoleConfigError("FLOW_OIDC_ISSUER is missing")
    return ConsoleConfig(
        url=_origin("FLOW_CONSOLE_URL", env.get("FLOW_CONSOLE_URL", "")),
        issuer=issuer,
        authorize_url=_address(env, "FLOW_CONSOLE_AUTHORIZE_URL", required=resolved),
        token_url=_address(env, "FLOW_IDP_TOKEN_URL", required=resolved),
        jwks_url=_address(env, "FLOW_OIDC_JWKS_URL", required=resolved),
        logout_url=_address(env, "FLOW_CONSOLE_LOGOUT_URL", required=False),
        key=key,
        kid=kid,
        static_dir=Path(static) if static else None,
        contact=contact,
        installation=installation,
        installation_suffix=suffix,
        catalog_path=Path(catalog) if catalog else None,
        prefs_url=_address(env, "FLOW_PREFS_URL", required=False).strip(),
        prefs_cookie_domain=domain or None,
    )


# -- sessions ------------------------------------------------------------------------


def _digest(value: str) -> str:
    """Stores keep the digest of a cookie value, never the value itself."""
    return hashlib.sha256(value.encode()).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(part: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))
    except (binascii.Error, ValueError) as exc:
        raise TokenError("malformed token") from exc


@dataclass
class Session:
    """A signed-in person. The tokens never leave the server; the store holds
    them sealed with the browser's cookie (ADR 0178)."""

    subject: str
    name: str
    idp_sid: str
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires: float
    started: float
    ends: float
    roles: tuple[str, ...]
    csrf: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    # All roles of the ID token, for the switcher only (display, grants nothing).
    display_roles: tuple[str, ...] = ()
    # The frame's choices of the person: standalone kept for the session; in
    # the stack the values of prefs (ADR 0148, ADR 0178).
    locale: str = "browser"
    appearance: str = "system"
    # The person id of the token, the actor of audit rows (ADR 0179).
    person: str = ""
    # The kit's entry of the prefs values (pk_prefs) and when to ask again.
    prefs: dict[str, Any] = field(default_factory=dict, repr=False)
    prefs_retry: float = 0.0
    # The account name of the token (``preferred_username``), else that of
    # Flow's directory; ``name`` is the display name. The smoke test tells
    # its check accounts by it.
    user: str = ""
    # Until when the request that renews the tokens may take; 0 while none does.
    renewing: float = 0.0
    # The version of the stored row this copy was read from; not stored.
    version: int = field(default=0, repr=False, compare=False)

    def payload(self) -> dict[str, Any]:
        values = asdict(self)
        del values["version"]
        if not self.renewing:
            # Release 0.3.0 does not know the field: a session at rest stays
            # readable for it during an upgrade and after a way back.
            del values["renewing"]
        return values

    def take(self, other: Session, keep: frozenset[str] = frozenset()) -> None:
        """Take the values of ``other``, a newer copy, except the fields ``keep``."""
        for item in fields_of(self):
            if item.name not in keep:
                setattr(self, item.name, getattr(other, item.name))

    @classmethod
    def from_payload(cls, data: Mapping[str, Any], version: int = 0) -> Session:
        values = dict(data)
        values.pop("version", None)
        values["roles"] = tuple(values.get("roles", ()))
        values["display_roles"] = tuple(values.get("display_roles", ()))
        return cls(**values, version=version)


class Sessions:
    """Sessions by the digest of their cookie in the shared store; bounded."""

    def __init__(self, state: ConsoleState, limit: int = SESSION_LIMIT) -> None:
        self.state = state
        self._limit = limit

    async def count(self) -> int:
        return await self.state.count("session")

    async def create(self, session: Session) -> str:
        cookie = secrets.token_urlsafe(32)
        await self.state.put(
            "session",
            cookie,
            cookie,
            session.payload(),
            ends=session.ends,
            limit=self._limit,
            sid=session.idp_sid,
            subject=session.subject,
        )
        return cookie

    async def get(self, cookie: str) -> Session | None:
        found = await self.state.fetch("session", cookie, cookie)
        return None if found is None else Session.from_payload(*found)

    async def save(self, cookie: str, session: Session, fields: tuple[str, ...]) -> bool:
        """Store ``fields`` of ``session``; False when it ended meanwhile.

        The save names the version the session was read at. When another
        request (perhaps on another replica) saved first, the newest row is
        read again, only ``fields`` are laid onto it and the save is tried
        again: a stale copy never takes back a rotated refresh token, and an
        older token state never replaces a newer one. ``session`` holds the
        stored values afterwards."""
        for _ in range(SAVE_ATTEMPTS):
            if await self.state.save(
                "session",
                cookie,
                cookie,
                session.payload(),
                ends=session.ends,
                expect=session.version,
            ):
                session.version += 1
                return True
            current = await self.get(cookie)
            if current is None:
                return False
            keep = set(fields)
            if keep & set(TOKEN_FIELDS) and current.expires > session.expires:
                keep -= set(TOKEN_FIELDS)
            session.take(current, frozenset(keep))
        log.warning("console session not saved: changed by %d requests at once", SAVE_ATTEMPTS)
        return False

    async def claim_renewal(self, cookie: str, session: Session, until: float) -> bool:
        """Mark ``session`` as being renewed until ``until``. Only the request
        that holds the newest row gets the mark, on whichever replica; for
        every other one the answer is False and the stored row the truth."""
        session.renewing = until
        if not await self.state.save(
            "session",
            cookie,
            cookie,
            session.payload(),
            ends=session.ends,
            expect=session.version,
        ):
            return False
        session.version += 1
        return True

    async def drop(self, cookie: str) -> None:
        await self.state.drop("session", cookie)

    async def end(self, *, sid: str | None, subject: str | None) -> int:
        """End the sessions of an identity provider session (or of a person)."""
        return await self.state.end_sessions(sid=sid, subject=subject)


@dataclass(frozen=True)
class _Pending:
    verifier: str
    nonce: str
    return_to: str
    started: float


@dataclass(frozen=True)
class _Decision:
    """A decision waiting for the token with the decision scope; sealed with
    the cookie of the session that asked, and bound to its person."""

    subject: str
    verifier: str = field(repr=False)
    nonce: str = field(repr=False)
    task: int
    body: dict[str, Any] = field(repr=False)
    key: str = field(repr=False)
    correlation_id: str
    lang: str
    started: float
    # The notices of debug that were visible when the person decided (ADR 0246).
    notice: str = ""


@dataclass(frozen=True)
class _Trial:
    """A test run waiting for the silent sign-in at flow-engine; bound to the
    session that started it (the digest of its cookie) and to its person."""

    session: str
    subject: str
    verifier: str = field(repr=False)
    nonce: str = field(repr=False)
    workflow: str
    body: dict[str, Any] = field(repr=False)
    key: str = field(repr=False)
    correlation_id: str
    lang: str
    started: float
    page: str = "test"


@dataclass(frozen=True)
class _TrialResult:
    """What the test run answered, read once by the session that started it.
    While it runs (``status`` 0) the page reads what it did so far (ADR 0226)."""

    session: str
    workflow: str
    status: int
    body: Any = field(repr=False)
    request: dict[str, Any] = field(repr=False)
    ends: float
    trial: str = ""


@dataclass(frozen=True)
class _Result:
    """What the API answered to a decision, read once by the session that asked."""

    task: int
    status: int
    body: Any = field(repr=False)


def _local(value: str | None) -> str:
    """A return address of the console itself: a path, never another host."""
    if (
        not value
        or len(value) > RETURN_MAX
        or not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or not value.isprintable()
    ):
        return "/"
    return value


def _same_origin(headers: Headers, origin: str) -> bool:
    if "origin" in headers:
        return headers["origin"] == origin
    return headers.get("sec-fetch-site") == "same-origin"


# -- the console ---------------------------------------------------------------------


class Console:
    def __init__(
        self,
        config: ConsoleConfig,
        http: httpx.AsyncClient,
        *,
        mapping: ClaimMapping = DEFAULT_MAPPING,
        audience: str = names.API,
        clock: Callable[[], float] = time.time,
        tasks: console_tasks.ConsoleTasks | None = None,
        state: ConsoleState | None = None,
        prefs: ConsolePrefs | None = None,
        control: TrialControl | None = None,
        studio_apps: console_studio_apps.StudioApps | None = None,
        checks: Callable[[Principal], Awaitable[bool]] | None = None,
        accounts: Callable[[Principal], Awaitable[str]] | None = None,
    ) -> None:
        self.config = config
        # The account name of a person whose tokens carry none, as with the
        # person claims of the platform (flow-api's directory of persons).
        self._accounts = accounts
        # Whether a person is a check person or check account of the smoke
        # test (flow-api's access store; FLO-20, BE-33).
        self._checks = checks
        self._tasks = tasks
        self._studio_apps = studio_apps
        # Shared by every replica when it lives in the database (ADR 0178).
        self.state = state if state is not None else ConsoleState(clock=clock)
        self.prefs = prefs
        self._control = control
        self._api: ASGIApp | None = None
        self.http = http
        self.mapping = mapping
        self.clock = clock
        self.keys = Jwks(config.jwks_url, http)
        self.verifier = OidcVerifier(config.issuer, audience, self.keys, clock, mapping)
        self.sessions = Sessions(self.state)
        # A test run waiting for its silent sign-in and its answer (ADR 0179).
        self._trials: dict[str, _Trial] = {}
        self._trial_results: dict[str, _TrialResult] = {}
        # Test runs that walk while their page follows them (ADR 0226).
        self._trial_tasks: set[asyncio.Task[None]] = set()
        # Renewals under way, kept while no request waits for them any more.
        self._renewals: set[asyncio.Task[None]] = set()
        self._signer = ContextAssertions(config.key, config.kid, config.client_id, "")
        self._entry: console_shell.ConsoleBundle | None = None
        self._catalog: tuple[Path, ServicesReader] | None = None
        self.app = ConsoleHeaders(
            content_policy(config),
            Starlette(
                routes=[
                    Route("/auth/login", self.login, methods=["GET"]),
                    Route("/auth/callback", self.callback, methods=["GET"]),
                    Route("/auth/session", self.session_info, methods=["GET"]),
                    Route("/auth/logout", self.logout, methods=["POST"]),
                    Route("/auth/backchannel-logout", self.backchannel, methods=["POST"]),
                    Route("/auth/tasks", self.tasks, methods=["GET"]),
                    Route("/auth/studio-apps", self.studio_apps, methods=["GET"]),
                    Route("/auth/studio-origin", self.studio_origin, methods=["GET"]),
                    Route("/auth/decision", self.decision, methods=["POST"]),
                    Route("/auth/decision/{result}", self.decision_result, methods=["GET"]),
                    Route("/auth/test-run", self.trial_start, methods=["POST"]),
                    Route(TRIAL_CALLBACK, self.trial_callback, methods=["GET"]),
                    Route("/auth/test-run/{result}", self.trial_result, methods=["GET"]),
                    Route("/auth/{rest:path}", _not_found),
                    Route("/_kit/sidebar", self.sidebar_form, methods=["POST"]),
                    Route("/_kit/appearance", self.appearance_form, methods=["POST"]),
                    Route("/_kit/language", self.language_form, methods=["POST"]),
                    Route(LOGO_PATH, self.brand_logo, methods=["GET", "HEAD"]),
                    Route(
                        "/_kit/{version}/{folder}/{name}", self.kit_file, methods=["GET", "HEAD"]
                    ),
                    Route("/_kit/specimen", self.page, methods=["GET", "HEAD"]),
                    Route(SIGNED_OUT_PATH, self.signed_out, methods=["GET", "HEAD"]),
                    Route("/_kit/{rest:path}", _not_found),
                    Route("/assets/{rest:path}", self.asset, methods=["GET", "HEAD"]),
                    Route("/{rest:path}", self.page, methods=["GET", "HEAD"]),
                ]
            ),
        )

    def gateway(self, api: ASGIApp) -> ASGIApp:
        self._api = api
        return Gateway(self, api)

    # -- tokens of the identity provider ----------------------------------------------

    def _assertion(self) -> str:
        now = int(self.clock())
        return self._signer.sign_claims(
            {
                "iss": self.config.client_id,
                "sub": self.config.client_id,
                "aud": self.config.issuer,
                "jti": str(uuid.uuid4()),
                "iat": now,
                "exp": now + CLIENT_ASSERTION_S,
            },
            typ="JWT",
        )

    def _authenticated(self, form: dict[str, str]) -> dict[str, str]:
        """``form`` with the client authentication ``private_key_jwt``."""
        return form | {
            "client_id": self.config.client_id,
            "client_assertion_type": ASSERTION_TYPE,
            "client_assertion": self._assertion(),
        }

    async def _token_request(self, form: dict[str, str]) -> dict[str, Any]:
        form = self._authenticated(form)
        try:
            answer = await self.http.post(self.config.token_url, data=form, timeout=HTTP_TIMEOUT_S)
            body = answer.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RefusalError("FLOW-API-UNAUTHENTICATED", type(exc).__name__) from exc
        if answer.status_code != _HTTP_OK or not isinstance(body, dict):
            error = body.get("error") if isinstance(body, dict) else None
            raise RefusalError("FLOW-API-UNAUTHENTICATED", str(error or answer.status_code)[:64])
        if not isinstance(body.get("access_token"), str):
            raise RefusalError("FLOW-API-UNAUTHENTICATED", "no access token")
        return body

    async def _claims(self, token: str) -> dict[str, Any]:
        """Claims of a token signed by the issuer (ID and logout tokens)."""
        if len(token) > TOKEN_MAX_BYTES or token.count(".") != 2:  # noqa: PLR2004
            raise TokenError("malformed token")
        head_b64, body_b64, sig_b64 = token.split(".")
        try:
            header = json.loads(_unb64(head_b64))
            claims = json.loads(_unb64(body_b64))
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
        check_signature(alg, key, _unb64(sig_b64), f"{head_b64}.{body_b64}".encode("ascii"))
        if claims.get("iss") != self.config.issuer:
            raise TokenError("wrong issuer")
        aud = claims.get("aud")
        if self.config.client_id not in (aud if isinstance(aud, list) else [aud]):
            raise TokenError("wrong audience")
        return claims

    async def id_claims(self, token: str, nonce: str) -> dict[str, Any]:
        """The checked claims of an ID token of this sign-in (OIDC Core 3.1.3.7)."""
        claims = await self._claims(token)
        if claims.get("azp", self.config.client_id) != self.config.client_id:
            raise TokenError("issued to another client")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or exp + LEEWAY_S < self.clock():
            raise TokenError("expired")
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise TokenError("wrong nonce")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise TokenError("no subject")
        return claims

    async def _roles(self, principal: Principal) -> tuple[str, ...]:
        """The flow roles of the session: a check person or check account of
        the smoke test has the check roles, whatever the token names; every
        other person the roles of the token (FLO-20-A1)."""
        if self._checks is not None and await self._checks(principal):
            return tuple(sorted(CHECK_ROLES))
        return tuple(sorted(principal.roles))

    async def _person(self, access_token: str) -> Principal:
        principal = await self.verifier.verify(access_token)
        if principal.azp and principal.azp != self.config.client_id:
            raise TokenError("issued to another client")
        if not principal.person_id:
            raise TokenError("not a person")
        return principal

    # -- sign-in --------------------------------------------------------------------

    def _cookie(self, request: HTTPConnection, name: str) -> str:
        value = request.cookies.get(name, "")
        return value if _PARAM.fullmatch(value) else ""

    async def _session(self, request: HTTPConnection) -> tuple[str, Session] | None:
        cookie = self._cookie(request, SESSION_COOKIE)
        session = await self.sessions.get(cookie) if cookie else None
        return (cookie, session) if session is not None else None

    async def login(self, request: Request) -> Response:
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        binding = secrets.token_urlsafe(32)
        now = self.clock()
        # Sealed with the binding cookie: only this browser opens it (ADR 0178).
        pending = _Pending(verifier, nonce, _local(request.query_params.get("return_to")), now)
        await self.state.put(
            "login", state, binding, asdict(pending), ends=now + LOGIN_TTL_S, limit=LOGIN_LIMIT
        )
        params = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": self.config.redirect_uri,
            "scope": SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
        }
        joiner = "&" if "?" in self.config.authorize_url else "?"
        answer = RedirectResponse(
            self.config.authorize_url + joiner + urlencode(params), status_code=302
        )
        answer.set_cookie(
            LOGIN_COOKIE, binding, max_age=LOGIN_TTL_S, secure=True, httponly=True, samesite="lax"
        )
        answer.headers["cache-control"] = "no-store"
        return answer

    @staticmethod
    def _failed(reason: str, status: int = 400) -> Response:
        log.info("console sign-in refused: %s", reason)
        return PlainTextResponse(
            "Die Anmeldung ist fehlgeschlagen. Sign-in failed.\n",
            status_code=status,
            headers={"cache-control": "no-store"},
        )

    async def callback(self, request: Request) -> Response:
        """The one redirect address of the client: a sign-in or a decision."""
        state = request.query_params.get("state", "")
        cookie = self._cookie(request, SESSION_COOKIE)
        if _PARAM.fullmatch(state) and cookie:
            found = await self.state.get("decision", state, cookie)
            if found is not None:
                return await self._decision_callback(request, state, cookie, _Decision(**found))
        return await self._sign_in_callback(request)

    async def _sign_in_callback(self, request: Request) -> Response:
        query = request.query_params
        code, state = query.get("code", ""), query.get("state", "")
        if "error" in query or not _PARAM.fullmatch(code) or not _PARAM.fullmatch(state):
            return self._failed("no code")
        binding = self._cookie(request, LOGIN_COOKIE)
        # Taken at once: of two callbacks with the same state one goes on.
        found = await self.state.take("login", state, binding) if binding else None
        if found is None:
            # Unknown, expired, used, or started in another browser.
            return self._failed("unknown state")
        pending = _Pending(**found)
        try:
            tokens = await self._token_request(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.config.redirect_uri,
                    "code_verifier": pending.verifier,
                }
            )
            principal = await self._person(tokens["access_token"])
            id_token = tokens.get("id_token")
            if not isinstance(id_token, str):
                raise TokenError("no ID token")
            claims = await self.id_claims(id_token, pending.nonce)
            if claims["sub"] != principal.subject:
                raise TokenError("ID token of another person")
        except RefusalError as exc:
            return self._failed(exc.error.detail)
        except TokenError as exc:
            return self._failed(str(exc))
        except KeysUnavailableError as exc:
            return self._failed(str(exc), 503)
        now = self.clock()
        roles = await self._roles(principal)
        session = Session(
            subject=principal.subject,
            name=_name(claims, principal),
            idp_sid=principal.sid or str(claims.get("sid", "")),
            access_token=tokens["access_token"],
            refresh_token=str(tokens.get("refresh_token") or ""),
            expires=principal.expires,
            started=now,
            ends=_ends(now, now, tokens, principal),
            roles=roles,
            display_roles=console_shell.display_roles(claims) or roles,
            person=principal.person_id or "",
            user=await self._account(claims, principal),
        )
        if self.prefs is not None:
            # The values of prefs go into the session at sign-in (PLT-28).
            loaded = await self.prefs.load(
                session.prefs,
                session.access_token,
                cid=platform_audit.correlation_of(request.headers),
            )
            if loaded is not None:
                session.locale, session.appearance = loaded.locale, loaded.appearance
        answer = RedirectResponse(pending.return_to, status_code=303)
        answer.set_cookie(
            SESSION_COOKIE,
            await self.sessions.create(session),
            secure=True,
            httponly=True,
            samesite="lax",
        )
        answer.delete_cookie(LOGIN_COOKIE, secure=True, httponly=True, samesite="lax")
        answer.headers["cache-control"] = "no-store"
        log.info("console session started (%d open)", await self.sessions.count())
        return answer

    async def _account(self, claims: Mapping[str, Any], principal: Principal) -> str:
        """The account name of the tokens, else the one Flow knows for the
        person, else empty."""
        found = _account(claims, principal)
        if not found and self._accounts is not None:
            found = (await self._accounts(principal))[:NAME_MAX]
        return found

    async def session_info(self, request: Request) -> Response:
        lang = language(request.headers.get("accept-language"))
        found = await self._session(request)
        if found is None:
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "no session"), lang)
        session = found[1]
        if not session.roles:
            body = problem(ApiError("FLOW-API-FORBIDDEN", "no flow role"), lang) | {
                "name": session.name,
                "contact": self.config.contact or None,
                "correlation_id": platform_audit.correlation_of(request.headers),
                "csrf": session.csrf,
            }
            return JSONResponse(body, status_code=403, headers={"cache-control": "no-store"})
        return JSONResponse(
            {
                "name": session.name,
                "user": session.user,
                "roles": list(session.roles),
                "csrf": session.csrf,
                # Whom to ask for what only the administration sets up, as a
                # locked template (#66 study); null when none is configured.
                "contact": self.config.contact or None,
            },
            headers={"cache-control": "no-store"},
        )

    async def logout(self, request: Request) -> Response:
        """Sign-out: ``X-Flow-CSRF`` answers JSON (the console), a form with
        ``pk_csrf`` answers ``303`` (the account menu of the frame)."""
        lang = language(request.headers.get("accept-language"))
        from_frame = _is_form(request)
        found = await self._session(request)
        redirect = "/"
        if found is not None:
            cookie, session = found
            if from_frame:
                try:
                    csrf = (await _small_form(request, {"pk_csrf"}))["pk_csrf"]
                except RefusalError as exc:
                    return _problem(exc.error, lang)
            else:
                csrf = request.headers.get(CSRF_HEADER, "")
            if not _same_origin(request.headers, self.config.url) or not hmac.compare_digest(
                csrf.encode(), session.csrf.encode()
            ):
                return _problem(ApiError("FLOW-API-FORBIDDEN", "csrf or origin"), lang)
            await self.sessions.drop(cookie)
            log.info("console session ended by sign-out (%d open)", await self.sessions.count())
            if from_frame:
                redirect = SIGNED_OUT_PATH
            if self.config.logout_url and not await self._end_at_issuer(session):
                # The browser ends the issuer session itself; no token in the
                # address (PLT-29-A2), so the issuer may ask to confirm.
                params = {
                    "client_id": self.config.client_id,
                    "post_logout_redirect_uri": self.config.url + "/",
                }
                joiner = "&" if "?" in self.config.logout_url else "?"
                redirect = self.config.logout_url + joiner + urlencode(params)
        answer: Response = (
            RedirectResponse(redirect, status_code=303, headers={"cache-control": "no-store"})
            if from_frame
            else JSONResponse({"redirect": redirect}, headers={"cache-control": "no-store"})
        )
        answer.delete_cookie(SESSION_COOKIE, secure=True, httponly=True, samesite="lax")
        return answer

    async def _end_at_issuer(self, session: Session) -> bool:
        """End the issuer session from the server with the refresh token."""
        if not session.refresh_token:
            return False
        form = self._authenticated({"refresh_token": session.refresh_token})
        try:
            answer = await self.http.post(self.config.logout_url, data=form, timeout=HTTP_TIMEOUT_S)
        except httpx.HTTPError as exc:
            log.info("issuer sign-out from the server failed: %s", type(exc).__name__)
            return False
        if answer.status_code not in (_HTTP_OK, _HTTP_NO_CONTENT):
            log.info("issuer sign-out from the server refused: %d", answer.status_code)
            return False
        return True

    @staticmethod
    async def _logout_form(request: Request) -> str:
        """The one field ``logout_token`` of a bounded form."""
        if request.headers.get("content-type", "").split(";")[0].strip() != (
            "application/x-www-form-urlencoded"
        ):
            raise TokenError("not a form")
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > FORM_MAX_BYTES:
            raise TokenError("form without length or too large")
        raw = await request.body()
        if len(raw) > FORM_MAX_BYTES:
            raise TokenError("form too large")
        try:
            fields = parse_qsl(raw.decode("ascii"), strict_parsing=True)
        except (UnicodeDecodeError, ValueError) as exc:
            raise TokenError("malformed form") from exc
        if [name for name, _ in fields] != ["logout_token"]:
            raise TokenError("exactly the field logout_token")
        return fields[0][1]

    async def _logout_claims(self, request: Request) -> dict[str, Any]:
        claims = await self._claims(await self._logout_form(request))
        now = self.clock()
        iat = claims.get("iat")
        if not isinstance(iat, int) or not now - LOGOUT_MAX_AGE_S <= iat <= now + LEEWAY_S:
            raise TokenError("iat out of range")
        exp = claims.get("exp", now)
        if not isinstance(exp, (int, float)) or exp + LEEWAY_S < now:
            raise TokenError("expired")
        events = claims.get("events")
        if not isinstance(events, dict) or not isinstance(events.get(BACKCHANNEL_EVENT), dict):
            raise TokenError("not a logout token")
        if "nonce" in claims:
            raise TokenError("a logout token has no nonce")
        jti = claims.get("jti")
        if not isinstance(jti, str) or not jti or len(jti) > 256:  # noqa: PLR2004
            raise TokenError("no jti")
        sid, sub = claims.get("sid"), claims.get("sub")
        if not (isinstance(sid, str) and sid) and not (isinstance(sub, str) and sub):
            raise TokenError("neither sid nor sub")
        if not await self.state.first(
            "logout", jti, ends=now + LOGOUT_MAX_AGE_S + LEEWAY_S, limit=LOGIN_LIMIT
        ):
            raise TokenError("replayed")
        return claims

    async def backchannel(self, request: Request) -> Response:
        """Back-channel logout (OpenID Connect Back-Channel Logout 1.0, 2.6)."""
        no_store = {"cache-control": "no-store"}
        try:
            claims = await self._logout_claims(request)
        except TokenError as exc:
            log.info("back-channel logout refused: %s", exc)
            return JSONResponse({"error": "invalid_request"}, status_code=400, headers=no_store)
        except KeysUnavailableError:
            return JSONResponse(
                {"error": "temporarily_unavailable"}, status_code=503, headers=no_store
            )
        sid = claims.get("sid") if isinstance(claims.get("sid"), str) else None
        sub = claims.get("sub") if isinstance(claims.get("sub"), str) else None
        ended = await self.sessions.end(sid=sid or None, subject=sub)
        log.info("back-channel logout ended %d console session(s)", ended)
        return Response(status_code=200, headers=no_store)

    # -- pages ----------------------------------------------------------------------

    def _bundle(self) -> console_shell.ConsoleBundle | None:
        if self.config.static_dir is None:
            return None
        if self._entry is None:
            self._entry = console_shell.bundle_entry(self.config.static_dir)
        return self._entry

    def _platform_catalog(self) -> dict[str, Any] | None:
        """The last valid platform catalog, or None (Flow standalone, not rendered yet)."""
        path = self.config.catalog_path
        if path is None:
            return None
        if self._catalog is None or self._catalog[0] != path:
            self._catalog = (path, ServicesReader(path))
        found = self._catalog[1].refresh()
        return console_shell.plain(found.data) if found is not None else None

    async def _frame(self, request: Request, cookie: str, session: Session) -> None:
        """Language and appearance of the page: in the stack from prefs,
        read again when ``pk_ui`` names another etag (PLT-28-A2, Ä-34)."""
        if self.prefs is None:
            return
        before = (session.locale, session.appearance, session.prefs_retry, dict(session.prefs))
        session.locale, session.appearance, session.prefs_retry = await self.prefs.current(
            session.prefs,
            session.prefs_retry,
            session.access_token,
            request.headers.get("cookie"),
            cid=platform_audit.correlation_of(request.headers),
        )
        if before != (session.locale, session.appearance, session.prefs_retry, session.prefs):
            await self.sessions.save(cookie, session, FRAME_FIELDS)

    async def _unread(self, request: Request, session: Session) -> int:
        """The messages the person has not opened, for the navigation. A page
        never fails or waits for it: without an answer there is no count."""
        if self._api is None:
            return 0
        headers = {
            "authorization": f"Bearer {session.access_token}",
            "x-request-id": platform_audit.correlation_of(request.headers),
        }
        async with httpx.AsyncClient(
            # An error in flow-api is an answer 500 here and no error of the page.
            transport=httpx.ASGITransport(app=self._api, raise_app_exceptions=False),
            base_url=self.config.url,
        ) as inner:
            try:
                async with asyncio.timeout(UNREAD_S):
                    answer = await inner.get("/api/v1/me/notifications/summary", headers=headers)
                found = answer.json().get("unread") if answer.status_code == _HTTP_OK else 0
            except (httpx.HTTPError, TimeoutError, ValueError, AttributeError):
                return 0
        return found if isinstance(found, int) and not isinstance(found, bool) else 0

    def _render(
        self, request: Request, session: Session, path: str, status: int, unread: int = 0
    ) -> Response:
        lang = console_shell.language(session.locale, request.headers.get("accept-language"))
        words = console_shell.texts(lang)
        entry = self._bundle()
        if not session.roles:
            title = no_access_texts(lang, module="Flow", contact=None)[0]
            content = console_shell.console_content(entry, lang) if entry else Markup("")
        elif path == "/help":
            title = words["help_title"]
            content = console_shell.help_content(lang, self.config.contact)
            if entry:
                content += console_shell.bundle_script(entry)
        elif path == "/_kit/specimen":
            # The kit's reference content, unchanged: the design check compares it.
            title, content = words["specimen_title"], console_shell.specimen_content(lang)
        else:
            key = console_shell.title_key(path)
            title = words[key]
            if key == "run_title":
                # The run view names its run (FL-07): "Lauf 12".
                title = f"{title} {path.rsplit('/', 1)[-1]}"
            content = console_shell.console_content(entry, lang) if entry else Markup("")
        sidebar = request.cookies.get(console_shell.SIDEBAR_COOKIE, "")
        shell = console_shell.shell_input(
            path=path,
            lang=lang,
            setting=session.locale,
            appearance=session.appearance,
            sidebar=sidebar if sidebar in console_shell.SIDEBARS else "pinned",
            name=session.name,
            roles=session.display_roles,
            csrf=session.csrf,
            catalog=self._platform_catalog(),
            installation=self.config.installation,
            suffix=self.config.installation_suffix,
            title=title,
            unread=unread,
        )
        return HTMLResponse(
            console_shell.document(shell, content),
            status_code=status,
            headers={"cache-control": "no-store", "vary": "accept-language, cookie"},
        )

    @staticmethod
    def _to_sign_in(request: Request) -> Response:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(
            "/auth/login?return_to=" + quote(_local(target), safe=""), status_code=302
        )

    async def page(self, request: Request) -> Response:
        if self.config.static_dir is None:
            return PlainTextResponse("Not found\n", status_code=404)
        found = await self._session(request)
        if found is None:
            return self._to_sign_in(request)
        cookie, session = found
        if self.prefs is not None:
            # prefs is read with the person's token: renew it first, so a page
            # after a long time in another module still sees its change (Ä-34).
            try:
                await self._renew(cookie, session)
            except RefusalError:
                return self._to_sign_in(request)
        await self._frame(request, cookie, session)
        unread = await self._unread(request, session) if session.roles else 0
        status = 200 if session.roles else 403
        return self._render(request, session, request.url.path, status, unread)

    async def signed_out(self, request: Request) -> Response:
        """The kit's page after signing out: no frame, no data of the person."""
        lang = language_from_accept(request.headers.get("accept-language"))
        catalog = self._platform_catalog()
        branding = (catalog or {}).get("branding")
        name = branding.get("name") if isinstance(branding, dict) else None
        raw = (ui_dist_dir() / f"signed-out.{lang}.html").read_text("utf-8")
        logo = self._logo(catalog)
        html = fill_edge_page(
            raw, name=str(name or self.config.installation), logo=logo[0] if logo else None
        )
        policy = SIGNED_OUT_POLICY.format(style=csp_style_source(html))
        return HTMLResponse(
            html,
            headers={"cache-control": "no-store", "content-security-policy": policy},
        )

    def _logo(self, catalog: Mapping[str, Any] | None) -> tuple[bytes, str] | None:
        """The brand's logo next to the catalog, if its digest is the catalog's
        ``branding.logo_sha256`` and it is PNG or SVG without active content."""
        branding = (catalog or {}).get("branding")
        wanted = branding.get("logo_sha256") if isinstance(branding, Mapping) else None
        path = self.config.catalog_path
        if not isinstance(wanted, str) or path is None:
            return None
        try:
            with (path.parent / LOGO_FILE).open("rb") as handle:
                data = handle.read(LOGO_MAX_BYTES + 1)
        except OSError:
            return None
        if not 0 < len(data) <= LOGO_MAX_BYTES or not hmac.compare_digest(
            hashlib.sha256(data).hexdigest(), wanted.removeprefix("sha256:")
        ):
            log.warning("brand logo missing, too large or not the digest of the catalog")
            return None
        if data.startswith(_PNG):
            return data, "image/png"
        if _SVG_START.match(data) and not _SVG_ACTIVE.search(data):
            return data, "image/svg+xml"
        log.warning("brand logo is neither PNG nor SVG without active content")
        return None

    async def brand_logo(self, _request: Request) -> Response:
        """``/_kit/brand/logo``: the installation's logo from its own origin
        (platform-services 2.1); the address names the digest, so it is cached."""
        found = self._logo(self._platform_catalog())
        if found is None:
            return PlainTextResponse("Not found\n", status_code=404)
        return Response(
            found[0],
            media_type=found[1],
            headers={
                "cache-control": "public, max-age=86400",
                "content-security-policy": LOGO_POLICY,
            },
        )

    async def kit_file(self, request: Request) -> Response:
        """A file of the vendored kit; the path names its version, so it never changes."""
        params = request.path_params
        found = console_shell.kit_file(
            str(params["version"]), str(params["folder"]), str(params["name"])
        )
        if found is None:
            return PlainTextResponse("Not found\n", status_code=404)
        return Response(
            found[0],
            media_type=found[1],
            headers={"cache-control": "public, max-age=31536000, immutable"},
        )

    # -- the forms of the frame ---------------------------------------------------------

    async def _choice(
        self, request: Request, name: str, allowed: tuple[str, ...]
    ) -> tuple[str, Session, str]:
        """Cookie, session and the checked value of a form with ``pk_csrf`` and
        exactly one allowed ``name``."""
        found = await self._session(request)
        if found is None:
            raise RefusalError("FLOW-API-UNAUTHENTICATED", "no session")
        cookie, session = found
        form = await _small_form(request, {"pk_csrf", name}, csrf_field="pk_csrf")
        if not _same_origin(request.headers, self.config.url) or not hmac.compare_digest(
            form["pk_csrf"].encode(), session.csrf.encode()
        ):
            raise RefusalError("FLOW-API-FORBIDDEN", "csrf or origin")
        if form[name] not in allowed:
            raise RefusalError("FLOW-API-INVALID-REQUEST", f"{name} not allowed")
        return cookie, session, form[name]

    def _back(self, request: Request, notice: str | None = None) -> RedirectResponse:
        """``303`` to the page of the console the form was sent from, else ``/``;
        with ``notice`` that marker is added to its query."""
        referer = request.headers.get("referer", "")
        parts = urlsplit(referer) if len(referer) <= RETURN_MAX and referer.isprintable() else None
        target = "/"
        if parts is not None and f"{parts.scheme}://{parts.netloc}" == self.config.url:
            target = _local(parts.path + (f"?{parts.query}" if parts.query else ""))
        if notice is not None:
            target += ("&" if "?" in target else "?") + notice
        return RedirectResponse(target, status_code=303, headers={"cache-control": "no-store"})

    async def _write_prefs(self, request: Request, session: Session, name: str, value: str) -> str:
        """Write the frame's choice to prefs with the person's token (W-17);
        the ``Set-Cookie`` value of ``pk_ui``."""
        assert self.prefs is not None  # noqa: S101 - only called with prefs
        change = appearance_change(value) if name == "appearance" else language_change(value)
        stored, set_cookie = await self.prefs.write(
            session.prefs,
            session.access_token,
            change,
            subject=session.subject,
            cid=platform_audit.correlation_of(request.headers),
        )
        session.locale, session.appearance, session.prefs_retry = (
            stored.locale,
            stored.appearance,
            0.0,
        )
        return set_cookie

    async def _form_answer(self, request: Request, name: str, allowed: tuple[str, ...]) -> Response:
        lang = language(request.headers.get("accept-language"))
        # The browser sent the frame's form: a refusal sends it back to its page
        # with a marker the page shows as a sentence, never an error document.
        browser = "text/html" in request.headers.get("accept", "")
        try:
            cookie, session, value = await self._choice(request, name, allowed)
        except RefusalError as exc:
            return self._unsaved(request, exc.error, lang, browser=browser)
        set_cookie = ""
        if name != "sidebar" and self.prefs is not None:
            try:
                await self._renew(cookie, session)
                set_cookie = await self._write_prefs(request, session, name, value)
            except RefusalError as exc:
                return self._unsaved(request, exc.error, lang, browser=browser)
            except PreferencesError as exc:
                log.info("console frame setting not stored in prefs: %s", exc.reason)
                code = "FLOW-API-CONTROL-UNAVAILABLE" if exc.status >= 500 else "FLOW-API-CONFLICT"  # noqa: PLR2004
                error = ApiError(code, f"prefs: {exc.reason}")
                return self._unsaved(request, error, lang, browser=browser)
        elif name == "appearance":
            session.appearance = value
        elif name == "language":
            session.locale = value
        if name != "sidebar":
            await self.sessions.save(cookie, session, FRAME_FIELDS)
        answer = self._back(request)
        if set_cookie:
            answer.headers.append("set-cookie", set_cookie)
        if name == "sidebar":
            # The sidebar keeps its state across the modules of the platform: the
            # cookie goes to the domain of pk_ui, and a host-only one of an
            # earlier release goes first, so it cannot shadow it (kit 0.4).
            domain = None if self.prefs is None else self.prefs.domain
            if domain is not None:
                gone = f"{console_shell.SIDEBAR_COOKIE}=; Path=/; Max-Age=0"
                answer.headers.append("set-cookie", gone)
            answer.headers.append("set-cookie", sidebar_set_cookie(value, domain=domain))
        # The line names no value; prefs records the field name (ADR 0148, ADR 0178).
        log.info("console frame setting changed: %s", name)
        return answer

    def _unsaved(self, request: Request, error: ApiError, lang: str, *, browser: bool) -> Response:
        """A frame choice that was not stored: a browser goes back to its page
        with a marker, any other client gets the problem."""
        if browser:
            return self._back(request, notice=FRAME_UNSAVED)
        return _problem(error, lang)

    async def sidebar_form(self, request: Request) -> Response:
        return await self._form_answer(request, "sidebar", console_shell.SIDEBARS)

    async def appearance_form(self, request: Request) -> Response:
        # The footer switch offers light and dark; system is the default of a session.
        return await self._form_answer(request, "appearance", ("light", "dark"))

    async def language_form(self, request: Request) -> Response:
        return await self._form_answer(request, "language", console_shell.LANGUAGE_SETTINGS)

    async def asset(self, request: Request) -> Response:
        rest = str(request.path_params["rest"])
        base = self.config.static_dir
        media = ASSET_TYPES.get(Path(rest).suffix)
        if base is None or media is None or not _ASSET.fullmatch(rest):
            return PlainTextResponse("Not found\n", status_code=404)
        path = base / "assets" / rest
        if not path.is_file():
            return PlainTextResponse("Not found\n", status_code=404)
        return Response(
            path.read_bytes(),
            media_type=media,
            headers={"cache-control": "public, max-age=31536000, immutable"},
        )

    # -- 'Meine Aufgaben' (FL-23) -------------------------------------------------------

    def _task_collector(self) -> console_tasks.ConsoleTasks:
        if self._tasks is None:
            self._tasks = console_tasks.ConsoleTasks(
                catalog=self._catalog_object,
                exchange=console_tasks.exchange_client(self.config),
            )
        return self._tasks

    def _catalog_object(self) -> Catalog | None:
        if self._platform_catalog() is None or self._catalog is None:
            return None
        return self._catalog[1].get()

    async def _own_tasks(self, token: str, cid: str) -> tuple[object, object] | None:
        """Flow's own two task routes for the person, read in process."""
        if self._api is None:
            return None
        headers = {"authorization": f"Bearer {token}", "x-request-id": cid}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._api), base_url=self.config.url
        ) as inner:
            try:
                listed = await inner.get("/api/v1/me/tasks", headers=headers)
                counted = await inner.get("/api/v1/me/tasks/summary", headers=headers)
            except httpx.HTTPError:
                return None
        if listed.status_code != _HTTP_OK or counted.status_code != _HTTP_OK:
            return None
        try:
            return listed.json(), counted.json()
        except ValueError:
            return None

    async def tasks(self, request: Request) -> Response:
        """The one list 'Meine Aufgaben' of the signed-in person and its count."""
        found = await self._session(request)
        session = found[1] if found is not None else None
        lang = console_shell.language(
            session.locale if session else "browser", request.headers.get("accept-language")
        )
        if found is None or session is None:
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "no session"), lang)
        if not session.roles:
            return _problem(ApiError("FLOW-API-FORBIDDEN", "no flow role"), lang)
        cid = platform_audit.correlation_of(request.headers)
        try:
            await self._renew(found[0], session)
            own = await self._own_tasks(session.access_token, cid)
            body = await self._task_collector().collect(
                session.access_token, own, lang=lang, correlation_id=cid
            )
        except RefusalError as exc:
            return _problem(exc.error, lang)
        except console_tasks.ExchangeError:
            # The person's sign-in is no longer valid: sign in again.
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "session ended"), lang)
        return JSONResponse(body, headers={"cache-control": "no-store"})

    # -- the apps of the block 'Studio-App' (FL-24, FLO-37-A6) --------------------------

    def _studio_app_reader(self) -> console_studio_apps.StudioApps:
        if self._studio_apps is None:
            self._studio_apps = console_studio_apps.StudioApps(
                catalog=self._catalog_object,
                exchange=console_tasks.exchange_client(self.config),
            )
        return self._studio_apps

    async def studio_apps(self, request: Request) -> Response:
        """The Studio apps the signed-in person may use, read from Studio
        with her exchanged token; locked with its reason without Studio."""
        found = await self._session(request)
        session = found[1] if found is not None else None
        lang = console_shell.language(
            session.locale if session else "browser", request.headers.get("accept-language")
        )
        if found is None or session is None:
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "no session"), lang)
        if not session.roles:
            return _problem(ApiError("FLOW-API-FORBIDDEN", "no flow role"), lang)
        if request.url.query:
            return _problem(ApiError("FLOW-API-INVALID-REQUEST", "no parameters"), lang)
        cid = platform_audit.correlation_of(request.headers)
        try:
            await self._renew(found[0], session)
            body = await self._studio_app_reader().usable(
                session.access_token, lang=lang, correlation_id=cid
            )
        except RefusalError as exc:
            return _problem(exc.error, lang)
        except console_tasks.ExchangeError:
            # The person's sign-in is no longer valid: sign in again.
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "session ended"), lang)
        return JSONResponse(body, headers={"cache-control": "no-store"})

    async def studio_origin(self, request: Request) -> Response:
        """Studio's public origin from the catalog (``{"origin": null}`` without
        Studio) and the origins of all user interfaces of the installation
        (``own``): the approval page links an entry of Studio only under the
        first and any other address only under one of the second."""
        found = await self._session(request)
        session = found[1] if found is not None else None
        lang = console_shell.language(
            session.locale if session else "browser", request.headers.get("accept-language")
        )
        if found is None or session is None:
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "no session"), lang)
        if request.url.query:
            return _problem(ApiError("FLOW-API-INVALID-REQUEST", "no parameters"), lang)
        reader = self._studio_app_reader()
        return JSONResponse(
            {"origin": reader.origin(), "own": reader.own_origins()},
            headers={"cache-control": "no-store"},
        )

    # -- decisions with the decision scope (FLO-09, FLO-10-A4; SE-48 b) -----------------

    async def _asked_decision(self, request: Request) -> tuple[str, Session, str, int, Any]:
        """Session, key and the checked decision of a request, or a refusal."""
        found = await self._session(request)
        if found is None:
            raise RefusalError("FLOW-API-UNAUTHENTICATED", "no session")
        cookie, session = found
        if not _same_origin(request.headers, self.config.url) or not hmac.compare_digest(
            request.headers.get(CSRF_HEADER, "").encode(), session.csrf.encode()
        ):
            raise RefusalError("FLOW-API-FORBIDDEN", "csrf or origin")
        if not session.roles:
            raise RefusalError("FLOW-API-FORBIDDEN", "no flow role")
        key = request.headers.get("idempotency-key", "")
        if not 0 < len(key) <= KEY_MAX or not key.isprintable():
            raise RefusalError("FLOW-API-IDEMPOTENCY-KEY-REQUIRED", "Idempotency-Key")
        task, body = _decision_body(request.headers, await request.body())
        if await self.state.count("decision") >= DECISION_LIMIT:
            raise RefusalError("FLOW-API-CONCURRENCY-LIMIT", "too many open decisions")
        return cookie, session, key, task, body

    async def decision(self, request: Request) -> Response:
        """Keep the page's decision and send the browser for the decision scope."""
        lang = language(request.headers.get("accept-language"))
        try:
            cookie, session, key, task, body = await self._asked_decision(request)
        except RefusalError as exc:
            return _problem(exc.error, lang)
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        asked = _Decision(
            subject=session.subject,
            verifier=verifier,
            nonce=nonce,
            task=task,
            body=body,
            key=key,
            correlation_id=platform_audit.correlation_of(request.headers),
            lang=lang,
            started=self.clock(),
            notice=request.headers.get(trace_notice.HEADER, "")[:NOTICE_MAX],
        )
        # Sealed with the session's cookie: only the session that asked opens it.
        await self.state.put(
            "decision",
            state,
            cookie,
            asdict(asked),
            ends=asked.started + DECISION_TTL_S,
            limit=DECISION_LIMIT,
        )
        params = {
            "response_type": "code",
            "client_id": self.config.client_id,
            "redirect_uri": self.config.redirect_uri,
            "scope": DECISION_SCOPE,
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
        }
        joiner = "&" if "?" in self.config.authorize_url else "?"
        log.info("console decision asked for the decision scope (task %d)", task)
        return JSONResponse(
            {"redirect": self.config.authorize_url + joiner + urlencode(params)},
            headers={"cache-control": "no-store"},
        )

    async def _decision_callback(
        self, request: Request, state: str, cookie: str, pending: _Decision
    ) -> Response:
        """Redeem the code for the one decision, send it, forget the tokens.

        Only the session that asked opens the decision (its cookie seals it);
        an ended decision counts as absent."""
        session = await self.sessions.get(cookie)
        if session is None or session.subject != pending.subject:
            # Another person: the decision waits for its own session.
            return self._failed("decision of another session")
        if await self.state.take("decision", state, cookie) is None:
            return self._failed("decision already answered")
        query = request.query_params
        code = query.get("code", "")
        if query.get("error") == "invalid_scope":
            # flow-console is not among the decision clients of the realm.
            log.warning(
                "console decision refused: the identity provider knows no scope %s for %s;"
                " approvals cannot be decided until the realm is set up (flow-doctor realm)",
                DECIDE,
                self.config.client_id,
            )
            status, body = _refused("FLOW-APPROVAL-NOT-SET-UP", "not a decision client", pending)
        elif "error" in query or not _PARAM.fullmatch(code):
            status, body = _refused("FLOW-API-UNAUTHENTICATED", "no code", pending)
        else:
            status, body = await self._decide(pending, code)
        rid = secrets.token_urlsafe(24)
        # The oldest unread answer gives way; the page then shows the task again.
        await self.state.put(
            "result",
            rid,
            cookie,
            asdict(_Result(pending.task, status, body)),
            ends=self.clock() + RESULT_TTL_S,
            limit=DECISION_LIMIT,
        )
        answer = RedirectResponse(
            f"/tasks/approvals/{pending.task}?decision={rid}",
            status_code=303,
            headers={"cache-control": "no-store"},
        )
        log.info("console decision answered %d (task %d)", status, pending.task)
        return answer

    async def _decision_token(self, pending: _Decision, code: str) -> str:
        """The access token with the decision scope of the person who asked."""
        try:
            tokens = await self._token_request(
                {
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.config.redirect_uri,
                    "code_verifier": pending.verifier,
                }
            )
            principal = await self._person(tokens["access_token"])
            id_token = tokens.get("id_token")
            if not isinstance(id_token, str):
                raise TokenError("no ID token")
            claims = await self.id_claims(id_token, pending.nonce)
        except TokenError as exc:
            raise RefusalError("FLOW-API-UNAUTHENTICATED", str(exc)) from exc
        except KeysUnavailableError as exc:
            raise RefusalError("FLOW-API-KEYS-UNAVAILABLE", str(exc)) from exc
        if principal.subject != pending.subject or claims["sub"] != pending.subject:
            raise RefusalError("FLOW-API-UNAUTHENTICATED", "another person")
        if DECIDE not in principal.scopes:
            log.warning(
                "console decision refused: the token of %s lacks the scope %s;"
                " approvals cannot be decided until the realm is set up (flow-doctor realm)",
                self.config.client_id,
                DECIDE,
            )
            raise RefusalError("FLOW-APPROVAL-NOT-SET-UP", "scope not granted")
        return str(tokens["access_token"])

    async def _decide(self, pending: _Decision, code: str) -> tuple[int, Any]:
        """Send the one decision with the token of the decision scope; the
        token lives in this call and is never stored (SE-48 b)."""
        if self._api is None:
            return _refused("FLOW-API-CONTROL-UNAVAILABLE", "no api", pending)
        try:
            token = await self._decision_token(pending, code)
        except RefusalError as exc:
            return _refused(exc.error.code, exc.error.detail, pending)
        headers = {
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
            "accept-language": pending.lang,
            "idempotency-key": pending.key,
            CORRELATION_HEADER: pending.correlation_id,
            **({trace_notice.HEADER: pending.notice} if pending.notice else {}),
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._api), base_url=self.config.url
        ) as inner:
            try:
                answer = await inner.post(
                    f"/api/v1/approvals/{pending.task}/decision",
                    content=json.dumps(pending.body).encode(),
                    headers=headers,
                )
                body = answer.json()
            except (httpx.HTTPError, ValueError):
                return _refused("FLOW-API-CONTROL-UNAVAILABLE", "no answer", pending)
        return answer.status_code, body

    async def decision_result(self, request: Request) -> Response:
        """The answer to a decision, once, to the session that asked for it."""
        lang = language(request.headers.get("accept-language"))
        found = await self._session(request)
        if found is None:
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "no session"), lang)
        rid = str(request.path_params["result"])
        # Sealed with the cookie of the session that asked: no other opens it.
        stored = await self.state.take("result", rid, found[0]) if _PARAM.fullmatch(rid) else None
        if stored is None:
            return _problem(ApiError("FLOW-API-NOT-FOUND", "no such result"), lang)
        result = _Result(**stored)
        return JSONResponse(
            {"task": result.task, "status": result.status, "body": result.body},
            headers={"cache-control": "no-store"},
        )

    # -- test runs with the silent sign-in at flow-engine (FL-05; ADR 0179) --------------

    def _forget_stale_trials(self) -> None:
        now = self.clock()
        for state in [s for s, t in self._trials.items() if t.started + TRIAL_TTL_S <= now]:
            del self._trials[state]
        for rid in [r for r, found in self._trial_results.items() if found.ends <= now]:
            del self._trial_results[rid]

    async def trial_start(self, request: Request) -> Response:
        """Keep the page's test run and send the browser silently to flow-engine."""
        lang = language(request.headers.get("accept-language"))
        found = await self._session(request)
        try:
            if found is None:
                raise RefusalError("FLOW-API-UNAUTHENTICATED", "no session")
            cookie, session = found
            if not _same_origin(request.headers, self.config.url) or not hmac.compare_digest(
                request.headers.get(CSRF_HEADER, "").encode(), session.csrf.encode()
            ):
                raise RefusalError("FLOW-API-FORBIDDEN", "csrf or origin")
            if not session.roles:
                raise RefusalError("FLOW-API-FORBIDDEN", "no flow role")
            key = request.headers.get("idempotency-key", "")
            if not 0 < len(key) <= KEY_MAX or not key.isprintable():
                raise RefusalError("FLOW-API-IDEMPOTENCY-KEY-REQUIRED", "Idempotency-Key")
            workflow, body, page = _trial_body(request.headers, await request.body())
            if self._control is None or self._api is None:
                raise RefusalError("FLOW-API-CONTROL-UNAVAILABLE", "no flow-control")
            self._forget_stale_trials()
            digest = _digest(cookie)
            # One open test run per session: a new start replaces the last one.
            for state in [s for s, t in self._trials.items() if t.session == digest]:
                del self._trials[state]
            if len(self._trials) >= TRIAL_LIMIT:
                raise RefusalError("FLOW-API-CONCURRENCY-LIMIT", "too many open test runs")
        except RefusalError as exc:
            return _problem(exc.error, lang)
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        self._trials[state] = _Trial(
            session=digest,
            subject=session.subject,
            verifier=verifier,
            nonce=nonce,
            workflow=workflow,
            body=body,
            key=key,
            correlation_id=platform_audit.correlation_of(request.headers),
            lang=lang,
            started=self.clock(),
            page=page,
        )
        params = {
            "response_type": "code",
            "client_id": names.ENGINE,
            "redirect_uri": self.config.url + TRIAL_CALLBACK,
            "scope": TRIAL_SCOPE,
            "prompt": "none",
            "state": state,
            "nonce": nonce,
            "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256",
        }
        joiner = "&" if "?" in self.config.authorize_url else "?"
        log.info("console test run asked for the silent sign-in (%s)", workflow)
        return JSONResponse(
            {"redirect": self.config.authorize_url + joiner + urlencode(params)},
            headers={"cache-control": "no-store"},
        )

    async def trial_callback(self, request: Request) -> Response:
        """The answer of the silent sign-in: run the test, drop the token."""
        query = request.query_params
        asked = [name for name, _ in query.multi_items()]
        if len(asked) != len(set(asked)) or not set(asked) <= TRIAL_CALLBACK_FIELDS:
            return self._failed("test run answer with unknown fields")
        state = query.get("state", "")
        pending = self._trials.get(state) if _PARAM.fullmatch(state) else None
        if pending is None:
            return self._failed("no open test run")
        if pending.started + TRIAL_TTL_S <= self.clock():
            del self._trials[state]
            return self._failed("test run expired")
        found = await self._session(request)
        if (
            found is None
            or not hmac.compare_digest(pending.session, _digest(found[0]))
            or found[1].subject != pending.subject
        ):
            # Another browser or person: the test run waits for its own session.
            return self._failed("test run of another session")
        del self._trials[state]
        code, error = query.get("code"), query.get("error")
        if (code is None) == (error is None) or (code is not None and not _PARAM.fullmatch(code)):
            status, body = _trial_refused(TRIAL_FAILED, "invalid_answer", pending.lang)
        elif error is not None:
            if error in TRIAL_SIGN_IN_ERRORS:
                # No fallback to a delegation or a service account (FL-15).
                status, body = _trial_refused(TRIAL_SIGN_IN, "sign in again", pending.lang)
            else:
                kind = error if _ERROR_CLASS.fullmatch(error) else "invalid_error"
                status, body = _trial_refused(TRIAL_FAILED, kind, pending.lang)
        else:
            status, body = 0, None
        rid = secrets.token_urlsafe(24)
        self._forget_stale_trials()
        while len(self._trial_results) >= TRIAL_LIMIT:
            del self._trial_results[next(iter(self._trial_results))]
        self._trial_results[rid] = _TrialResult(
            pending.session,
            pending.workflow,
            status,
            body,
            {"input": pending.body["input"], "approval": pending.body["approval"]},
            self.clock() + (TRIAL_RUN_S if status == 0 else RESULT_TTL_S),
        )
        if status == 0:
            # The page comes back at once and follows the walk (ADR 0226).
            task = asyncio.create_task(self._trial_follow(rid, found, pending, code or ""))
            self._trial_tasks.add(task)
            task.add_done_callback(self._trial_tasks.discard)
        return RedirectResponse(
            f"/workflows/{pending.workflow}/{TRIAL_PAGES[pending.page]}?trial={rid}",
            status_code=303,
            headers={"cache-control": "no-store"},
        )

    async def _trial_follow(
        self, rid: str, found: tuple[str, Session], pending: _Trial, code: str
    ) -> None:
        """Walk the test run and keep its answer for the page that follows it."""
        try:
            status, body = await self._trial_run(found, pending, code, rid)
        except Exception:  # noqa: BLE001 - the page must learn that it ended
            log.exception("console test run failed (%s)", pending.workflow)
            status, body = _trial_refused(TRIAL_FAILED, "test run failed", pending.lang)
        entry = self._trial_results.get(rid)
        if entry is not None:
            trial.forget(entry.trial)
            self._trial_results[rid] = replace(
                entry, status=status, body=body, ends=self.clock() + RESULT_TTL_S
            )
        log.info("console test run answered %d (%s)", status, pending.workflow)

    async def trials_settled(self) -> None:
        """Wait until every running test run has answered (tests, shutdown)."""
        while self._trial_tasks:
            await asyncio.gather(*list(self._trial_tasks), return_exceptions=True)

    async def _trial_run(
        self, found: tuple[str, Session], pending: _Trial, code: str, rid: str = ""
    ) -> tuple[int, Any]:
        """flow-control redeems the code and holds the token while the API
        walks the test run; the token is dropped in every case."""
        cookie, session = found
        if self._control is None or self._api is None:
            return _trial_refused("FLOW-API-CONTROL-UNAVAILABLE", "no flow-control", pending.lang)
        seed = hashlib.sha256(pending.nonce.encode()).hexdigest()
        with platform_audit.request(
            correlation_id=pending.correlation_id, azp=self.config.client_id
        ):
            try:
                held = await self._control.send(
                    "redeem_trial_code",
                    {
                        "code": code,
                        "verifier": pending.verifier,
                        "nonce": pending.nonce,
                        "redirect_uri": self.config.url + TRIAL_CALLBACK,
                        "subject": pending.subject,
                        "workflow": pending.workflow,
                        "actor": session.person or session.subject,
                    },
                    hashlib.sha256(f"redeem {seed}".encode()).hexdigest(),
                )
            except ApiError as exc:
                return exc.status, problem(exc, pending.lang)
            trial_id = held.get("trial") if isinstance(held, dict) else None
            if not isinstance(trial_id, str):
                return _trial_refused(TRIAL_FAILED, "no test run token", pending.lang)
            entry = self._trial_results.get(rid)
            if entry is not None:
                # The page reads the progress of this test run by its id.
                self._trial_results[rid] = replace(entry, trial=trial_id)
            try:
                await self._renew(cookie, session)
                return await self._trial_walk(session, pending, trial_id)
            except RefusalError as exc:
                return exc.error.status, problem(exc.error, pending.lang)
            finally:
                try:
                    await self._control.send(
                        "end_trial",
                        {"trial": trial_id, "subject": pending.subject},
                        hashlib.sha256(f"end {seed}".encode()).hexdigest(),
                    )
                except ApiError as exc:
                    # The custody drops the token when it expires all the same.
                    log.warning("end of a test run not confirmed: %s", exc.code)

    async def _trial_walk(
        self, session: Session, pending: _Trial, trial_id: str
    ) -> tuple[int, Any]:
        """The test run at the API with the session's token, as the page would
        send it, naming the test run whose token flow-control holds: its
        reading steps are read under the person (ADR 0180)."""
        assert self._api is not None  # noqa: S101 - checked by the caller
        path = (
            "/api/v1/workflows/test-run"
            if "definition" in pending.body
            else f"/api/v1/workflows/{pending.workflow}/test-run"
        )
        headers = {
            "authorization": f"Bearer {session.access_token}",
            "content-type": "application/json",
            "accept-language": pending.lang,
            "idempotency-key": pending.key,
            CORRELATION_HEADER: pending.correlation_id,
        }
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self._api), base_url=self.config.url
        ) as inner:
            try:
                sent = {**pending.body, trial.TRIAL: trial_id}
                answer = await inner.post(path, content=json.dumps(sent).encode(), headers=headers)
                body = answer.json()
            except (httpx.HTTPError, ValueError):
                return _trial_refused("FLOW-API-CONTROL-UNAVAILABLE", "no answer", pending.lang)
        return answer.status_code, body

    async def trial_result(self, request: Request) -> Response:
        """The answer to a test run, once, to the session that started it."""
        lang = language(request.headers.get("accept-language"))
        found = await self._session(request)
        if found is None:
            return _problem(ApiError("FLOW-API-UNAUTHENTICATED", "no session"), lang)
        self._forget_stale_trials()
        rid = str(request.path_params["result"])
        result = self._trial_results.get(rid) if _PARAM.fullmatch(rid) else None
        if result is None or not hmac.compare_digest(result.session, _digest(found[0])):
            return _problem(ApiError("FLOW-API-NOT-FOUND", "no such result"), lang)
        if result.status == 0:
            # Still walking: what it did so far, read as often as the page wants.
            done = trial.progress(result.trial) if result.trial else None
            return JSONResponse(
                {
                    "workflow": result.workflow,
                    "running": True,
                    "progress": done or {"steps": [], "not_reached": []},
                    **result.request,
                },
                headers={"cache-control": "no-store"},
            )
        del self._trial_results[rid]
        return JSONResponse(
            {
                "workflow": result.workflow,
                "status": result.status,
                "body": result.body,
                **result.request,
            },
            headers={"cache-control": "no-store"},
        )

    # -- the API with the session -----------------------------------------------------

    async def _renew(self, cookie: str, session: Session) -> None:
        """Renew the tokens of ``session`` when they are due, one request at a
        time: a refresh token is good for one use, and a second use makes the
        identity provider end the session. The request that marks the stored
        row renews; every other one, on any replica, waits and takes its result."""
        while session.expires - self.clock() <= RENEW_MARGIN_S:
            if not session.refresh_token:
                await self._ended(cookie, "session expired")
            if not session.renewing:
                until = self.clock() + RENEW_LEASE_S
                if await self.sessions.claim_renewal(cookie, session, until):
                    # The refresh token is used once it is sent: a request that
                    # is cancelled meanwhile does not take the renewal with it.
                    task = asyncio.create_task(self._renew_claimed(cookie, session))
                    self._renewals.add(task)
                    task.add_done_callback(self._renewals.discard)
                    await asyncio.shield(task)
                    return
            elif session.renewing <= self.clock():
                # The renewal never came back (its process ended). Whether its
                # refresh token was used is unknown, so it is not sent again.
                await self._ended(cookie, "renewal not finished")
            else:
                await asyncio.sleep(RENEW_POLL_S)
            current = await self.sessions.get(cookie)
            if current is None:
                raise RefusalError("FLOW-API-UNAUTHENTICATED", "session ended")
            session.take(current)

    async def _ended(self, cookie: str, reason: str) -> NoReturn:
        await self.sessions.drop(cookie)
        log.info("console session ended: %s", reason)
        raise RefusalError("FLOW-API-UNAUTHENTICATED", reason)

    async def _renew_claimed(self, cookie: str, session: Session) -> None:
        try:
            async with asyncio.timeout(RENEW_TIMEOUT_S):
                tokens = await self._token_request(
                    {"grant_type": "refresh_token", "refresh_token": session.refresh_token}
                )
                principal = await self._person(tokens["access_token"])
                if principal.subject != session.subject:
                    raise TokenError("renewed token of another person")
                roles = await self._roles(principal)
        except (RefusalError, TokenError, TimeoutError):
            await self._ended(cookie, "renewal refused")
        except Exception:  # the waiting requests must not wait for the lease
            log.exception("console session not renewed")
            await self._ended(cookie, "renewal failed")
        session.access_token = tokens["access_token"]
        session.refresh_token = str(tokens.get("refresh_token") or session.refresh_token)
        session.expires = principal.expires
        # An active session lives on as long as the issuer session does.
        session.ends = _ends(self.clock(), session.started, tokens, principal)
        session.roles = roles
        session.renewing = 0.0
        await self.sessions.save(cookie, session, TOKEN_FIELDS)

    async def bearer(self, scope: Scope) -> Scope:
        """``scope`` with the person's token for a call with the session cookie;
        unchanged for a call with its own bearer token or without the cookie."""
        connection = HTTPConnection(scope)
        if "authorization" in connection.headers or SESSION_COOKIE not in connection.cookies:
            return scope
        found = await self._session(connection)
        if found is None:
            raise RefusalError("FLOW-API-UNAUTHENTICATED", "no session")
        cookie, session = found
        if scope["method"] not in SAFE_METHODS:
            csrf = connection.headers.get(CSRF_HEADER, "")
            if not _same_origin(connection.headers, self.config.url) or not hmac.compare_digest(
                csrf.encode(), session.csrf.encode()
            ):
                raise RefusalError("FLOW-API-FORBIDDEN", "csrf or origin")
        await self._renew(cookie, session)
        headers = [h for h in scope["headers"] if h[0] not in (b"cookie", b"authorization")]
        headers.append((b"authorization", b"Bearer " + session.access_token.encode("ascii")))
        return {**scope, "headers": headers}


# A Keycloak user id: never a name to show.
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
# Shown in the frame when the tokens carry no name at all.
NO_NAME = "–"


def _name(claims: Mapping[str, Any], principal: Principal) -> str:
    """The display name of the person for the frame's account menu: the
    ``name`` of the ID token, else given and family name, the account name,
    the e-mail address. A token without the claims of the ``profile`` scope
    has none of them; then never the subject (a user id), but ``NO_NAME``."""
    parts = (claims.get("given_name"), claims.get("family_name"))
    full = " ".join(p.strip() for p in parts if isinstance(p, str) and p.strip())
    found = (
        claims.get("name"),
        full,
        claims.get("preferred_username"),
        principal.name,
        claims.get("email"),
        principal.subject,
    )
    for value in found:
        if (
            isinstance(value, str)
            and value.strip()
            and value.isprintable()
            and not _UUID.match(value.strip())
        ):
            return value.strip()[:NAME_MAX]
    return NO_NAME


def _account(claims: Mapping[str, Any], principal: Principal) -> str:
    """The account name the person signs in with, or empty."""
    for value in (claims.get("preferred_username"), principal.name):
        if isinstance(value, str) and value and value.isprintable():
            return value[:NAME_MAX]
    return ""


def _ends(now: float, started: float, tokens: Mapping[str, Any], principal: Principal) -> float:
    """End of the session: the refresh token's end, else the access token's;
    never later than :data:`SESSION_MAX_S` after the sign-in at ``started``."""
    refresh = tokens.get("refresh_expires_in")
    if tokens.get("refresh_token") and isinstance(refresh, int) and refresh > 0:
        return min(now + refresh, started + SESSION_MAX_S)
    return min(principal.expires, started + SESSION_MAX_S)


def _trial_refused(code: str, detail: str, lang: str) -> tuple[int, Any]:
    """A test run the console does not start, as the API would say it."""
    error = ApiError(code, detail)
    return error.status, problem(error, lang)


def _trial_body(headers: Headers, raw: bytes) -> tuple[str, dict[str, Any], str]:
    """The checked test run of the page: the workflow of the page, at most a
    definition of the editor, input, approval choice and samples as the
    test-run route checks them (:func:`trial.request`), and the page the
    result goes back to."""
    invalid = "FLOW-API-INVALID-REQUEST"
    kind = headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "application/json" or len(raw) > TRIAL_MAX_BYTES:
        raise RefusalError(invalid, "a JSON object of at most 512 KiB")
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RefusalError(invalid, "not JSON") from exc
    if not isinstance(body, dict):
        raise RefusalError(invalid, "not an object")
    unknown = sorted(set(body) - TRIAL_FIELDS)
    if unknown:
        raise RefusalError(invalid, f"unknown fields {unknown}")
    workflow = body.get("workflow")
    if not isinstance(workflow, str) or not _WORKFLOW.fullmatch(workflow):
        raise RefusalError(invalid, "workflow")
    try:
        checked = trial.request({k: v for k, v in body.items() if k in trial.FIELDS})
    except ApiError as exc:
        raise RefusalError(exc.code, exc.detail) from exc
    if "definition" in body:
        definition = body["definition"]
        if not isinstance(definition, str) or not 0 < len(definition) <= TRIAL_DEFINITION_MAX:
            raise RefusalError(invalid, "definition")
        checked["definition"] = definition
    page = body.get("page", "test")
    if page not in TRIAL_PAGES:
        raise RefusalError(invalid, "page")
    return workflow, checked, page


def _refused(code: str, detail: str, pending: _Decision) -> tuple[int, Any]:
    """A decision the console refuses itself, as the API would say it."""
    error = ApiError(code, detail)
    return error.status, problem(error, pending.lang)


def _decision_body(headers: Headers, raw: bytes) -> tuple[int, dict[str, Any]]:
    """The checked decision of the page: exactly the task and the fields of the
    decision route, each of its type and length (SE-48, T-26)."""
    invalid = "FLOW-API-INVALID-REQUEST"
    kind = headers.get("content-type", "").split(";")[0].strip().lower()
    if kind != "application/json" or len(raw) > DECISION_MAX_BYTES:
        raise RefusalError(invalid, "a JSON object of at most 32 KiB")
    try:
        body = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RefusalError(invalid, "not JSON") from exc
    if not isinstance(body, dict):
        raise RefusalError(invalid, "not an object")
    unknown = sorted(set(body) - DECISION_FIELDS)
    if unknown:
        raise RefusalError(invalid, f"unknown fields {unknown}")
    task, outcome, digest = body.get("task"), body.get("outcome"), body.get("parameter_hash")
    if type(task) is not int or not 0 < task <= TASK_MAX:
        raise RefusalError(invalid, "task")
    for name, value, most in (
        ("outcome", outcome, OUTCOME_MAX),
        ("parameter_hash", digest, HASH_MAX),
    ):
        if not isinstance(value, str) or not 0 < len(value) <= most or not value.isprintable():
            raise RefusalError(invalid, name)
    decision: dict[str, Any] = {"outcome": outcome, "parameter_hash": digest}
    if "form" in body:
        form = body["form"]
        if not isinstance(form, dict) or len(json.dumps(form)) > DECISION_FORM_MAX_BYTES:
            raise RefusalError(invalid, "form")
        decision["form"] = form
    if "comment" in body:
        comment = body["comment"]
        if (
            not isinstance(comment, str)
            or not 0 < len(comment) <= COMMENT_MAX
            or not comment.strip()
            or any(not c.isprintable() and c not in "\n\t" for c in comment)
        ):
            raise RefusalError(invalid, "comment")
        decision["comment"] = comment
    return task, decision


def _is_form(request: Request) -> bool:
    kind = request.headers.get("content-type", "").split(";")[0].strip().lower()
    return kind == "application/x-www-form-urlencoded"


async def _small_form(
    request: Request, fields: set[str], *, csrf_field: str = ""
) -> dict[str, str]:
    """A bounded urlencoded form with exactly ``fields``, each once. Without
    the field ``csrf_field`` (the synchronizer token) the answer is 403."""
    if not _is_form(request):
        raise RefusalError("FLOW-API-INVALID-REQUEST", "not a form")
    raw = await request.body()
    if len(raw) > FORM_MAX_BYTES:
        raise RefusalError("FLOW-API-INVALID-REQUEST", "form too large")
    try:
        pairs = parse_qsl(raw.decode("ascii"), strict_parsing=True)
    except (UnicodeDecodeError, ValueError) as exc:
        raise RefusalError("FLOW-API-INVALID-REQUEST", "malformed form") from exc
    names_ = [name for name, _ in pairs]
    if csrf_field and csrf_field not in names_:
        raise RefusalError("FLOW-API-FORBIDDEN", "no csrf token")
    if sorted(names_) != sorted(fields):
        raise RefusalError("FLOW-API-INVALID-REQUEST", "unexpected fields")
    return dict(pairs)


async def _not_found(_request: Request) -> Response:
    return PlainTextResponse("Not found\n", status_code=404)


def _problem(error: ApiError, lang: str) -> JSONResponse:
    return JSONResponse(
        problem(error, lang),
        status_code=error.status,
        media_type="application/problem+json",
        headers={"cache-control": "no-store"},
    )


class ConsoleHeaders:
    """ASGI middleware: the console's content policy on every answer of the
    console; only the signed-out page brings its own, stricter one."""

    def __init__(self, policy: str, app: ASGIApp) -> None:
        self.app = app
        self.headers = ((b"content-security-policy", policy.encode()), *CONSOLE_HEADERS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        own = scope.get("path") in (SIGNED_OUT_PATH, LOGO_PATH)

        async def guarded(message: Message) -> None:
            if message["type"] == "http.response.start":
                given = message.get("headers", [])
                policy = [h for h in given if h[0].lower() == b"content-security-policy"]
                fixed = self.headers[1:] if own and policy else self.headers
                names_ = {name for name, _ in fixed}
                kept = [h for h in given if h[0].lower() not in names_]
                message = {**message, "headers": [*kept, *fixed]}
            await send(message)

        await self.app(scope, receive, guarded)


def in_front_of(
    api: ASGIApp,
    env: Mapping[str, str],
    http: httpx.AsyncClient,
    pool: asyncpg.Pool | None = None,
    control: TrialControl | None = None,
    *,
    checks: Callable[[Principal], Awaitable[bool]] | None = None,
    accounts: Callable[[Principal], Awaitable[str]] | None = None,
) -> ASGIApp:
    """flow-api with the console in front when ``FLOW_CONSOLE_CLIENT_KEY`` is
    set; the API unchanged otherwise. With ``pool`` the console's state lives
    in the database, shared by every replica (ADR 0178). ``control`` is
    flow-control, which redeems and holds the token of a test run (ADR 0179).
    ``checks`` tells the check persons of the smoke test (FLO-20-A1),
    ``accounts`` the account name of a person whose tokens carry none."""
    config = config_from_env(env)
    if config is None:
        return api
    mapping = ClaimMapping.from_env(dict(env))
    audience = env.get("FLOW_OIDC_AUDIENCE", names.API)
    state = ConsoleState(PgRows(pool)) if pool is not None else None
    prefs = None
    if config.prefs_url:
        audit: AuditSink | None = None
        if pool is not None and platform_audit.stack_mode(env):

            async def audit(row: Mapping[str, object]) -> None:
                await platform_audit.record_step_call(pool, row)

        else:
            # One papaia.audit/1 row per write (W-17) needs the database and
            # the stack's forwarder; without them the frame writes nothing.
            log.warning(
                "console: prefs writes are not audited (no database or PAPAIA_MODE"
                " is not suite), so the frame refuses them; pages still read prefs"
            )
        prefs = ConsolePrefs(
            config.prefs_url,
            console_tasks.exchange_client(config),
            audit=audit,
            writer=platform_audit.writer_name(),
            client_id=config.client_id,
            domain=config.prefs_cookie_domain,
        )
    return Console(
        config,
        http,
        mapping=mapping,
        audience=audience,
        state=state,
        prefs=prefs,
        control=control,
        checks=checks,
        accounts=accounts,
    ).gateway(api)


class Gateway:
    """The console in front of the API (see the module text)."""

    def __init__(self, console: Console, api: ASGIApp) -> None:
        self.console = console
        self.api = api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.api(scope, receive, send)
            return
        path = str(scope["path"])
        if not (path in API_PATHS or path.startswith(API_PREFIXES)):
            await self.console.app(scope, receive, send)
            return
        try:
            scope = await self.console.bearer(scope)
        except RefusalError as exc:
            lang = language(Headers(scope=scope).get("accept-language"))
            await _problem(exc.error, lang)(scope, receive, send)
            return
        await self.api(scope, receive, send)
