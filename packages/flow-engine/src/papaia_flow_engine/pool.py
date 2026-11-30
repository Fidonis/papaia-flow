"""Connections of ``flow-control`` to PostgreSQL.

Every session gets ``idle_in_transaction_session_timeout``: a transaction left
open would hold back vacuum and let the hot queue table grow without bound
(MP-a, spec change 4). TCP keepalives let the server drop a cut-off leader
quickly so that the standby takes over (OP-116, MP-a).

Every session also carries ``statement_timeout`` and ``lock_timeout``, and
every asyncpg pool or connection a ``command_timeout`` above the statement
limit (ADR 0110): a statement stuck behind a lock or a slow plan fails within
a known time instead of holding a worker, a request or the leader loop. The
server cancels first, so the session stays usable. The migration connection
has its own, larger limits (``FLOW_DB_MIGRATION_*``).

``FLOW_DSN`` may name several hosts (``postgresql://u:p@db1:5432,db2:5432/flow``);
asyncpg tries them in order. With more than one host and no explicit
``target_session_attrs``, Flow asks for ``read-write``, so after a fail-over
every new connection lands on the new primary. Pools and the migration
connection retry refused connections with jittered backoff until
``FLOW_DB_CONNECT_DEADLINE_S`` (default 120 s, the RTO of size class L)
instead of exiting at the first refusal (ADR 0110).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import asyncpg

log = logging.getLogger("papaia.flow.pool")

IDLE_IN_TRANSACTION_TIMEOUT_S = 60.0
STATEMENT_TIMEOUT_S = 60.0
LOCK_TIMEOUT_S = 5.0
COMMAND_TIMEOUT_S = 90.0
MIGRATION_STATEMENT_TIMEOUT_S = 1800.0
# The client waits this much longer than the server limit, so the server's
# cancellation arrives before the client gives up on the connection.
COMMAND_MARGIN_S = 30.0


def _seconds(env: Mapping[str, str], name: str, default: float) -> float:
    text = env.get(name, "").strip()
    if not text:
        return default
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds, not {text!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class Timeouts:
    """Server limits of a session and the client limit of its commands."""

    statement_s: float = STATEMENT_TIMEOUT_S
    lock_s: float = LOCK_TIMEOUT_S
    command_s: float = COMMAND_TIMEOUT_S

    def __post_init__(self) -> None:
        if min(self.statement_s, self.lock_s, self.command_s) <= 0:
            raise ValueError("FLOW_DB_*_TIMEOUT_S must be positive")
        if self.lock_s > self.statement_s:
            raise ValueError("FLOW_DB_LOCK_TIMEOUT_S must not exceed the statement limit")
        if self.command_s <= self.statement_s:
            raise ValueError("FLOW_DB_COMMAND_TIMEOUT_S must exceed the statement limit")

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Timeouts:
        """``FLOW_DB_STATEMENT_TIMEOUT_S``, ``FLOW_DB_LOCK_TIMEOUT_S``,
        ``FLOW_DB_COMMAND_TIMEOUT_S``."""
        statement = _seconds(env, "FLOW_DB_STATEMENT_TIMEOUT_S", STATEMENT_TIMEOUT_S)
        command_default = max(COMMAND_TIMEOUT_S, statement + COMMAND_MARGIN_S)
        return cls(
            statement,
            _seconds(env, "FLOW_DB_LOCK_TIMEOUT_S", LOCK_TIMEOUT_S),
            _seconds(env, "FLOW_DB_COMMAND_TIMEOUT_S", command_default),
        )

    @classmethod
    def migration_from_env(cls, env: Mapping[str, str]) -> Timeouts:
        """Limits of the migration connection: ``FLOW_DB_MIGRATION_STATEMENT_TIMEOUT_S``.

        Waiting for another instance's migration lock is bounded by the same
        limit; each migration sets its own short ``lock_timeout``
        (:mod:`papaia_flow_engine.migrate`)."""
        statement = _seconds(
            env, "FLOW_DB_MIGRATION_STATEMENT_TIMEOUT_S", MIGRATION_STATEMENT_TIMEOUT_S
        )
        return cls(statement, statement, statement + COMMAND_MARGIN_S)


CONNECT_DEADLINE_S = 120.0
# Failures after which another attempt can succeed: the server is down,
# starting, unreachable, or (multi-host) not the primary yet.
TRANSIENT: tuple[type[BaseException], ...] = (
    OSError,
    TimeoutError,
    asyncpg.exceptions.CannotConnectNowError,
    asyncpg.exceptions.TargetServerAttributeNotMatched,
    asyncpg.exceptions.ConnectionDoesNotExistError,
)


@dataclass(frozen=True)
class Reconnect:
    """Retry of a connection attempt with jittered, doubling backoff."""

    deadline_s: float = CONNECT_DEADLINE_S
    base_s: float = 0.5
    cap_s: float = 10.0

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Reconnect:
        return cls(_seconds(env, "FLOW_DB_CONNECT_DEADLINE_S", CONNECT_DEADLINE_S))

    def delay(self, attempt: int, rng: random.Random) -> float:
        nominal: float = min(self.cap_s, self.base_s * 2.0 ** (attempt - 1))
        return nominal / 2 + rng.random() * nominal / 2

    async def run[T](
        self,
        attempt: Callable[[], Awaitable[T]],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
    ) -> T:
        """``attempt()`` until it succeeds; a transient failure is retried
        until the deadline, then raised; any other failure is raised at once."""
        roll = rng or random.Random()  # noqa: S311 - jitter, not a secret
        end = clock() + self.deadline_s
        n = 0
        while True:
            n += 1
            try:
                return await attempt()
            except TRANSIENT as exc:
                wait = min(self.delay(n, roll), end - clock())
                if wait <= 0:
                    raise
                log.warning(
                    "database not reachable (%s); retry in %.1f s", type(exc).__name__, wait
                )
                await sleep(wait)


def writer_dsn(dsn: str) -> str:
    """``dsn`` with ``target_session_attrs=read-write`` when it names more
    than one host and chooses no session attribute itself."""
    parts = urlsplit(dsn)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    hosts = parts.netloc.rpartition("@")[2]
    if "," not in hosts and "," not in query.get("host", ""):
        return dsn
    if "target_session_attrs" in query:
        return dsn
    return dsn + ("&" if parts.query else "?") + "target_session_attrs=read-write"


def session_settings(
    application_name: str = "flow-control",
    idle_in_transaction_timeout_s: float = IDLE_IN_TRANSACTION_TIMEOUT_S,
    timeouts: Timeouts | None = None,
) -> dict[str, str]:
    if idle_in_transaction_timeout_s <= 0:
        raise ValueError("idle_in_transaction_timeout_s must be positive")
    limits = timeouts or Timeouts()
    return {
        "application_name": application_name,
        "idle_in_transaction_session_timeout": str(int(idle_in_transaction_timeout_s * 1000)),
        "statement_timeout": str(int(limits.statement_s * 1000)),
        "lock_timeout": str(int(limits.lock_s * 1000)),
        "tcp_keepalives_idle": "5",
        "tcp_keepalives_interval": "2",
        "tcp_keepalives_count": "3",
    }


async def init_connection(con: asyncpg.Connection) -> None:
    await con.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")


async def create_pool(
    dsn: str,
    *,
    min_size: int = 1,
    max_size: int = 10,
    application_name: str = "flow-control",
    idle_in_transaction_timeout_s: float = IDLE_IN_TRANSACTION_TIMEOUT_S,
    timeouts: Timeouts | None = None,
    reconnect: Reconnect | None = None,
) -> asyncpg.Pool:
    limits = timeouts or Timeouts.from_env(os.environ)

    async def attempt() -> Any:
        return await asyncpg.create_pool(
            writer_dsn(dsn),
            min_size=min_size,
            max_size=max_size,
            init=init_connection,
            command_timeout=limits.command_s,
            server_settings=session_settings(
                application_name, idle_in_transaction_timeout_s, limits
            ),
        )

    pool: asyncpg.Pool = await (reconnect or Reconnect.from_env(os.environ)).run(attempt)
    return pool


async def connect(
    dsn: str,
    *,
    application_name: str = "flow-control",
    idle_in_transaction_timeout_s: float = IDLE_IN_TRANSACTION_TIMEOUT_S,
    timeouts: Timeouts | None = None,
    reconnect: Reconnect | None = None,
) -> asyncpg.Connection:
    """One connection; a refused connection fails at once unless ``reconnect``
    is given (the loops that call this retry on their own schedule)."""
    limits = timeouts or Timeouts.from_env(os.environ)

    async def attempt() -> Any:
        return await asyncpg.connect(
            writer_dsn(dsn),
            command_timeout=limits.command_s,
            server_settings=session_settings(
                application_name, idle_in_transaction_timeout_s, limits
            ),
        )

    con: asyncpg.Connection = await (attempt() if reconnect is None else reconnect.run(attempt))
    await init_connection(con)
    return con


async def connect_for_migration(
    dsn: str, *, application_name: str = "flow-control-migrate"
) -> asyncpg.Connection:
    """The connection that runs migrations, with the larger limits of
    :meth:`Timeouts.migration_from_env`."""
    return await connect(
        dsn,
        application_name=application_name,
        timeouts=Timeouts.migration_from_env(os.environ),
        reconnect=Reconnect.from_env(os.environ),
    )
