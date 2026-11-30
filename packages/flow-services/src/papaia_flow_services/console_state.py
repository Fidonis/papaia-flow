"""State of the console that every replica of flow-api shares (FLO-01, ADR 0178).

The console keeps five kinds of short-lived state: the session of a signed-in
person, a sign-in waiting for its callback, a decision waiting for the token
with the decision scope, the answer to a decision until the page reads it, and
the ``jti`` of a back-channel logout token already used. With more than one
replica of flow-api the callback, the next page or the logout may reach
another replica than the request before; so the state lives in the database
(``flow_api.console_state``), not in the memory of one process. A process
without a database keeps the same rows in memory (:class:`MemoryRows`).

No row holds a token, a code verifier or a cookie in clear:

* a row is found by the SHA-256 of its handle (the session cookie, the
  ``state`` of a sign-in or decision, the id of a result), never the handle;
* its content is sealed with AES-256-GCM under a key derived (HKDF-SHA-256)
  from a value only the browser holds: the session cookie, or the binding
  cookie of a sign-in. The database alone opens nothing; a wrong cookie opens
  nothing either, and the row counts as absent;
* the session of an identity-provider session is found for a back-channel
  logout by the SHA-256 of ``sid`` and of ``sub`` only.

Every row has an end; a row past its end counts as absent and is removed by
the next write of its kind. Each kind is bounded: the oldest row gives way.

Two replicas may hold the same row at once. A save names the version it read
and is refused when another save came first (compare-and-swap), so a stale
copy never takes back what a newer save stored, such as a rotated refresh
token. A row that waits for one answer (a sign-in, a decision, a result) is
taken by one request only: the claim deletes it only while it is unchanged.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import asyncpg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

__all__ = ["KINDS", "ConsoleState", "MemoryRows", "PgRows", "Rows", "digest", "state_grants"]

KINDS = frozenset({"session", "login", "decision", "result", "logout"})
SEALED_MAX = 64 * 1024
_NONCE = 12
_INFO = b"papaia-flow-console-state/1 "


def digest(value: str) -> str:
    """The SHA-256 of a handle, as a row is found by it."""
    return hashlib.sha256(value.encode()).hexdigest()


def _key(secret: str, kind: str) -> AESGCM:
    derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_INFO + kind.encode())
    return AESGCM(derived.derive(secret.encode()))


def _aad(kind: str, key: str) -> bytes:
    return f"{kind}:{key}".encode()


@dataclass(frozen=True)
class Row:
    sealed: bytes
    ends: float
    sid: str | None = None
    subject: str | None = None
    version: int = 0


class Rows(Protocol):
    """Where the rows live: the database (:class:`PgRows`) or memory."""

    async def put(self, kind: str, key: str, row: Row, *, now: float, limit: int) -> None: ...

    async def get(self, kind: str, key: str, *, now: float) -> Row | None: ...

    async def replace(
        self, kind: str, key: str, row: Row, *, now: float, expect: int | None = None
    ) -> bool: ...

    async def claim(self, kind: str, key: str, sealed: bytes, *, now: float) -> bool: ...

    async def drop(self, kind: str, key: str) -> None: ...

    async def end(self, *, sid: str | None, subject: str | None) -> int: ...

    async def count(self, kind: str, *, now: float) -> int: ...

    async def first(self, kind: str, key: str, ends: float, *, now: float, limit: int) -> bool: ...


class MemoryRows:
    """The rows of a process without a database (one replica only)."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], Row] = {}

    def _purge(self, kind: str, now: float, limit: int) -> None:
        for name in [n for n, r in self._rows.items() if n[0] == kind and r.ends <= now]:
            del self._rows[name]
        mine = [n for n in self._rows if n[0] == kind]
        for name in mine[: max(0, len(mine) - limit + 1)]:
            del self._rows[name]

    async def put(self, kind: str, key: str, row: Row, *, now: float, limit: int) -> None:
        before = self._rows.get((kind, key))
        self._purge(kind, now, limit)
        version = before.version + 1 if before is not None else 0
        self._rows[(kind, key)] = dataclasses.replace(row, version=version)

    async def get(self, kind: str, key: str, *, now: float) -> Row | None:
        row = self._rows.get((kind, key))
        return row if row is not None and row.ends > now else None

    async def replace(
        self, kind: str, key: str, row: Row, *, now: float, expect: int | None = None
    ) -> bool:
        found = await self.get(kind, key, now=now)
        if found is None or (expect is not None and found.version != expect):
            return False
        self._rows[(kind, key)] = dataclasses.replace(
            found, sealed=row.sealed, ends=row.ends, version=found.version + 1
        )
        return True

    async def claim(self, kind: str, key: str, sealed: bytes, *, now: float) -> bool:
        found = await self.get(kind, key, now=now)
        if found is None or found.sealed != sealed:
            return False
        del self._rows[(kind, key)]
        return True

    async def drop(self, kind: str, key: str) -> None:
        self._rows.pop((kind, key), None)

    async def end(self, *, sid: str | None, subject: str | None) -> int:
        gone = [
            n
            for n, r in self._rows.items()
            if n[0] == "session" and (r.sid == sid if sid else r.subject == subject)
        ]
        for name in gone:
            del self._rows[name]
        return len(gone)

    async def count(self, kind: str, *, now: float) -> int:
        return sum(1 for n, r in self._rows.items() if n[0] == kind and r.ends > now)

    async def first(self, kind: str, key: str, ends: float, *, now: float, limit: int) -> bool:
        if await self.get(kind, key, now=now) is not None:
            return False
        await self.put(kind, key, Row(b"", ends), now=now, limit=limit)
        return True


