"""'Meine Aufgaben' of the console: one list and one count (FL-23, PLT-81, RE-71).

Flow keeps only its own tasks. The console shows the same list as the start
page and Studio: the tasks of Flow, Data and Studio, merged by
``pk_tasks.collect()`` here in flow-api with the person's token of the
console session.

* Flow's own tasks are read in process (``LocalSource``): the bodies of
  ``GET /api/v1/me/tasks`` and ``/summary`` for the signed-in person.
* For Data and Studio the client ``flow-console`` exchanges its own token of
  the person for exactly one of the audiences ``papaia-data`` and
  ``papaia-studio`` (``private_key_jwt``, the assertion naming the issuer and
  posted to the internal token endpoint; :class:`TaskAudiences` refuses any
  other audience before the issuer is asked) and reads only their two task
  routes. The issuer and the sources check the rest.
* A source that is down or answers outside the contract is left out with a
  hint line; the count counts the sources that answered.

The browser receives the items in its language with the module named and a
link: Flow's own as a path of the console, the others into the user
interface of their module from the platform catalog. No token, no run data.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any, Final

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from papaia_kit import tasks as pk_tasks
from papaia_kit.catalog import Catalog, default_lifetime
from papaia_kit.errors import ErrorClass
from papaia_kit.exchange import (
    ExchangeClient,
    ExchangedToken,
    ExchangeError,
    PrivateKeyJwt,
    Transport,
    UrllibTransport,
)

log = logging.getLogger("papaia.flow.console.tasks")

# RE-71: the console exchanges only for the two other task sources.
TASK_AUDIENCES: Final = frozenset({"papaia-data", "papaia-studio"})
LABELS: Final = {s.name: s.label for s in pk_tasks.SOURCES}
OWN: Final = "flow"
_ES256_HALF = 32

__all__ = [
    "TASK_AUDIENCES",
    "ConsoleTasks",
    "ExchangeError",
    "TaskAudiences",
    "exchange_client",
    "raw_es256",
]


def raw_es256(der: bytes) -> bytes:
    """A DER ECDSA signature as the 64 bytes ``r || s`` of a JWS (RFC 7518 3.4)."""
    r, s = decode_dss_signature(der)
    return r.to_bytes(_ES256_HALF, "big") + s.to_bytes(_ES256_HALF, "big")


class _Signer:
    """Signs the client assertion of ``flow-console`` with its P-256 key."""

    alg = "ES256"

    def __init__(self, key: ec.EllipticCurvePrivateKey, kid: str) -> None:
        self._key = key
        self.kid = kid

    def sign(self, signing_input: bytes) -> bytes:
        return raw_es256(self._key.sign(signing_input, ec.ECDSA(hashes.SHA256())))


class _IssuerRoute:
    """The kit's transport with one route: the issuer to the token endpoint.

    The kit names the address it posts to as the audience of the client
    assertion. An issuer with a fixed public host name, such as Keycloak with
    ``KC_HOSTNAME``, accepts only its public addresses there, the issuer among
    them, while flow-api reaches the token endpoint at its internal address
    (``FLOW_IDP_TOKEN_URL``). The console names the issuer, as its sign-in
    does, and this transport carries the request to the token endpoint; any
    other address is refused.
    """

    def __init__(self, issuer: str, token_url: str, inner: Transport) -> None:
        self._routes = {issuer: token_url}
        self._inner = inner

    def post_form(
        self, url: str, form: Mapping[str, str], headers: Mapping[str, str], timeout: float
    ) -> tuple[int, bytes]:
        target = self._routes.get(url)
        if target is None:
            raise OSError("no route to the token endpoint for this address")
        return self._inner.post_form(target, form, headers, timeout)


def exchange_client(config: Any, transport: Transport | None = None) -> ExchangeClient:
    """The token exchange of ``flow-console`` (RE-71, RE-97): its own tokens
    only, no downstream, client authentication ``private_key_jwt``.

    The client assertion names the issuer (``config.issuer``) as its
    audience; the request goes to ``config.token_url``, sent by ``transport``
    (the kit's default when None)."""
    inner = transport if transport is not None else UrllibTransport()
    return ExchangeClient(
        token_endpoint=config.issuer,
        client_id=config.client_id,
        auth=PrivateKeyJwt(_Signer(config.key, config.kid)),
        transport=_IssuerRoute(config.issuer, config.token_url, inner),
    )


class TaskAudiences:
    """An exchanger that asks the issuer only for :data:`TASK_AUDIENCES`."""

    def __init__(self, inner: pk_tasks.Exchanger) -> None:
        self._inner = inner

    def exchange(
        self, subject_token: str, audience: str, *, correlation_id: str | None = None
    ) -> ExchangedToken:
        if audience not in TASK_AUDIENCES:
            raise ExchangeError(
                ErrorClass.FORBIDDEN_OR_NOT_FOUND,
                "audience_not_a_task_source",
                audience=None,
                correlation_id=correlation_id or "",
            )
        return self._inner.exchange(subject_token, audience, correlation_id=correlation_id)


def _ui_address(catalog: Catalog | None, source: str) -> str | None:
    """The public address of the user interface of a task source, if listed."""
    if catalog is None:
        return None
    audience = next((s.audience for s in pk_tasks.SOURCES if s.name == source), None)
    providers = {e.provider for e in catalog.entries.values() if e.data.get("audience") == audience}
    for entry in catalog.entries.values():
        if entry.provider not in providers:
            continue
        for ui in entry.data.get("ui") or ():
            if isinstance(ui, Mapping) and isinstance(ui.get("public_url"), str):
                return str(ui["public_url"]).rstrip("/")
    return None


def _shown(item: Mapping[str, Any], lang: str, catalog: Catalog | None) -> dict[str, Any]:
    source = str(item["source"])
    href = str(item["href"])
    if source == OWN:
        link: str | None = href
    else:
        base = _ui_address(catalog, source)
        link = base + href if base else None
    return {
        "id": item["id"],
        "source": source,
        "source_label": LABELS.get(source, source),
        "kind": item["kind"],
        "title": item["title"][lang],
        "subject": item.get("subject"),
        "due_at": item.get("due_at"),
        "created_at": item.get("created_at"),
        "link": link,
    }


class ConsoleTasks:
    """Collects 'Meine Aufgaben' for a session of the console.

    ``catalog`` returns the platform catalog (None: Flow without the
    platform, then the list is Flow's own); ``exchange`` is the exchange of
    ``flow-console``; ``http`` the transport of the task routes (the kit's
    default when None).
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
        self._exchange = TaskAudiences(exchange)
        self._http = http
        self._timeout = timeout

    async def collect(
        self,
        token: str,
        own: tuple[object, object] | None,
        *,
        lang: str,
        correlation_id: str,
    ) -> dict[str, Any]:
        """``own`` holds the bodies of Flow's two task routes for the person,
        None when they could not be read. Raises ``ExchangeError`` when the
        person's sign-in is no longer valid."""
        catalog = self._catalog()

        def read(index: int) -> object:
            if own is None:
                raise LookupError("own task routes unavailable")
            return own[index]

        local = pk_tasks.LocalSource(OWN, tasks=lambda: read(0), summary=lambda: read(1))
        if catalog is None:
            sources: tuple[pk_tasks.TaskSource, ...] = tuple(
                s for s in pk_tasks.SOURCES if s.name == OWN
            )
            catalog = Catalog("", "", {}, (), {}, default_lifetime(None))
        else:
            sources = pk_tasks.SOURCES
        result = await asyncio.to_thread(
            pk_tasks.collect,
            token,
            catalog=catalog,
            exchange=self._exchange,
            http=self._http,
            local=local,
            sources=sources,
            correlation_id=correlation_id,
            timeout=self._timeout,
        )
        shown_catalog = catalog if catalog.entries else None
        return {
            "tasks": [_shown(item, lang, shown_catalog) for item in result.tasks],
            "count": result.count,
            "overdue": result.overdue,
            "hints": list(result.hints(lang)),
        }
