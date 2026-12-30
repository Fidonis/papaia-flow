"""The console's shared state in the database (FLO-01; ADR 0178, migration 0045).

Needs ``FLOW_TEST_DSN`` (``make test-db``). Two replicas are two pools on
the same database, each with its own :class:`ConsoleState`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
from api_support import reset_api
from engine_support import dsn  # noqa: F401
from test_console import Rig, rig
from test_console_replicas import renew_in_parallel

from papaia_flow_engine import pool as engine_pool
from papaia_flow_services import console_state
from papaia_flow_services.api_store import api_grants
from papaia_flow_services.console import SESSION_COOKIE
from papaia_flow_services.console_state import ConsoleState, PgRows

ROLE = "flow_cstate_t"


@asynccontextmanager
async def replicas(
    url: str, clock: Callable[[], float] = time.time
) -> AsyncIterator[tuple[ConsoleState, ...]]:
    await reset_api(url)
    pools: list[asyncpg.Pool] = [
        await engine_pool.create_pool(url, min_size=1, max_size=2) for _ in range(2)
    ]
    try:
        yield tuple(ConsoleState(PgRows(p), clock=clock) for p in pools)
    finally:
        for p in pools:
            await p.close()


def test_a_row_written_by_one_replica_is_read_by_the_other(dsn: str) -> None:  # noqa: F811
    async def main() -> None:
        now = time.time()
        async with replicas(dsn) as (a, b):
            await a.put(
                "session", "cookie-1", "cookie-1", {"t": "secret-token"}, ends=now + 60,
                limit=10, sid="sid-1", subject="u-anna",
            )  # fmt: skip
            assert await b.get("session", "cookie-1", "cookie-1") == {"t": "secret-token"}
            assert await b.get("session", "cookie-1", "other") is None
            assert await b.save("session", "cookie-1", "cookie-1", {"t": "new"}, ends=now + 90)
            assert await a.get("session", "cookie-1", "cookie-1") == {"t": "new"}
            assert await a.count("session") == 1
            assert await b.end_sessions(sid="sid-1", subject=None) == 1
            assert await a.get("session", "cookie-1", "cookie-1") is None
            assert not await b.save("session", "cookie-1", "cookie-1", {"t": "x"}, ends=now + 9)

    asyncio.run(main())


def test_the_table_holds_digests_and_sealed_content_only(dsn: str) -> None:  # noqa: F811
    async def main() -> None:
        async with replicas(dsn) as (a, _b):
            await a.put(
                "session", "cookie-2", "cookie-2", {"access_token": "eyJ-secret"},
                ends=time.time() + 60, limit=10, sid="sid-2", subject="u-anna",
            )  # fmt: skip
            rows = a.rows
            assert isinstance(rows, PgRows)
            row = await rows.pool.fetchrow("SELECT * FROM flow_api.console_state")
            assert row["key"] == console_state.digest("cookie-2")
            assert row["sid"] == console_state.digest("sid-2")
            assert row["subject"] == console_state.digest("u-anna")
            assert b"eyJ-secret" not in bytes(row["sealed"])
            assert b"cookie-2" not in bytes(row["sealed"])

    asyncio.run(main())


def test_ended_rows_count_as_absent_and_each_kind_is_bounded(dsn: str) -> None:  # noqa: F811
    now = [time.time()]

    async def main() -> None:
        async with replicas(dsn, clock=lambda: now[0]) as (a, b):
            for n in range(3):
                await a.put("login", f"s-{n}", "b", {"n": n}, ends=now[0] + 600, limit=2)
            assert await b.count("login") == 2  # noqa: PLR2004
            assert await b.get("login", "s-0", "b") is None  # the oldest gave way
            assert await b.get("login", "s-2", "b") == {"n": 2}
            now[0] += 601
            assert await b.get("login", "s-2", "b") is None
            assert await b.count("login") == 0
            # A logout token is used once, on whichever replica it arrives.
            assert await a.first("logout", "jti-1", ends=now[0] + 300, limit=10)
            assert not await b.first("logout", "jti-1", ends=now[0] + 300, limit=10)
            await b.drop("logout", "jti-1")
            assert await a.first("logout", "jti-1", ends=now[0] + 300, limit=10)

    asyncio.run(main())


def test_a_save_on_a_stale_version_is_refused_and_a_row_is_claimed_once(
    dsn: str,  # noqa: F811
) -> None:
    async def main() -> None:
        now = time.time()
        async with replicas(dsn) as (a, b):
            await a.put("session", "cookie-3", "cookie-3", {"t": 1}, ends=now + 60, limit=10)
            found = await b.fetch("session", "cookie-3", "cookie-3")
            assert found == ({"t": 1}, 0)
            assert await a.save(
                "session", "cookie-3", "cookie-3", {"t": 2}, ends=now + 60, expect=0
            )
            # b still holds version 0: its save is refused, the row keeps a's value.
            assert not await b.save(
                "session", "cookie-3", "cookie-3", {"t": 9}, ends=now + 60, expect=0
            )
            assert await b.fetch("session", "cookie-3", "cookie-3") == ({"t": 2}, 1)
            await a.put("login", "state-3", "bind", {"v": "x"}, ends=now + 60, limit=10)
            rows = a.rows
            assert isinstance(rows, PgRows)
            key = console_state.digest("state-3")
            seen = await rows.get("login", key, now=now)
            assert seen is not None
            claims = await asyncio.gather(
                *(r.rows.claim("login", key, seen.sealed, now=now) for r in (a, b))
            )
            assert sorted(claims) == [False, True]
            assert await b.take("login", "state-3", "bind") is None

    asyncio.run(main())


def test_flow_api_works_with_its_own_grant_only(dsn: str) -> None:  # noqa: F811
    """flow-api's grant on the table of migration 0045 is enough, and it is all."""
    statements = [g for g in api_grants(ROLE) if "flow_api.console_state" in g]
    assert statements == [
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON flow_api.console_state TO {ROLE}"
    ]

    async def as_role(con: asyncpg.Connection) -> None:
        await engine_pool.init_connection(con)
        await con.execute(f"SET ROLE {ROLE}")

    async def main() -> None:
        await reset_api(dsn)
        con = await engine_pool.connect(dsn)
        try:
            if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE):
                await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
                await con.execute(f"DROP ROLE {ROLE}")
            await con.execute(f"CREATE ROLE {ROLE} NOLOGIN")
            await con.execute(f"GRANT USAGE ON SCHEMA flow_api TO {ROLE}")
            for statement in statements:
                await con.execute(statement)
            limited = await asyncpg.create_pool(dsn, min_size=1, max_size=2, init=as_role)
            try:
                state = ConsoleState(PgRows(limited))
                ends = time.time() + 60
                await state.put("session", "c", "c", {"a": 1}, ends=ends, limit=5, sid="s")
                assert await state.get("session", "c", "c") == {"a": 1}
                assert await state.first("logout", "j", ends=ends, limit=5)
                assert await state.end_sessions(sid="s", subject=None) == 1
                await state.drop("logout", "j")
            finally:
                await limited.close()
        finally:
            await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
            await con.execute(f"DROP ROLE {ROLE}")
            await con.close()

    asyncio.run(main())


