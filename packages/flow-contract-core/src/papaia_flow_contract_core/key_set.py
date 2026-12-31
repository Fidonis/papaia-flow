"""The public keys of one issuer, read from an address that names them (JWKS).

flow-api reads those of the platform's issuer this way, the webhook receiver
those of each sender (ADR 0090). Which keys count is the caller's; this module
fetches, and decides when to, who waits and how long the keys hold.

It lies in this package because both sides of Flow use it. It is not part of
the contract for makers of other providers and may change without notice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger(__name__)

JWKS_MAX_BYTES = 64 * 1024
_OK = 200


class NoKeySetError(ValueError):
    """The answer is no key set Flow takes. The text is Flow's own and holds
    nothing the other side sent, so it may stand in the log."""


async def fetch_jwks(http: httpx.AsyncClient, url: str) -> dict[str, Any]:
    """The JWKS at ``url``: without redirects and at most
    :data:`JWKS_MAX_BYTES`. ``ValueError`` or an ``httpx`` error for anything
    that is no JSON object."""
    # A packed answer could grow far beyond the bound while it is unpacked.
    headers = {"accept": "application/json", "accept-encoding": "identity"}
    async with http.stream("GET", url, follow_redirects=False, headers=headers) as answer:
        if answer.status_code != _OK:
            raise NoKeySetError(f"answered {answer.status_code}")
        if answer.headers.get("content-encoding", "identity") != "identity":
            raise NoKeySetError("packed")
        body = b""
        async for chunk in answer.aiter_bytes():
            body += chunk
            if len(body) > JWKS_MAX_BYTES:
                raise NoKeySetError("too large")
    try:
        value = json.loads(body)
    except RecursionError as exc:
        raise NoKeySetError("nested too deep") from exc
    if not isinstance(value, dict):
        raise NoKeySetError("no object")
    return value


def listed_keys(jwks: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The entries of a JWKS that are objects. ``ValueError`` without a list:
    that is no JWKS. An empty list is one, of an issuer that names no key."""
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        raise NoKeySetError("no list 'keys'")
    return [k for k in keys if isinstance(k, dict)]


class KeysUnavailableError(httpx.TransportError):
    """There are no keys to judge a token by; it may be valid."""


@dataclass(frozen=True)
class Pace:
    """When a :class:`KeySet` fetches, in seconds."""

    # Between two fetches. An unknown ``kid`` can be made up by anybody, so it
    # bounds the fetches such tokens cause; it is also how long they can hide
    # a key the issuer published right after the last fetch.
    pause: float
    # The same after a failed fetch while there is no key to go on with.
    retry: float
    # How long one fetch may take, and so how long a request waits for it.
    timeout: float
    # The keys are read again before they are this old, so a key the issuer no
    # longer names is dropped by then. The fetch starts ``early`` before,
    # while requests still go on with the keys at hand.
    max_age: float
    early: float
    # How old the keys may get while the issuer does not answer.
    limit: float
    # How many requests wait at most; above it a request is told at once that
    # there are no keys. None: no bound.
    waiting: int | None = None
    # What an unknown ``kid`` means while no fetch succeeded for the request,
    # because the pause still runs or the fetch failed. False: no such key.
    # True: nobody can tell, the key may be new.
    unsure: bool = False


@dataclass
class KeySet[Key]:
    """Keys by ``kid``, as ``fetch`` returns them.

    A known ``kid`` is answered at once. For an unknown one there is one fetch
    at a time: a request that arrives meanwhile waits for it instead of taking
    a new key for no key. Between two fetches lies a pause, so made-up ``kid``
    values cause no storm.

    A fetch replaces all keys, also by none. It is repeated before they are
    ``max_age`` old, beside the requests; after a time without any request the
    first one waits for it. A fetch that fails keeps the keys up to
    ``limit``. Without keys of that age nobody can judge a token, and the
    caller gets :class:`KeysUnavailableError`, not the answer that the token
    is wrong."""

    fetch: Callable[[], Awaitable[Mapping[str, Key]]]
    pace: Pace
    # Of whom, for the log.
    name: str
    clock: Callable[[], float] = time.monotonic
    _keys: Mapping[str, Key] = field(default_factory=dict)
    _read: float = float("-inf")
    _next: float = float("-inf")
    _failed: float = float("-inf")
    _running: asyncio.Task[None] | None = None
    _waiting: int = 0

    async def get(self, kid: str) -> Key | None:
        pace, now, known = self.pace, self.clock(), kid in self._keys
        read_before = self._read
        age = now - self._read
        if (
            (not known or age >= pace.max_age - pace.early)
            and self._running is None
            and now >= self._next
        ):
            self._running = asyncio.create_task(self._refresh())
        # While the issuer does not answer, requests with a known key go on
        # with it and do not wait for every new try. A failure of long ago
        # says nothing about now.
        away = now - self._failed < pace.early
        waits = not known or age >= (pace.limit if away else pace.max_age)
        if waits and self._running is not None:
            await self._wait(self._running)
        if self.clock() - self._read >= pace.limit:
            raise KeysUnavailableError(f"the signing keys of {self.name} are not available")
        key = self._keys.get(kid)
        if key is None and pace.unsure and self._read == read_before:
            raise KeysUnavailableError(f"no fresh keys of {self.name} for an unknown key")
        return key

    async def _wait(self, running: asyncio.Task[None]) -> None:
        if self.pace.waiting is not None and self._waiting >= self.pace.waiting:
            raise KeysUnavailableError(f"too many requests wait for the keys of {self.name}")
        self._waiting += 1
        try:
            # A task of its own: a request that is given up ends it for nobody.
            await asyncio.shield(running)
        finally:
            self._waiting -= 1

    async def _refresh(self) -> None:
        pause = self.pace.pause
        try:
            async with asyncio.timeout(self.pace.timeout):
                self._keys = await self.fetch()
            self._read, self._failed = self.clock(), float("-inf")
        except Exception as exc:  # noqa: BLE001 - whatever the other side made of it
            why = str(exc) if isinstance(exc, NoKeySetError) else type(exc).__name__
            log.warning("signing keys of %s not fetched: %s", self.name, why)
            self._failed = self.clock()
            if self._failed - self._read >= self.pace.limit:
                pause = self.pace.retry
        finally:
            self._next = self.clock() + pause
            self._running = None
