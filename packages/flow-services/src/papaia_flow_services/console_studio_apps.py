"""The apps the block 'Studio-App' may name (FL-24, FLO-37-A6).

The editor offers for an approval served by a Studio app only the apps the
person may use. Flow does not decide that: Studio does, with the person's
own rights.

* The client ``flow-console`` exchanges its token of the person for exactly
  the audience ``papaia-studio`` (:class:`StudioAudience` refuses any other
  before the issuer is asked) and reads Studio's catalog answer
  (``GET /api/v1/apps/catalog``) with it. Never a service account: Studio
  answers only with the apps this person may open.
* Without the platform (standalone) or without Studio in the platform
  catalog the block is locked with its reason (``FLOW-STUDIO-APP-LOCKED``).
* Studio stopped, unreachable or answering outside the contract: nothing is
  offered (``FLOW-STUDIO-APPS-UNAVAILABLE``); Flow keeps an app already
  chosen and checks nothing else about it (ADR 0162).

The browser receives id, name and description of each app; no token and
nothing else of Studio's answer. The list only helps to choose: the server
keeps ``app_ref`` as Studio returned it, and Studio checks the person's right
on the app again when the task opens.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any, Final
from urllib.parse import urlsplit

from papaia_kit import tasks as pk_tasks
from papaia_kit.catalog import Catalog, Entry, State
from papaia_kit.errors import ErrorClass
from papaia_kit.exchange import ExchangedToken, ExchangeError

from papaia_flow_services.problems import describe

log = logging.getLogger("papaia.flow.console.studio_apps")

AUDIENCE: Final = "papaia-studio"
# Studio's catalog of the apps the caller may open; 200 is its largest page.
CATALOG_PATH: Final = "/api/v1/apps/catalog?limit=200"
MAX_APPS: Final = 200
# Studio's own bounds (CatalogAppOut, AppCreate): a name of at most 120 and a
# description of at most 2000 characters; Flow accepts a little more of a name.
MAX_NAME: Final = 200
MAX_DESCRIPTION: Final = 2000
LOCKED_CODE: Final = "FLOW-STUDIO-APP-LOCKED"
UNAVAILABLE_CODE: Final = "FLOW-STUDIO-APPS-UNAVAILABLE"
_OK: Final = 200
# The id of an app as a task item names it (papaia.task-item/1 app_ref) and
# as the definition keeps it (APP_REF_PATTERN of the workflow schema).
_APP_REF: Final = re.compile(r"[A-Za-z0-9._:-]{1,128}")
# Studio keeps names and descriptions as free text: line breaks and tabs are
# part of its contract and become single spaces; any other control character
# is outside it.
_SPACE: Final = re.compile(r"[\t\n\r ]+")
_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Refusals that concern the person's sign-in: she has to sign in again.
_PERSON_ERRORS: Final = frozenset(
    {ErrorClass.UNAUTHENTICATED, ErrorClass.IDENTITY_REVOKED, ErrorClass.INVALID_INPUT}
)

__all__ = ["AUDIENCE", "LOCKED_CODE", "UNAVAILABLE_CODE", "StudioApps", "StudioAudience"]


class StudioAudience:
    """An exchanger that asks the issuer only for :data:`AUDIENCE`."""

    def __init__(self, inner: pk_tasks.Exchanger) -> None:
        self._inner = inner

    def exchange(
        self, subject_token: str, audience: str, *, correlation_id: str | None = None
    ) -> ExchangedToken:
        if audience != AUDIENCE:
            raise ExchangeError(
                ErrorClass.FORBIDDEN_OR_NOT_FOUND,
                "audience_not_studio",
                audience=None,
                correlation_id=correlation_id or "",
            )
        return self._inner.exchange(subject_token, audience, correlation_id=correlation_id)


class _Unavailable(Exception):  # noqa: N818 - internal signal, becomes the answer
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _studio(catalog: Catalog | None) -> Entry | None:
    """The catalog entry that serves Studio over HTTP, if the installation has one."""
    if catalog is None:
        return None
    for entry in catalog.entries.values():
        if entry.data.get("audience") == AUDIENCE and "address" in entry.data:
            return entry
    return None


OWN_ORIGINS_MAX = 50


def _origins(entry: Entry) -> list[str]:
    """The https origins of the ``ui[].public_url`` of one catalog entry,
    without credentials, in the order the entry names them."""
    out: list[str] = []
    uis = entry.data.get("ui")
    for ui in uis if isinstance(uis, list | tuple) else ():
        url = ui.get("public_url") if isinstance(ui, Mapping) else None
        if not isinstance(url, str):
            continue
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        if parts.scheme == "https" and parts.netloc and not parts.username and not parts.password:
            out.append(f"https://{parts.netloc}")
    return out


def _text(value: object, *, required: bool, limit: int) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or len(value) > limit or _CONTROL.search(value):
        raise _Unavailable("contract_mismatch")
    text = _SPACE.sub(" ", value).strip()
    if required and not text:
        raise _Unavailable("contract_mismatch")
    return text


def parse_apps(body: bytes) -> list[dict[str, str]]:
    """The apps of Studio's catalog answer: id, name and description of each.
    Raises ``_Unavailable`` for an answer outside the contract; one bad item
    makes the whole answer unusable, nothing is guessed."""
    try:
        data = json.loads(body)
    except (UnicodeDecodeError, ValueError):
        raise _Unavailable("contract_mismatch") from None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list) or len(items) > MAX_APPS:
        raise _Unavailable("contract_mismatch")
    apps: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            raise _Unavailable("contract_mismatch")
        ref = item.get("id")
        if not isinstance(ref, str) or not _APP_REF.fullmatch(ref) or ref in seen:
            raise _Unavailable("contract_mismatch")
        seen.add(ref)
        apps.append(
            {
                "app_ref": ref,
                "name": _text(item.get("name"), required=True, limit=MAX_NAME),
                "description": _text(
                    item.get("description"), required=False, limit=MAX_DESCRIPTION
                ),
            }
        )
    return apps


def _refusal(state: str, code: str, lang: str) -> dict[str, Any]:
    return {"state": state, "code": code, "reason": describe(code, lang)["title"], "apps": []}


class StudioApps:
    """The apps a person may use, read from Studio with her own token.

    ``catalog`` returns the platform catalog (None: Flow without the
    platform); ``exchange`` is the exchange of ``flow-console``; ``http`` the
    transport of the read (the kit's default when None).
    """

    def __init__(
        self,
        *,
        catalog: Callable[[], Catalog | None],
        exchange: pk_tasks.Exchanger,
        http: pk_tasks.GetTransport | None = None,
        timeout: float = 5.0,
    ) -> None:
        self._catalog = catalog
        self._exchange = StudioAudience(exchange)
        self._http = http if http is not None else pk_tasks.UrllibGetTransport()
        self._timeout = timeout

    def origin(self) -> str | None:
        """The public https origin of Studio's user interface in the catalog,
        else None. The approval page links an entry of Studio only under it
        (Studio ADR-0104 hands ``<origin>/a/<app>/<page>/<entry>`` over)."""
        entry = _studio(self._catalog())
        found = _origins(entry) if entry is not None else []
        return found[0] if found else None

    def own_origins(self) -> list[str]:
        """The public https origins of the user interfaces the catalog of the
        installation names, sorted and at most ``OWN_ORIGINS_MAX``. The
        approval page turns a value into a link only under one of them, so
        no address outside the installation becomes one (#167)."""
        catalog = self._catalog()
        if catalog is None:
            return []
        found = {origin for entry in catalog.entries.values() for origin in _origins(entry)}
        return sorted(found)[:OWN_ORIGINS_MAX]

    async def usable(self, token: str, *, lang: str, correlation_id: str) -> dict[str, Any]:
        """``{"state": "ready", "apps": [...]}``, else ``locked`` or
        ``unavailable`` with code and reason in ``lang``. Raises
        ``ExchangeError`` when the person's sign-in is no longer valid."""
        entry = _studio(self._catalog())
        if entry is None:
            return _refusal("locked", LOCKED_CODE, lang)
        if entry.state is State.STOPPED:
            log.info("studio apps unavailable: reason=stopped correlation_id=%s", correlation_id)
            return _refusal("unavailable", UNAVAILABLE_CODE, lang)
        address = str(entry.data["address"]).rstrip("/")
        try:
            apps = await asyncio.to_thread(self._read, token, address, correlation_id)
        except _Unavailable as missing:
            log.info(
                "studio apps unavailable: reason=%s correlation_id=%s",
                missing.reason,
                correlation_id,
            )
            return _refusal("unavailable", UNAVAILABLE_CODE, lang)
        return {"state": "ready", "apps": apps}

    def _read(self, token: str, address: str, cid: str) -> list[dict[str, str]]:
        try:
            exchanged = self._exchange.exchange(token, AUDIENCE, correlation_id=cid)
        except ExchangeError as error:
            if error.error_class in _PERSON_ERRORS:
                raise
            raise _Unavailable(f"exchange_{error.reason}") from None
        headers: Mapping[str, str] = exchanged.headers()
        try:
            status, body = self._http.get(address + CATALOG_PATH, headers, self._timeout)
        except (OSError, ValueError, http.client.HTTPException):
            raise _Unavailable("unreachable") from None
        if status != _OK:
            raise _Unavailable(f"status_{int(status)}")
        return parse_apps(body)