def test_two_replicas_on_the_database_share_one_sign_in(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The two-replica test of FLO-01 with the rows of migration 0045."""

    async def main() -> None:
        await reset_api(dsn)
        p = await engine_pool.create_pool(dsn, min_size=1, max_size=4)
        try:
            async with rig(tmp_path, replicas=2, state=ConsoleState(PgRows(p))) as r:
                await scenario(r)
        finally:
            await p.close()

    async def scenario(r: Rig) -> None:
        done = await r.sign_in(return_to="/")
        assert done.status_code == 303  # noqa: PLR2004
        for _ in range(2):
            assert (await r.browser.get("/", headers={"accept-language": "de"})).status_code == 200  # noqa: PLR2004
            assert (await r.browser.get("/api/v1/me")).json()["sub"] == "u-anna"
        assert r.browser.cookies[SESSION_COOKIE]
        await r.issuer.end_session(r.issuer.session_of("anna"), "u-anna")
        assert (await r.browser.get("/api/v1/me")).status_code == 401  # noqa: PLR2004

    asyncio.run(main())


def test_parallel_requests_on_the_database_renew_the_session_once(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """#266 with the rows of the database. The pool is smaller than the number
    of requests: a waiting request holds no connection the renewal needs."""
    now = [time.time()]

    async def main() -> None:
        await reset_api(dsn)
        p = await engine_pool.create_pool(dsn, min_size=1, max_size=2)
        try:
            state = ConsoleState(PgRows(p), clock=lambda: now[0])
            async with rig(
                tmp_path,
                replicas=2,
                state=state,
                clock=lambda: now[0],
                lifetime=60,
                idle=7200,
                renewal_s=0.1,
            ) as r:
                await renew_in_parallel(r, now)
        finally:
            await p.close()

    asyncio.run(main())
