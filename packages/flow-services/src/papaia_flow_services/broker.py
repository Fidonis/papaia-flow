"""Token broker of ``flow-control``: custody of person subject tokens and the
section rule of ``caller`` (SE-02, SE-08, SE-39 b, AR-43, P-05; ADR 0011,
0012, 0055).

A run of identity ``caller`` is one synchronous section (fallback SE-39 d of
ADR 0011). ``flow-api`` passes the person's session token with the start
command over mTLS and keeps nothing; ``flow-control`` verifies it again
(issuer, signature, audience, the person of the run) and seals it in
``flow_broker.subject_tokens``:

* AES-256-GCM with a key derived per run (HKDF-SHA256) from the active master
  key of the keyring, associated data the run id; the master key lives
  outside the database;
* the section ends at ``min(exp, hand-over + 600 s) - 5 s`` (P-05); a step of
  the run is handed to a worker only if its deadline lies within the
  section, else the run goes to ``needs_reauth`` (SE-08). There is no switch
  to ``service`` and no renewal of the subject token;
* the row is deleted when the section ends, when the run leaves the active
  states, or when the person hands over a fresh token (re-authentication).

The token never leaves ``flow-control``; workers get per-step tokens only.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

import asyncpg
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from papaia_flow_contract_core.key_set import KeysUnavailableError
from papaia_flow_engine.interface import RunNotFoundError
from papaia_flow_engine.migrate import migrate
from papaia_flow_services.oidc import (
    Principal,
    TokenError,
    keys_unavailable,
)
from papaia_flow_services.secret_store import Keyring

PACKAGE = "papaia_flow_services.broker_migrations"
TABLE = "flow_broker_migrations"
SECTION_MAX_S = 600  # P-05: at most 10 min
MARGIN_S = 5  # the section ends this much before the subject token
NONCE_BYTES = 12
TOKEN_MAX_BYTES = 16 * 1024
ACTIVE_STATES = ("queued", "running", "needs_reauth", "paused")


async def migrate_broker(con: asyncpg.Connection) -> list[int]:
    return await migrate(con, package=PACKAGE, table=TABLE)


def section_until(expires: float, handed_over: float) -> float:
    """End of a ``caller`` section (P-05): remaining lifetime, at most 10 min."""
    return min(expires, handed_over + SECTION_MAX_S) - MARGIN_S


class SubjectRefusedError(Exception):
    """A subject token that may not open a section; ``reason`` is the code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Verifier(Protocol):
    async def verify(self, token: str) -> Principal: ...


def _aad(run_id: int) -> bytes:
    return f"flow-subject\x00{run_id}".encode()


