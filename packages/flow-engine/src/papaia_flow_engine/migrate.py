"""Versioned plain-SQL migrations of the schema ``flow_exec`` (and of other
Flow schemas that use the same runner with their own package and table).

Files ``NNNN_name.sql`` are applied in order, each in its own transaction,
under an advisory lock so that two instances never migrate at once. The
checksum of every applied file is kept; a changed file is an error.

Each migration sets its own short ``lock_timeout`` (ADR 0110): an ``ALTER``
waiting for its lock would queue every later statement of the application on
that table behind it. A migration that does not get its lock in time is rolled
back and retried with jittered, growing backoff, a bounded number of times
(``FLOW_DB_MIGRATION_LOCK_TIMEOUT_S``, ``FLOW_DB_MIGRATION_ATTEMPTS``).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import random
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from importlib import resources

import asyncpg

log = logging.getLogger("papaia.flow.migrate")

_LOCK_KEY = 0x666C6F77_6D696772  # "flowmigr"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


MIGRATION_LOCK_TIMEOUT_S = 5.0
MIGRATION_ATTEMPTS = 5


@dataclass(frozen=True)
class LockRetry:
    """Lock limit of one migration and its bounded retry."""

    lock_timeout_s: float = MIGRATION_LOCK_TIMEOUT_S
    attempts: int = MIGRATION_ATTEMPTS
    base_s: float = 1.0
    cap_s: float = 30.0

    def __post_init__(self) -> None:
        if self.lock_timeout_s <= 0:
            raise ValueError("FLOW_DB_MIGRATION_LOCK_TIMEOUT_S must be positive")
        if self.attempts < 1:
            raise ValueError("FLOW_DB_MIGRATION_ATTEMPTS must be at least 1")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> LockRetry:
        timeout = env.get("FLOW_DB_MIGRATION_LOCK_TIMEOUT_S", "").strip()
        attempts = env.get("FLOW_DB_MIGRATION_ATTEMPTS", "").strip()
        try:
            return cls(
                float(timeout) if timeout else MIGRATION_LOCK_TIMEOUT_S,
                int(attempts) if attempts else MIGRATION_ATTEMPTS,
            )
        except ValueError as exc:
            if "FLOW_DB_MIGRATION_" in str(exc):
                raise
            raise ValueError(f"FLOW_DB_MIGRATION_*: not a number: {exc}") from None

    def delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Wait before attempt ``attempt + 1``: half to all of the doubled base,
        capped; the jitter keeps instances that started together apart."""
        nominal: float = min(self.cap_s, self.base_s * 2.0 ** (attempt - 1))
        roll: float = (rng or random.Random()).random()  # noqa: S311 - jitter, not a secret
        return nominal / 2 + roll * nominal / 2


Sleep = Callable[[float], Awaitable[None]]


DEFAULT_PACKAGE = "papaia_flow_engine.migrations"
DEFAULT_TABLE = "flow_exec_migrations"
_TABLE = re.compile(r"^[a-z_][a-z0-9_]*$")


def available(package: str = DEFAULT_PACKAGE) -> list[Migration]:
    found = []
    for entry in resources.files(package).iterdir():
        match = _NAME.match(entry.name)
        if match:
            found.append(Migration(int(match.group(1)), entry.name, entry.read_text("utf-8")))
    found.sort(key=lambda m: m.version)
    versions = [m.version for m in found]
    if versions != list(range(1, len(found) + 1)):
        raise MigrationError(f"migration versions are not contiguous: {versions}")
    return found


async def migrate(
    con: asyncpg.Connection,
    *,
    package: str = DEFAULT_PACKAGE,
    table: str = DEFAULT_TABLE,
    retry: LockRetry | None = None,
    sleep: Sleep = asyncio.sleep,
) -> list[int]:
    """Apply missing migrations of ``package``; return the versions applied now.

    Every package keeps its applied versions in its own table ``public.<table>``.
    """
    if not _TABLE.match(table):
        raise MigrationError(f"invalid migration table name {table!r}")
    policy = retry or LockRetry.from_env(os.environ)
    applied_now: list[int] = []
    await con.execute("SELECT pg_advisory_lock($1)", _LOCK_KEY)
    try:
        await con.execute(
            f"CREATE TABLE IF NOT EXISTS public.{table} ("  # noqa: S608 - checked name
            " version int PRIMARY KEY, name text NOT NULL, checksum text NOT NULL,"
            " applied_at timestamptz NOT NULL DEFAULT clock_timestamp())"
        )
        rows = await con.fetch(f"SELECT version, checksum FROM public.{table}")  # noqa: S608
        done = {r["version"]: r["checksum"] for r in rows}
        for migration in available(package):
            if migration.version in done:
                if done[migration.version] != migration.checksum:
                    raise MigrationError(f"applied migration {migration.name} was changed")
                continue
            await _apply(con, migration, table, policy, sleep)
            applied_now.append(migration.version)
    finally:
        await con.execute("SELECT pg_advisory_unlock($1)", _LOCK_KEY)
    return applied_now


async def _apply(
    con: asyncpg.Connection, migration: Migration, table: str, policy: LockRetry, sleep: Sleep
) -> None:
    for attempt in range(1, policy.attempts + 1):
        try:
            async with con.transaction():
                await con.execute(
                    "SELECT set_config('lock_timeout', $1, true)",
                    f"{int(policy.lock_timeout_s * 1000)}ms",
                )
                await con.execute(migration.sql)
                await con.execute(
                    f"INSERT INTO public.{table} (version, name, checksum)"  # noqa: S608
                    " VALUES ($1, $2, $3)",
                    migration.version,
                    migration.name,
                    migration.checksum,
                )
        except asyncpg.exceptions.LockNotAvailableError:
            if attempt == policy.attempts:
                break
            wait = policy.delay(attempt)
            log.warning(
                "migration %s did not get its lock (attempt %s); retry in %.1f s",
                migration.name,
                attempt,
                wait,
            )
            await sleep(wait)
        else:
            return
    raise MigrationError(
        f"migration {migration.name} did not get its lock in {policy.attempts} attempts"
    )
