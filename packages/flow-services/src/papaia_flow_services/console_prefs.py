"""Language and appearance of the console from the core service ``prefs`` (PLT-28, FLO-02;
ADR 0178).

In the stack (``FLOW_PREFS_URL`` set) ``prefs`` is the one source of the
language and the appearance of every module (interface spec 3.3, architecture
D-02). The console

* reads the values at sign-in (``GET /api/v1/preferences/me``) and keeps them
  in the session;
* compares, before every page, the etag of the shared cookie ``pk_ui`` with
  the session and reads ``prefs`` again when another module changed a value,
  so a change in Mein Bereich or Studio shows on the next page of Flow without
  a new sign-in (PLT-28-A2, Ä-34);
* writes the choices of the frame's footer and account menu with
  ``PUT /api/v1/preferences/me`` (``If-Match``), sets ``pk_ui`` and hands one
  ``papaia.audit/1`` row per attempt, with the field names and never a value,
  to the platform audit (W-17).

Every call carries the person's own token, exchanged by ``flow-console`` for
exactly the audience ``papaia-prefs`` (:class:`PrefsAudience`); ``prefs``
decides on it, Flow holds no right of its own there. The claims ``locale`` and
``zoneinfo`` are not read.

A ``prefs`` that cannot be reached never stops a page: it renders with the
values the session last held, else with the defaults (language of the browser,
appearance of the system), and ``prefs`` is not asked again for
:data:`RETRY_AFTER_S` seconds for that session. A refused person token
(``unauthenticated``) is no outage and sets no such pause; the console renews
the session before a page anyway.

Without an audit sink (no database or not in the stack) no write is made:
every write needs its audit row.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from typing import Any, Final

from papaia_kit.errors import ErrorClass
from papaia_kit.exchange import ExchangedToken, ExchangeError
from papaia_kit.tasks import Exchanger
from papaia_kit.ui.prefs import (
    AUDIENCE,
    JsonTransport,
    Preferences,
    PreferencesClient,
    PreferencesError,
    current_preferences,
    load_on_login,
    write_preferences,
)

__all__ = [
    "AUDIENCE",
    "RETRY_AFTER_S",
    "AuditSink",
    "ConsolePrefs",
    "PreferencesError",
    "PrefsAudience",
]

log = logging.getLogger("papaia.flow.console.prefs")

RETRY_AFTER_S: Final = 30.0
DEFAULT_SETTING: Final = "browser"
DEFAULT_APPEARANCE: Final = "system"
AuditSink = Callable[[Mapping[str, object]], Awaitable[None]]


class PrefsAudience:
    """An exchanger that asks the issuer only for ``papaia-prefs``."""

    def __init__(self, inner: Exchanger) -> None:
        self._inner = inner

    def exchange(
        self, subject_token: str, audience: str, *, correlation_id: str | None = None
    ) -> ExchangedToken:
        if audience != AUDIENCE:
            raise ExchangeError(
                ErrorClass.FORBIDDEN_OR_NOT_FOUND,
                "audience_not_prefs",
                audience=None,
                correlation_id=correlation_id or "",
            )
        return self._inner.exchange(subject_token, audience, correlation_id=correlation_id)


class ConsolePrefs:
    """``prefs`` for the sessions of the console; see the module text.

    ``values`` is the mutable mapping a session keeps the kit's entry in;
    ``retry`` the time before which ``prefs`` is not asked again for it.
    """

    def __init__(  # noqa: PLR0913 - the facts of one wiring
        self,
        url: str,
        exchange: Exchanger,
        *,
        audit: AuditSink | None,
        writer: str,
        client_id: str,
        domain: str | None = None,
        transport: JsonTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.client = PreferencesClient(url, transport=transport)
        self._exchange = PrefsAudience(exchange)
        self._audit = audit
        self.writer = writer
        self.client_id = client_id
        self.domain = domain
        self.clock = clock

    @property
    def audited(self) -> bool:
        """True when every write hands its audit row to the platform."""
        return self._audit is not None

    def _token(self, access_token: str, cid: str) -> Callable[[], str]:
        def token() -> str:
            try:
                return self._exchange.exchange(
                    access_token, AUDIENCE, correlation_id=cid
                ).access_token
            except ExchangeError as exc:
                raise PreferencesError(exc.error_class, "exchange", correlation_id=cid) from None

        return token

    async def load(
        self, values: MutableMapping[str, Any], access_token: str, *, cid: str
    ) -> Preferences | None:
        """Read the person's values at sign-in; None when ``prefs`` did not answer."""
        try:
            return await asyncio.to_thread(
                load_on_login,
                values,
                self.client,
                self._token(access_token, cid),
                correlation_id=cid,
            )
        except PreferencesError as exc:
            log.info("prefs not read at sign-in: %s", exc.reason)
            return None

    async def current(
        self,
        values: MutableMapping[str, Any],
        retry: float,
        access_token: str,
        cookie_header: str | None,
        *,
        cid: str,
    ) -> tuple[str, str, float]:
        """Language setting, appearance and the next retry time for one page."""
        stored = values.get("pk_prefs")
        if retry > self.clock():
            return (*_shown(stored), retry)
        try:
            prefs = await asyncio.to_thread(
                current_preferences,
                values,
                cookie_header,
                client=self.client,
                token=self._token(access_token, cid),
                correlation_id=cid,
            )
        except PreferencesError as exc:
            log.info("prefs not read for a page: %s", exc.reason)
            if exc.error_class is ErrorClass.UNAUTHENTICATED:
                return (*_shown(stored), 0.0)
            return (*_shown(stored), self.clock() + RETRY_AFTER_S)
        return prefs.locale, prefs.appearance, 0.0

    async def write(  # noqa: PLR0913 - the facts of one change
        self,
        values: MutableMapping[str, Any],
        access_token: str,
        change: Mapping[str, str],
        *,
        subject: str,
        cid: str,
    ) -> tuple[Preferences, str]:
        """Store ``change`` in ``prefs``; the new values and the ``Set-Cookie`` of ``pk_ui``.

        Exactly one audit row per call, also for a refusal, which is raised
        as :class:`PreferencesError` after its row. Without an audit sink
        nothing is written and ``prefs`` is not asked.
        """
        if self._audit is None:
            raise PreferencesError(
                ErrorClass.UPSTREAM_UNAVAILABLE, "not_audited", correlation_id=cid
            )
        rows: list[Mapping[str, object]] = []
        try:
            result = await asyncio.to_thread(
                write_preferences,
                values,
                self.client,
                self._token(access_token, cid),
                change,
                sub=subject,
                azp=self.client_id,
                writer=self.writer,
                audit=rows.append,
                correlation_id=cid,
                domain=self.domain,
            )
        finally:
            for row in rows:
                await self._audit(row)
        return result.preferences, result.set_cookie


def _shown(stored: object) -> tuple[str, str]:
    """The values the session last held, else the defaults."""
    if isinstance(stored, Mapping):
        setting, appearance = stored.get("locale"), stored.get("appearance")
        if isinstance(setting, str) and isinstance(appearance, str):
            return setting, appearance
    return DEFAULT_SETTING, DEFAULT_APPEARANCE