def _ts(seconds: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(seconds, dt.UTC)


@dataclass
class SubjectVault:
    """Sealed subject tokens of ``caller`` sections, owner role only."""

    pool: asyncpg.Pool
    keyring: Keyring
    verifier: Verifier
    clock: Callable[[], float] = time.time
    # Start and deposit of a caller run happen under this lock, and so does
    # the admission of its steps: no step is handed out between the two.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def __repr__(self) -> str:
        return f"SubjectVault(keyring={self.keyring!r})"

    def _key(self, kid: str, run_id: int) -> AESGCM:
        derived = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"flow-subject-key\x00" + str(run_id).encode(),
        ).derive(self.keyring.key(kid))
        return AESGCM(derived)

    async def check(self, token: str, person_id: str) -> Principal:
        """The token of ``person_id``, valid long enough to open a section."""
        if not person_id:
            raise SubjectRefusedError("no_person")
        if len(token.encode()) > TOKEN_MAX_BYTES:
            raise SubjectRefusedError("invalid_token")
        try:
            principal = await self.verifier.verify(token)
        except TokenError as exc:
            raise SubjectRefusedError("invalid_token") from exc
        except KeysUnavailableError as exc:
            raise keys_unavailable() from exc
        if principal.service or principal.person_id != person_id:
            raise SubjectRefusedError("other_person")
        if section_until(principal.expires, self.clock()) <= self.clock():
            raise SubjectRefusedError("expiring")
        return principal

    async def deposit(self, run_id: int, token: str, person_id: str) -> dt.datetime:
        """Seal the token for the run's section; replaces an earlier one."""
        principal = await self.check(token, person_id)
        now = self.clock()
        until = section_until(principal.expires, now)
        kid = self.keyring.active
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._key(kid, run_id).encrypt(nonce, token.encode(), _aad(run_id))
        await self.pool.execute(
            "INSERT INTO flow_broker.subject_tokens (run_id, person_id, kid, nonce, sealed,"
            " expires_at, handed_over_at, section_until) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)"
            " ON CONFLICT (run_id) DO UPDATE SET person_id = EXCLUDED.person_id,"
            " kid = EXCLUDED.kid, nonce = EXCLUDED.nonce, sealed = EXCLUDED.sealed,"
            " expires_at = EXCLUDED.expires_at, handed_over_at = EXCLUDED.handed_over_at,"
            " section_until = EXCLUDED.section_until",
            run_id,
            person_id,
            kid,
            nonce,
            sealed,
            _ts(principal.expires),
            _ts(now),
            _ts(until),
        )
        return _ts(until)

    async def section(self, run_id: int) -> dt.datetime | None:
        value: dt.datetime | None = await self.pool.fetchval(
            "SELECT section_until FROM flow_broker.subject_tokens WHERE run_id = $1", run_id
        )
        return value

    async def admits(self, run_id: int, deadline: dt.datetime | None) -> bool:
        """May a step with this deadline run in the section (P-05)?"""
        until = await self.section(run_id)
        if until is None or until.timestamp() <= self.clock():
            return False
        return deadline is not None and deadline <= until

    async def subject(self, run_id: int) -> str | None:
        """The subject token, for the exchange inside ``flow-control`` only."""
        row = await self.pool.fetchrow(
            "SELECT kid, nonce, sealed, section_until FROM flow_broker.subject_tokens"
            " WHERE run_id = $1",
            run_id,
        )
        if row is None or row["section_until"].timestamp() <= self.clock():
            return None
        try:
            raw: bytes = self._key(row["kid"], run_id).decrypt(
                row["nonce"], row["sealed"], _aad(run_id)
            )
        except InvalidTag:
            return None
        return raw.decode()

    async def drop(self, run_id: int) -> None:
        await self.pool.execute("DELETE FROM flow_broker.subject_tokens WHERE run_id = $1", run_id)

    async def sweep(self, state_of: Callable[[int], Awaitable[str]]) -> int:
        """Delete tokens whose section ended or whose run is no longer active
        (``state_of`` is the run state from the execution layer)."""
        dropped = 0
        rows = await self.pool.fetch(
            "DELETE FROM flow_broker.subject_tokens WHERE section_until <= $1 RETURNING run_id",
            _ts(self.clock()),
        )
        dropped += len(rows)
        for row in await self.pool.fetch("SELECT run_id FROM flow_broker.subject_tokens"):
            try:
                state = await state_of(row["run_id"])
            except RunNotFoundError:
                state = "gone"
            if state not in ACTIVE_STATES:
                await self.drop(row["run_id"])
                dropped += 1
        return dropped


Starter = Callable[[], Awaitable[int]]


async def start_caller(vault: SubjectVault, token: str, person_id: str, start: Starter) -> int:
    """Start a ``caller`` run and seal its subject token before any step of
    it can be handed out. The token is checked before the run exists."""
    await vault.check(token, person_id)
    async with vault.lock:
        run_id = await start()
        # Expired in between: the run goes to needs_reauth at its first step.
        with contextlib.suppress(SubjectRefusedError):
            await vault.deposit(run_id, token, person_id)
        return run_id
