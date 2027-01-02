"""The grant page of the delegation ``flow.run`` at the holder (FL-15, FL-22,
sicherheit 1.10, oberflaeche 2.5; RE-69, RE-80, E-22, Ä-57; ADR 0139).

Target ``flow:delegation`` = ``{public_url}/delegation?return_to={from}``.
Me, Studio, Assistant and the pages of Flow only point here; nobody else runs
a fresh sign-in for this step.

* ``GET /delegation`` shows the card "Vollmacht für Ihre Abläufe" with the
  lifetime in force (``delegations.idle_days`` / ``delegations.max_days`` of
  :class:`~papaia_flow_services.run_delegation.Limits`, never a number in the
  code) and the buttons "Vollmacht erteilen" and "Abbrechen".
* ``POST /delegation`` ``action=grant`` starts the code flow with PKCE
  ``S256`` at ``flow-engine``: ``scope=openid offline_access``,
  ``prompt=login``, ``max_age=300``. The person enters the password exactly
  once, at the IdP (federated persons sign in at the upstream provider).
  ``action=cancel`` returns without a grant.
* ``GET /auth/delegation/callback`` redeems the code with ``private_key_jwt``,
  checks the ID token and grants the delegation with the offline token
  (:meth:`RunDelegations.grant`, which needs a sign-in at most 300 s old and
  writes the governance entry and the ``papaia.audit/1`` row with the
  correlation id of the request). It answers with ``303`` to ``return_to``
  and the receipt date: ``?delegation=granted&delegation_until=<date>``,
  plus ``pk_idem`` so the origin runs its deferred action exactly once.

``return_to`` is a ``from`` value (``<module>:<target>:<key>``) and leads
only to an address the platform catalog names
(:func:`~papaia_flow_services.return_path.resolve_from`); anything else is
discarded without a message, and the receipt stays on this page.

The pending grant (state, nonce, PKCE verifier, return target) is sealed into
a cookie ``__Host-flow-delegation`` (``HttpOnly``, ``Secure``,
``SameSite=Lax``, ten minutes) with a key derived from the delegation key, so
the answer of the IdP is accepted only in the browser that started the
grant, and it is cleared with every answer. The page serves nothing of the
person and keeps no token: the offline token goes sealed into the store.

The origin of the form (CSRF of a grant of standing rights; FLOW-107,
addendum to ADR 0139). ``POST /delegation`` is accepted only when ``Origin``
equals the origin of ``FLOW_PUBLIC_URL`` exactly (scheme, host and port) and
``Sec-Fetch-Site``, when sent, is ``same-origin``. ``Origin: null``, any
other origin and a missing ``Origin`` are refused with 403; there is no
fallback, neither on ``Sec-Fetch-Site`` nor on a token, and the expected
origin never comes from a request header (``Host``, ``X-Forwarded-*``).
So that a browser sends the real origin, every answer of the page carries
``Referrer-Policy: same-origin`` (:data:`REFERRER_POLICY`): with
``no-referrer`` Chromium sends the form POST with ``Origin: null``.
``same-origin`` rather than ``strict-origin``: the address of the page
(``return_to``, ``pk_idem``) stays within the installation and neither the
identity provider nor the return target learns even the origin from a
``Referer``. No other header of the page (no CSP ``form-action`` or
``sandbox``, no ``Cross-Origin-*``) and no redirect stands between the card
and its POST. A refusal is logged with its reason code, its status and the
``Origin`` value (bounded, printable only); never a cookie, token or body.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import html
import json
import logging
import os
import re
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from papaia_kit import catalog as kit
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response
from starlette.routing import Route

from papaia_flow_services import platform_audit
from papaia_flow_services.return_path import resolve_from
from papaia_flow_services.run_delegation import (
    CLIENT_ID,
    FRESH_S,
    CodeRedeemer,
    Delegation,
    DelegationError,
    Limits,
    SignedIn,
)

__all__ = [
    "CALLBACK_PATH",
    "COOKIE",
    "PATH",
    "REFERRER_POLICY",
    "DelegationPage",
    "GrantState",
    "SignedIn",
]

log = logging.getLogger("papaia.flow.delegation")

PATH = "/delegation"
CALLBACK_PATH = "/auth/delegation/callback"
COOKIE = "__Host-flow-delegation"
STATE_TTL_S = 600
SCOPE = "openid offline_access"
BODY_MAX = 4096
COOKIE_MAX = 2048
DESCRIPTION_MAX = 1024
_STATE = re.compile(r"[A-Za-z0-9_-]{43}")
_PK_IDEM = re.compile(r"[A-Za-z0-9-]{1,64}")
_CODE = re.compile(r"[\x21-\x7e]{1,4096}")
_ERROR = re.compile(r"[a-z_]{1,64}")
_TEXT = re.compile(r"[\x20-\x7e]{0,512}")
_UNPRINTABLE = re.compile(r"[^\x20-\x7e]")
# What of a refused Origin goes into the log: printable, at most this long.
ORIGIN_LOGGED_MAX = 128
# The policy of every answer of the page: the form POST carries the real
# origin, nothing of the page's address leaves the installation.
REFERRER_POLICY = "same-origin"
_AAD = b"papaia-flow delegation grant"
_HKDF_INFO = b"papaia-flow delegation grant state v1"
_PAGE_FIELDS = frozenset({"return_to", "pk_idem"})
_FORM_FIELDS = frozenset({"action", "return_to", "pk_idem"})
# The answer of the IdP (RFC 6749 4.1.2, RFC 9207 ``iss``, Keycloak ``session_state``).
_CALLBACK_FIELDS = frozenset(
    {"state", "code", "error", "error_description", "error_uri", "iss", "session_state"}
)

WEEKDAYS = {
    "de": ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"),
    "en": ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"),
}
MONTHS = {
    "de": (
        "Januar", "Februar", "März", "April", "Mai", "Juni",
        "Juli", "August", "September", "Oktober", "November", "Dezember",
    ),
    "en": (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ),
}  # fmt: skip

# The card and the receipt (FL-15, UXA-P08, UXA-S14: never "once").
TEXTS: dict[str, dict[str, str]] = {
    "de": {
        "title": "Vollmacht für Ihre Abläufe",
        "card": (
            "Flow führt die Schritte Ihrer Abläufe in Ihrem Namen aus, auch wenn Sie gerade"
            " nicht angemeldet sind: Abläufe, die Sie starten, und Abläufe, die von selbst"
            " unter Ihrem Konto starten (Zeitplan, neue E-Mail, neue Datei). Sie gilt, solange"
            " Sie Abläufe mindestens alle {idle} Tage"
            " nutzen, höchstens bis {until}. Ein Start nach Zeitplan oder durch ein Ereignis"
            " zählt dabei nicht. Zur Bestätigung geben Sie Ihr Kennwort erneut ein."
            " Entziehen können Sie die Vollmacht jederzeit in Mein Bereich unter"
            " „In meinem Namen“."
        ),
        "grant": "Vollmacht erteilen",
        "cancel": "Abbrechen",
        "receipt": "Vollmacht erteilt bis {until}.",
        "cancelled": "Es wurde keine Vollmacht erteilt.",
        "invalid": "Die Anfrage ist ungültig. Es wurde keine Vollmacht erteilt.",
        "foreign": "Diese Anfrage kommt nicht von der Erteilungsseite.",
        "no_pending": (
            "Diese Anmeldung gehört zu keiner offenen Erteilung. Es wurde keine Vollmacht erteilt."
        ),
        "fresh_login": (
            "Die Anmeldung liegt zu lange zurück. Es wurde keine Vollmacht erteilt; bitte"
            " erteilen Sie sie erneut."
        ),
        "refused": "Der Anmeldedienst hat die Anmeldung nicht bestätigt. Es wurde keine"
        " Vollmacht erteilt.",
        "unavailable": (
            "Der Anmeldedienst antwortet gerade nicht. Es wurde keine Vollmacht erteilt;"
            " bitte versuchen Sie es später erneut."
        ),
    },
    "en": {
        "title": "Delegation for your workflows",
        "card": (
            "Flow runs the steps of your workflows on your behalf, also while you are not"
            " signed in: workflows you start and workflows that start by themselves under"
            " your account (a schedule, a new mail, a new file). It stays valid as long as you"
            " use workflows at least every {idle}"
            " days, at most until {until}. A start by a schedule or an event does not count."
            " To confirm, enter your password again. You can"
            " revoke the delegation at any time in My area under “On my behalf”."
        ),
        "grant": "Grant delegation",
        "cancel": "Cancel",
        "receipt": "Delegation granted until {until}.",
        "cancelled": "No delegation was granted.",
        "invalid": "The request is not valid. No delegation was granted.",
        "foreign": "This request does not come from the grant page.",
        "no_pending": "This sign-in belongs to no open grant. No delegation was granted.",
        "fresh_login": (
            "The sign-in is too long ago. No delegation was granted; please grant it again."
        ),
        "refused": "The sign-in service did not confirm the sign-in. No delegation was granted.",
        "unavailable": (
            "The sign-in service does not answer right now. No delegation was granted;"
            " please try again later."
        ),
    },
}
LANGUAGES = tuple(TEXTS)


def long_date(day: dt.date, lang: str) -> str:
    """``Freitag, 21. Mai 2027`` / ``Friday, 21 May 2027``."""
    weekday, month = WEEKDAYS[lang][day.weekday()], MONTHS[lang][day.month - 1]
    if lang == "de":
        return f"{weekday}, {day.day}. {month} {day.year}"
    return f"{weekday}, {day.day} {month} {day.year}"


def card_text(limits: Limits, now: dt.datetime, zone: ZoneInfo, lang: str) -> str:
    """The sentence of the card from the lifetime in force (E-22, Ä-57)."""
    until = (now + dt.timedelta(days=limits.max_days)).astimezone(zone).date()
    return TEXTS[lang]["card"].format(idle=limits.idle_days, until=long_date(until, lang))


def receipt_text(delegation: Delegation, zone: ZoneInfo, lang: str) -> str:
    """ "Vollmacht erteilt bis <date>." with the end of the delegation."""
    return TEXTS[lang]["receipt"].format(until=long_date(_until(delegation, zone), lang))


def _until(delegation: Delegation, zone: ZoneInfo) -> dt.date:
    # The latest end, "at most until" of the card: the idle end moves with use.
    return delegation.max_expires_at.astimezone(zone).date()


def language(accept: str) -> str:
    """German unless the browser prefers English (Accept-Language)."""
    best, weight = "de", -1.0
    for item in accept.split(",")[:20]:
        tag, _, params = item.strip().partition(";")
        q = 1.0
        if params.strip().startswith("q="):
            try:
                q = float(params.strip()[2:])
            except ValueError:
                continue
        lang = tag.strip().lower()[:2]
        if lang in TEXTS and q > weight:
            best, weight = lang, q
    return best


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# -- the pending grant --------------------------------------------------------------------


@dataclass(frozen=True)
class Pending:
    state: str
    nonce: str
    verifier: str = field(repr=False)
    return_to: str
    pk_idem: str
    lang: str
    expires: float

    @property
    def challenge(self) -> str:
        return _b64(hashlib.sha256(self.verifier.encode("ascii")).digest())


@dataclass(frozen=True)
class GrantState:
    """Seals a pending grant into its cookie (AES-256-GCM, a key derived from
    the delegation key with HKDF; ISB-P13: no second key to mount)."""

    key: bytes = field(repr=False)

    @classmethod
    def of(cls, delegation_key: bytes) -> GrantState:
        hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_INFO)
        return cls(hkdf.derive(delegation_key))

    def new(self, *, return_to: str, pk_idem: str, lang: str, now: float) -> Pending:
        return Pending(
            state=_b64(os.urandom(32)),
            nonce=_b64(os.urandom(32)),
            verifier=_b64(os.urandom(48)),
            return_to=return_to,
            pk_idem=pk_idem,
            lang=lang,
            expires=now + STATE_TTL_S,
        )

    def seal(self, pending: Pending) -> str:
        plain = json.dumps(
            {
                "s": pending.state,
                "n": pending.nonce,
                "v": pending.verifier,
                "r": pending.return_to,
                "p": pending.pk_idem,
                "l": pending.lang,
                "e": pending.expires,
            },
            separators=(",", ":"),
        ).encode()
        nonce = os.urandom(12)
        return _b64(nonce + AESGCM(self.key).encrypt(nonce, plain, _AAD))

    def open(self, sealed: str, state: str, *, now: float) -> Pending:
        """The pending grant of ``state``; ``invalid`` for another state,
        another key, a changed or an expired cookie."""
        try:
            if len(sealed) > COOKIE_MAX:
                raise ValueError("too long")
            raw = _unb64(sealed)
            plain = AESGCM(self.key).decrypt(raw[:12], raw[12:], _AAD)
            data = json.loads(plain)
            pending = Pending(
                state=str(data["s"]),
                nonce=str(data["n"]),
                verifier=str(data["v"]),
                return_to=str(data["r"]),
                pk_idem=str(data["p"]),
                lang=str(data["l"]) if data["l"] in TEXTS else "de",
                expires=float(data["e"]),
            )
        except (InvalidTag, ValueError, KeyError, TypeError) as exc:
            raise DelegationError("invalid", "no pending grant") from exc
        if not hmac.compare_digest(pending.state.encode(), state.encode()):
            raise DelegationError("invalid", "another grant")
        if now >= pending.expires:
            raise DelegationError("invalid", "the pending grant expired")
        return pending


# -- the page -----------------------------------------------------------------------------


class Granter(Protocol):
    """The store side (:class:`~papaia_flow_services.run_delegation.RunDelegations`)."""

    @property
    def limits(self) -> Limits: ...

    async def grant(
        self, sub: str, refresh_token: str, *, auth_time: float, actor: str | None = None
    ) -> Delegation: ...


class _RefusedError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _logged(origin: str | None) -> str:
    """The ``Origin`` value for the log: printable and bounded, or ``-``."""
    if origin is None:
        return "-"
    shown = _UNPRINTABLE.sub("?", origin[: ORIGIN_LOGGED_MAX + 1])
    if len(shown) > ORIGIN_LOGGED_MAX:
        shown = shown[:ORIGIN_LOGGED_MAX] + "…"
    return f"'{shown}'"


def _fields(items: list[tuple[str, str]], allowed: frozenset[str]) -> dict[str, str]:
    """One value per known field; an unknown or repeated field is refused."""
    out: dict[str, str] = {}
    for name, value in items:
        if name not in allowed or name in out:
            raise _RefusedError(400, "invalid")
        out[name] = value
    return out


def _pk_idem(value: str | None) -> str:
    if value is None or value == "":
        return ""
    if not _PK_IDEM.fullmatch(value):
        raise _RefusedError(400, "invalid")
    return value


@dataclass
class DelegationPage:
    public_url: str
    authorize_url: str
    delegations: Granter
    idp: CodeRedeemer
    states: GrantState
    catalog: Callable[[], kit.Catalog | None]
    zone: ZoneInfo
    clock: Callable[[], float] = time.time
    client_id: str = CLIENT_ID

    def __post_init__(self) -> None:
        for name in ("public_url", "authorize_url"):
            parts = urllib.parse.urlsplit(getattr(self, name))
            if parts.scheme != "https" or not parts.netloc or parts.query or parts.fragment:
                raise ValueError(f"{name} must be an https address without query")
        self.public_url = self.public_url.rstrip("/")

    @property
    def redirect_uri(self) -> str:
        return self.public_url + CALLBACK_PATH

    @property
    def origin(self) -> str:
        parts = urllib.parse.urlsplit(self.public_url)
        return f"{parts.scheme}://{parts.netloc}"

    def app(self) -> Starlette:
        return Starlette(
            routes=[
                Route(PATH, self._page, methods=["GET", "POST"]),
                Route(CALLBACK_PATH, self._callback, methods=["GET"]),
            ]
        )

    # -- returning ------------------------------------------------------------------------

    def _return_url(self, return_to: str) -> str | None:
        try:
            return resolve_from(self.catalog(), return_to) if return_to else None
        except (KeyError, TypeError, ValueError):
            return None

    def _kept(self, return_to: str | None) -> str:
        """``return_to`` only when the catalog resolves it: never echoed otherwise."""
        value = return_to or ""
        return value if self._return_url(value) is not None else ""

    # -- the card and the start -------------------------------------------------------------

    async def _page(self, request: Request) -> Response:
        lang = language(request.headers.get("accept-language", ""))
        try:
            if request.method == "GET":
                asked = _fields(request.query_params.multi_items(), _PAGE_FIELDS)
                return self._card(
                    lang, self._kept(asked.get("return_to")), _pk_idem(asked.get("pk_idem"))
                )
            return await self._start(request, lang)
        except _RefusedError as refused:
            return self._message(lang, refused.status, refused.message)

    def _from_the_card(self, request: Request) -> None:
        """The POST comes from the card of this installation: ``Origin`` is
        exactly the configured origin, never ``null``, never missing, never
        derived from the request; ``Sec-Fetch-Site``, when sent, agrees."""
        origins = request.headers.getlist("origin")
        sites = request.headers.getlist("sec-fetch-site")
        origin = origins[0] if len(origins) == 1 else None
        if (
            origin is None
            or not hmac.compare_digest(origin.encode(), self.origin.encode())
            or sites not in ([], ["same-origin"])
        ):
            shown = _logged(", ".join(origins) if origins else None)
            log.info("delegation grant refused: foreign (403), origin %s", shown)
            raise _RefusedError(403, "foreign")

    async def _start(self, request: Request, lang: str) -> Response:
        self._from_the_card(request)
        if request.headers.get("content-type", "").split(";")[0].strip() != (
            "application/x-www-form-urlencoded"
        ):
            raise _RefusedError(400, "invalid")
        # Read at most BODY_MAX bytes: a larger body is refused unread.
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > BODY_MAX:
                raise _RefusedError(400, "invalid")
        try:
            items = urllib.parse.parse_qsl(
                body.decode("utf-8"), keep_blank_values=True, strict_parsing=bool(body),
                max_num_fields=len(_FORM_FIELDS),
            )  # fmt: skip
        except (UnicodeDecodeError, ValueError) as exc:
            raise _RefusedError(400, "invalid") from exc
        form = _fields(items, _FORM_FIELDS)
        return_to = self._kept(form.get("return_to"))
        pk_idem = _pk_idem(form.get("pk_idem"))
        action = form.get("action")
        if action == "cancel":
            return self._back(lang, return_to, None)
        if action != "grant":
            raise _RefusedError(400, "invalid")
        pending = self.states.new(return_to=return_to, pk_idem=pk_idem, lang=lang, now=self.clock())
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": self.redirect_uri,
                "scope": SCOPE,
                "state": pending.state,
                "nonce": pending.nonce,
                "code_challenge": pending.challenge,
                "code_challenge_method": "S256",
                # The one password prompt of the grant (D-09): a fresh sign-in.
                "prompt": "login",
                "max_age": str(FRESH_S),
            },
            quote_via=urllib.parse.quote,
        )
        answer = RedirectResponse(f"{self.authorize_url}?{query}", status_code=303)
        answer.set_cookie(
            COOKIE,
            self.states.seal(pending),
            max_age=STATE_TTL_S,
            path="/",
            secure=True,
            httponly=True,
            samesite="lax",
        )
        return _hardened(answer)

    # -- the answer of the IdP -------------------------------------------------------------

    async def _callback(self, request: Request) -> Response:
        lang = language(request.headers.get("accept-language", ""))
        try:
            answer = await self._answer(request, lang)
        except _RefusedError as refused:
            answer = self._message(lang, refused.status, refused.message)
        # The pending grant is used up by every answer, also a refused one.
        answer.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")
        return answer

    async def _answer(self, request: Request, lang: str) -> Response:
        asked = _fields(request.query_params.multi_items(), _CALLBACK_FIELDS)
        state = asked.get("state", "")
        code, error = asked.get("code"), asked.get("error")
        if (
            not _STATE.fullmatch(state)
            or (code is None) == (error is None)
            or (code is not None and not _CODE.fullmatch(code))
            or (error is not None and not _ERROR.fullmatch(error))
            or not _TEXT.fullmatch(asked.get("iss", ""))
            # Only bounded: the description is never shown or logged.
            or len(asked.get("error_description", "")) > DESCRIPTION_MAX
        ):
            raise _RefusedError(400, "invalid")
        sealed = request.cookies.get(COOKIE)
        if not sealed:
            raise _RefusedError(400, "no_pending")
        try:
            pending = self.states.open(sealed, state, now=self.clock())
        except DelegationError as exc:
            raise _RefusedError(400, "no_pending") from exc
        lang = pending.lang
        if error is not None:
            # The person broke off at the IdP: the same return as "Abbrechen".
            log.info("delegation grant broken off at the IdP: %s", error)
            return self._back(lang, pending.return_to, None)
        assert code is not None  # noqa: S101 - checked above
        with platform_audit.request(
            correlation_id=platform_audit.correlation_of(request.headers), azp=self.client_id
        ):
            try:
                signed_in = await self.idp.redeem_code(
                    code, verifier=pending.verifier, redirect_uri=self.redirect_uri,
                    nonce=pending.nonce,
                )  # fmt: skip
                granted = await self.delegations.grant(
                    signed_in.subject, signed_in.refresh_token, auth_time=signed_in.auth_time
                )
            except DelegationError as exc:
                log.info("delegation grant refused: %s", exc.reason)
                return self._failed(lang, pending, exc.reason)
        return self._back(lang, pending.return_to, granted, pk_idem=pending.pk_idem)

    def _back(
        self,
        lang: str,
        return_to: str,
        granted: Delegation | None,
        *,
        pk_idem: str = "",
    ) -> Response:
        """``303`` to the origin, or the page of Flow when there is none."""
        url = self._return_url(return_to)
        if url is None:
            if granted is None:
                return self._message(lang, 200, "cancelled")
            return self._receipt(lang, granted)
        if granted is not None:
            params = {
                "delegation": "granted",
                "delegation_until": _until(granted, self.zone).isoformat(),
            }
            if pk_idem:
                params["pk_idem"] = pk_idem
            url += "?" + urllib.parse.urlencode(params)
        return _hardened(RedirectResponse(url, status_code=303))

    # -- pages ------------------------------------------------------------------------------

    def _card(self, lang: str, return_to: str, pk_idem: str, note: str = "") -> HTMLResponse:
        texts = TEXTS[lang]
        now = dt.datetime.fromtimestamp(self.clock(), dt.UTC)
        hidden = "".join(
            f'<input type="hidden" name="{name}" value="{html.escape(value)}">'
            for name, value in (("return_to", return_to), ("pk_idem", pk_idem))
            if value
        )
        body = (
            (f'<p role="alert">{html.escape(note)}</p>' if note else "")
            + f"<p>{html.escape(card_text(self.delegations.limits, now, self.zone, lang))}</p>"
            + f'<form method="post" action="{PATH}">{hidden}'
            + f'<button type="submit" name="action" value="grant">{html.escape(texts["grant"])}'
            + "</button> "
            + '<button type="submit" name="action" value="cancel">'
            + f"{html.escape(texts['cancel'])}</button></form>"
        )
        return _html(lang, 400 if note else 200, texts["title"], body)

    def _receipt(self, lang: str, granted: Delegation) -> HTMLResponse:
        text = receipt_text(granted, self.zone, lang)
        return _html(lang, 200, TEXTS[lang]["title"], f'<p role="status">{html.escape(text)}</p>')

    def _failed(self, lang: str, pending: Pending, reason: str) -> Response:
        if reason == "unavailable":
            return self._message(lang, 503, "unavailable")
        if reason == "fresh_login":
            return self._card(
                lang, self._kept(pending.return_to), pending.pk_idem, TEXTS[lang]["fresh_login"]
            )
        return self._message(lang, 400, "refused")

    def _message(self, lang: str, status: int, key: str) -> HTMLResponse:
        text = TEXTS[lang].get(key, TEXTS[lang]["invalid"])
        return _html(lang, status, TEXTS[lang]["title"], f"<p>{html.escape(text)}</p>")


_HEADERS: Mapping[str, str] = {
    "Cache-Control": "no-store",
    # No form-action: browsers apply it to the redirect after the form too,
    # and the grant goes on to the IdP and the cancel back to the origin.
    "Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'",
    # same-origin, never no-referrer: the form POST carries the real origin.
    "Referrer-Policy": REFERRER_POLICY,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
}


def _hardened(answer: Response) -> Response:
    for name, value in _HEADERS.items():
        answer.headers[name] = value
    return answer


def _html(lang: str, status: int, title: str, body: str) -> HTMLResponse:
    page = (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title></head>"
        f"<body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>"
    )
    answer = HTMLResponse(page, status_code=status)
    _hardened(answer)
    return answer