def _at(value: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(value, dt.UTC)


class PgRows:
    """The rows in ``flow_api.console_state`` (migration 0045), shared by every replica."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    async def put(self, kind: str, key: str, row: Row, *, now: float, limit: int) -> None:
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "DELETE FROM flow_api.console_state WHERE kind = $1 AND ends_at <= $2",
                kind,
                _at(now),
            )
            # The oldest rows of the kind give way to the new one.
            await con.execute(
                "DELETE FROM flow_api.console_state WHERE kind = $1 AND key IN ("
                " SELECT key FROM flow_api.console_state WHERE kind = $1"
                " ORDER BY created_at, key"
                " LIMIT greatest(0, (SELECT count(*) FROM flow_api.console_state"
                " WHERE kind = $1) - $2 + 1))",
                kind,
                limit,
            )
            await con.execute(
                "INSERT INTO flow_api.console_state AS s (kind, key, sealed, ends_at, sid, subject)"
                " VALUES ($1, $2, $3, $4, $5, $6) ON CONFLICT (kind, key) DO UPDATE SET"
                " sealed = excluded.sealed, ends_at = excluded.ends_at, sid = excluded.sid,"
                " subject = excluded.subject, created_at = clock_timestamp(),"
                " version = s.version + 1",
                kind,
                key,
                row.sealed,
                _at(row.ends),
                row.sid,
                row.subject,
            )

    async def get(self, kind: str, key: str, *, now: float) -> Row | None:
        found = await self.pool.fetchrow(
            "SELECT sealed, extract(epoch FROM ends_at) AS ends, sid, subject, version"
            " FROM flow_api.console_state WHERE kind = $1 AND key = $2 AND ends_at > $3",
            kind,
            key,
            _at(now),
        )
        if found is None:
            return None
        return Row(
            bytes(found["sealed"]),
            float(found["ends"]),
            found["sid"],
            found["subject"],
            int(found["version"]),
        )

    async def replace(
        self, kind: str, key: str, row: Row, *, now: float, expect: int | None = None
    ) -> bool:
        done: str = await self.pool.execute(
            "UPDATE flow_api.console_state SET sealed = $3, ends_at = $4, version = version + 1"
            " WHERE kind = $1 AND key = $2 AND ends_at > $5"
            " AND ($6::bigint IS NULL OR version = $6::bigint)",
            kind,
            key,
            row.sealed,
            _at(row.ends),
            _at(now),
            expect,
        )
        return done != "UPDATE 0"

    async def claim(self, kind: str, key: str, sealed: bytes, *, now: float) -> bool:
        done: str = await self.pool.execute(
            "DELETE FROM flow_api.console_state"
            " WHERE kind = $1 AND key = $2 AND sealed = $3 AND ends_at > $4",
            kind,
            key,
            sealed,
            _at(now),
        )
        return done == "DELETE 1"

    async def drop(self, kind: str, key: str) -> None:
        await self.pool.execute(
            "DELETE FROM flow_api.console_state WHERE kind = $1 AND key = $2", kind, key
        )

    async def end(self, *, sid: str | None, subject: str | None) -> int:
        if sid:
            done: str = await self.pool.execute(
                "DELETE FROM flow_api.console_state WHERE kind = 'session' AND sid = $1", sid
            )
        else:
            done = await self.pool.execute(
                "DELETE FROM flow_api.console_state WHERE kind = 'session' AND subject = $1",
                subject,
            )
        return int(done.split()[-1])

    async def count(self, kind: str, *, now: float) -> int:
        n: int = await self.pool.fetchval(
            "SELECT count(*) FROM flow_api.console_state WHERE kind = $1 AND ends_at > $2",
            kind,
            _at(now),
        )
        return n

    async def first(self, kind: str, key: str, ends: float, *, now: float, limit: int) -> bool:
        if await self.get(kind, key, now=now) is not None:
            return False
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "DELETE FROM flow_api.console_state WHERE kind = $1 AND ends_at <= $2",
                kind,
                _at(now),
            )
            done: str = await con.execute(
                "INSERT INTO flow_api.console_state (kind, key, sealed, ends_at)"
                " VALUES ($1, $2, '', $3) ON CONFLICT (kind, key) DO NOTHING",
                kind,
                key,
                _at(ends),
            )
        return done == "INSERT 0 1"


def state_grants(role: str) -> list[str]:
    """flow-api reads and writes the console's state; nothing else does."""
    return [f"GRANT SELECT, INSERT, UPDATE, DELETE ON flow_api.console_state TO {role}"]


class ConsoleState:
    """Sealed rows by kind and handle; see the module text."""

    def __init__(self, rows: Rows | None = None, clock: Callable[[], float] = time.time) -> None:
        self.rows: Rows = rows if rows is not None else MemoryRows()
        self.clock = clock

    @staticmethod
    def _check(kind: str) -> None:
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {sorted(KINDS)}")

    def _seal(self, kind: str, key: str, secret: str, payload: dict[str, Any]) -> bytes:
        nonce = os.urandom(_NONCE)
        plain = json.dumps(payload, separators=(",", ":")).encode()
        sealed = nonce + _key(secret, kind).encrypt(nonce, plain, _aad(kind, key))
        if len(sealed) > SEALED_MAX:
            raise ValueError("console state too large")
        return sealed

    @staticmethod
    def _open(kind: str, key: str, secret: str, sealed: bytes) -> dict[str, Any] | None:
        if len(sealed) <= _NONCE:
            return None
        try:
            plain = _key(secret, kind).decrypt(sealed[:_NONCE], sealed[_NONCE:], _aad(kind, key))
        except InvalidTag:
            return None
        payload = json.loads(plain)
        return payload if isinstance(payload, dict) else None

    async def put(  # noqa: PLR0913 - the facts of one row
        self,
        kind: str,
        handle: str,
        secret: str,
        payload: dict[str, Any],
        *,
        ends: float,
        limit: int,
        sid: str = "",
        subject: str = "",
    ) -> None:
        """Keep ``payload`` under ``handle`` until ``ends``, sealed with ``secret``."""
        self._check(kind)
        key = digest(handle)
        row = Row(
            self._seal(kind, key, secret, payload),
            ends,
            digest(sid) if sid else None,
            digest(subject) if subject else None,
        )
        await self.rows.put(kind, key, row, now=self.clock(), limit=limit)

    async def get(self, kind: str, handle: str, secret: str) -> dict[str, Any] | None:
        """The payload under ``handle``; None when absent, ended or not opened by ``secret``."""
        found = await self.fetch(kind, handle, secret)
        return None if found is None else found[0]

    async def fetch(self, kind: str, handle: str, secret: str) -> tuple[dict[str, Any], int] | None:
        """The payload under ``handle`` and the version of its row (see :meth:`save`)."""
        self._check(kind)
        key = digest(handle)
        row = await self.rows.get(kind, key, now=self.clock())
        if row is None:
            return None
        payload = self._open(kind, key, secret, row.sealed)
        return None if payload is None else (payload, row.version)

    async def save(  # noqa: PLR0913 - the facts of one save
        self,
        kind: str,
        handle: str,
        secret: str,
        payload: dict[str, Any],
        *,
        ends: float,
        expect: int | None = None,
    ) -> bool:
        """Replace the payload of a row that is still there; False when it is
        gone or, with ``expect``, when its version is no longer ``expect``."""
        self._check(kind)
        key = digest(handle)
        row = Row(self._seal(kind, key, secret, payload), ends)
        return await self.rows.replace(kind, key, row, now=self.clock(), expect=expect)

    async def take(self, kind: str, handle: str, secret: str) -> dict[str, Any] | None:
        """The payload under ``handle``, removed at once; None when absent, not
        opened by ``secret`` (the row stays) or taken by another request first."""
        self._check(kind)
        key = digest(handle)
        now = self.clock()
        row = await self.rows.get(kind, key, now=now)
        if row is None:
            return None
        payload = self._open(kind, key, secret, row.sealed)
        if payload is None or not await self.rows.claim(kind, key, row.sealed, now=now):
            return None
        return payload

    async def drop(self, kind: str, handle: str) -> None:
        self._check(kind)
        await self.rows.drop(kind, digest(handle))

    async def end_sessions(self, *, sid: str | None, subject: str | None) -> int:
        """End the sessions of an identity-provider session (or of a person)."""
        return await self.rows.end(
            sid=digest(sid) if sid else None, subject=digest(subject) if subject else None
        )

    async def count(self, kind: str) -> int:
        self._check(kind)
        return await self.rows.count(kind, now=self.clock())

    async def first(self, kind: str, handle: str, *, ends: float, limit: int) -> bool:
        """True the first time ``handle`` is named before ``ends`` (replay guard)."""
        self._check(kind)
        return await self.rows.first(kind, digest(handle), ends, now=self.clock(), limit=limit)
