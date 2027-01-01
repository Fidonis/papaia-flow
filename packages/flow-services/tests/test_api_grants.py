"""Privileges of the role of ``flow-api`` on the schema ``flow_api`` (SE-39 e, ADR 0044).

Every table of ``flow_api`` after all migrations is either granted to the
role of flow-api (``api_grants``) or named in :data:`CONTROL_ONLY` with the
reason. A migration that adds a table fails here until one of the two is
decided. Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
import httpx
import pytest
from api_support import HELLO, ApiRig, api_rig, auth, follow_four_eyes
from engine_support import EveryTrace, dsn, run  # noqa: F401 - fixture

from papaia_flow_contract.roles import provision_role
from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine import trace_deletions as stored_deletions
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_services import own_templates, trace_debug, trace_deletions, trace_notice
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import Deployments, api_grants
from papaia_flow_services.batches import Batches
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import migrate_schemas

ROLE = "flow_api_grants_t"
DIGEST = "sha256:" + "d" * 64

# Tables of flow-control alone: flow-api holds no privilege on them.
CONTROL_ONLY: dict[str, str] = {
    # The rows of a batch with their payload; flow-control splits a batch
    # and starts its chunks, flow-api reads only the error list.
    "batch_chunks": "payload of a batch, split and started by flow-control",
    # flow-api sends commands over mTLS; the answers are kept by flow-control
    # so that a repeated command has no second effect.
    "commands": "answers of commands, kept by flow-control",
    # The erasure journal in the stack (RE-06, ADR 0160).
    "erasure_applied": "position in the erasure journal, applied by flow-control",
    "erasure_parked": "parked lines of the erasure journal, applied by flow-control",
    # The purge of leftovers after the retention period (ADR 0088).
    "erasure_tasks": "purge tasks of the retention run by flow-control",
    # The mail addresses of persons are never read through the API (ADR 0113).
    "notification_addresses": "mail addresses of persons",
    # flow-api asks flow-control for the rating of a run and never reads it: what
    # can be rated is decided there (ADR 0245). An erasure removes it there too.
    "run_ratings": "ratings of results, kept, read and erased by flow-control",
    # State between runs is never read through the API (ADR 0076).
    "state_entries": "state between runs",
    # A parent run and the run of its subflow, delivered by flow-control.
    "subflows": "links of parent and subflow runs, delivered by flow-control",
}


async def _drop(con: asyncpg.Connection) -> None:
    if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE):
        await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
        await con.execute(f"DROP ROLE {ROLE}")


async def _as_api(con: asyncpg.Connection) -> None:
    await engine_pool.init_connection(con)
    await con.execute(f"SET ROLE {ROLE}")


@asynccontextmanager
async def migrated(dsn: str) -> AsyncIterator[tuple[ApiRig, asyncpg.Connection]]:  # noqa: F811
    """Every schema of Flow as flow-control migrates it at its start, and no
    role of the test yet."""
    async with api_rig(dsn) as owner, owner.env.pool.acquire() as con:
        await migrate_schemas(con)
        await _drop(con)
        try:
            yield owner, con
        finally:
            await _drop(con)


@asynccontextmanager
async def restricted(dsn: str) -> AsyncIterator[tuple[ApiRig, asyncpg.Pool]]:  # noqa: F811
    """A pool with the privileges of flow-api, nothing more."""
    async with migrated(dsn) as (owner, con):
        await con.execute(f"CREATE ROLE {ROLE} NOLOGIN")
        for stmt in api_grants(ROLE):
            await con.execute(stmt)
        pool = await asyncpg.create_pool(owner.env.dsn, min_size=1, max_size=2, init=_as_api)
        try:
            yield owner, pool
        finally:
            await pool.close()


async def _granted(con: asyncpg.Connection, table: str) -> bool:
    granted: bool = await con.fetchval(
        "SELECT has_table_privilege($1, $2::regclass, 'SELECT, INSERT, UPDATE, DELETE')"
        " OR has_any_column_privilege($1, $2::regclass, 'SELECT, INSERT, UPDATE')",
        ROLE,
        f"flow_api.{table}",
    )
    return granted


def test_every_flow_api_table_is_granted_or_control_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with restricted(dsn) as (owner, _pool):
            rows = await owner.env.pool.fetch(
                "SELECT c.relname FROM pg_class c"
                " JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'flow_api' AND c.relkind IN ('r', 'p')"
            )
            tables = {r["relname"] for r in rows}
            async with owner.env.pool.acquire() as con:
                ungranted = {t for t in tables if not await _granted(con, t)}
            assert "templates" in tables
            # A new table needs a grant or an entry in CONTROL_ONLY; an entry
            # whose table is gone or now granted goes too.
            assert ungranted == set(CONTROL_ONLY), (
                f"without a decision: {sorted(ungranted - set(CONTROL_ONLY))}; "
                f"stale entries: {sorted(set(CONTROL_ONLY) - ungranted)}"
            )

    run(body())


def test_own_templates_are_kept_with_the_api_role(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with restricted(dsn) as (owner, pool):
            # An identity column needs no privilege on its sequence.
            sequence = await owner.env.val(
                "SELECT pg_get_serial_sequence('flow_api.templates', 'id')"
            )
            await owner.env.sql(f"REVOKE ALL ON SEQUENCE {sequence} FROM {ROLE}")
            assert not await owner.env.val(
                "SELECT has_sequence_privilege($1, $2, 'USAGE')", ROLE, sequence
            )
            facts = {
                "title": "Angebot",
                "description": "",
                "folder": "demo",
                "workflow": "offer",
                "version": "1.0",
                "saved_by": "P-adm",
                "bundle": "{}",
                "bundle_digest": DIGEST,
            }
            ident = await own_templates.save(pool, **facts)
            with pytest.raises(own_templates.TemplateTakenError):
                await own_templates.save(pool, **facts)
            assert [r["id"] for r in await own_templates.listed(pool)] == [ident]
            row = await own_templates.one(pool, ident)
            assert row is not None
            assert row["bundle_digest"] == DIGEST
            # A template is never changed.
            async with pool.acquire() as con:
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await con.execute("UPDATE flow_api.templates SET title = 'x'")
            await own_templates.remove(pool, ident)
            assert await own_templates.one(pool, ident) is None

    run(body())


def test_batch_errors_are_read_with_the_api_role(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with restricted(dsn) as (owner, pool):
            batch = await owner.env.val(
                "INSERT INTO flow_api.batches (run_id, step, workflow, folder,"
                " deployment_digest, run_mode, pointer, path, frame, size, parallel, total)"
                " VALUES (7, 'rows', 'mass', 'demo', $1, 'service', '/rows', 'rows', '{}',"
                " 10, 1, 1) RETURNING id",
                DIGEST,
            )
            await owner.env.sql(
                "INSERT INTO flow_api.batch_errors (batch_id, row_no, step, error, child_run)"
                " VALUES ($1, 0, 'rows', '{\"class\": \"x\"}', 8)",
                batch,
            )
            batches = Batches(pool, owner.env.layer, owner.api.interpreter)
            errors = await batches.errors(7, "rows", -1, 10)
            assert errors == [{"row": 0, "step": "rows", "error": {"class": "x"}, "run_id": 8}]
            # The frame of a batch stays with flow-control.
            async with pool.acquire() as con:
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await con.fetchval("SELECT frame FROM flow_api.batches")

    run(body())


def test_an_installation_migrated_without_a_grant_gets_it_at_the_next_start(
    dsn: str,  # noqa: F811
) -> None:
    """flow-control applies ``api_grants`` at every start (``provision_role``);
    a table a release added without its grant needs no migration."""

    async def body() -> None:
        async with migrated(dsn) as (_owner, con):
            await provision_role(con, ROLE, "p" * 24, api_grants)
            missing = ("templates", "llm_usage", "batches", "batch_errors")
            for table in missing:
                await con.execute(f"REVOKE ALL ON flow_api.{table} FROM {ROLE}")
            assert not [t for t in missing if await _granted(con, t)]

            await provision_role(con, ROLE, "q" * 24, api_grants)

            assert [t for t in missing if await _granted(con, t)] == list(missing)
            held = {
                privilege: await con.fetchval(
                    "SELECT has_table_privilege($1, 'flow_api.templates', $2)", ROLE, privilege
                )
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE")
            }
            assert held == {"SELECT": True, "INSERT": True, "UPDATE": False, "DELETE": True}

    run(body())


def test_the_traces_are_shown_and_set_with_the_api_role(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every operation about traces (ADR 0240 to ADR 0246): flow-api reads with
    its own role, flow-control changes. None fails for a missing privilege."""
    monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", True)

    async def body() -> None:
        async with restricted(dsn) as (owner, pool):
            await owner.apply(HELLO)
            await follow_four_eyes(owner, "off")
            api = owner.api
            api.collector = True
            run_id = await owner.start()
            api.access = AccessStore(pool)
            api.deployments = Deployments(pool)
            api.layer = PgExecutionLayer(pool, 0)
            admin = ("flow-admin",)

            async def ask(method: str, path: str, body: object = None) -> httpx.Response:
                headers = auth(*admin, sub="adm", key=str(uuid.uuid4()))
                return await owner.http.request(method, PREFIX + path, json=body, headers=headers)

            hello = "/workflows/hello"
            for path in ("/trace-mode", f"{hello}/trace-mode", f"{hello}/trace-debug"):
                found = await ask("GET", path)
                assert found.status_code == 200, (path, found.text)  # noqa: PLR2004
            asked = await ask("POST", f"{hello}/trace-debug", {"reason": "why"})
            assert asked.status_code == 201, asked.text  # noqa: PLR2004
            number = asked.json()["id"]
            for method, path, body in (
                ("POST", f"{hello}/trace-debug/{number}/approval", {}),
                ("GET", f"{hello}/trace-debug", None),
                ("GET", f"/runs/{run_id}", None),
                ("GET", "/debug-notice?workflow=hello", None),
                ("GET", f"/debug-notice?run={run_id}", None),
                ("POST", f"{hello}/trace-debug/{number}/end", {"released": True}),
                ("POST", f"{hello}/trace-mode", {"mode": "off"}),
                ("POST", "/trace-mode", {"mode": "off"}),
            ):
                answer = await ask(method, path, body)
                assert answer.status_code == 200, (path, answer.text)  # noqa: PLR2004
            # An administrator alone does not see the result of a run.
            assert (await ask("GET", f"/runs/{run_id}/rating")).status_code == 404  # noqa: PLR2004

    run(body())


def test_flow_api_reads_no_trace_that_waits(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with restricted(dsn) as (_owner, pool):
            assert await trace_deletions.waiting(pool) == 0
            with pytest.raises(asyncpg.InsufficientPrivilegeError):
                await stored_deletions.due(pool, dt.datetime.now(dt.UTC), lambda _tries: 1)

    run(body())


def test_tel_16_the_api_role_reads_the_notice_of_debug_and_changes_nothing_of_it(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """flow-api answers ``/debug-notice`` itself (ADR 0246): it reads the releases
    and the state of a run, and only flow-control writes either."""
    monkeypatch.setattr(trace_debug, "NOTICE_SHOWN", True)

    async def body() -> None:
        async with restricted(dsn) as (owner, pool):
            await owner.apply()
            control = owner.api.control
            assert isinstance(control, LocalControl)
            number = (await control.trace_debug.request("hello", "x", "P-adm"))["id"]
            await control.trace_debug.approve("hello", number, "P-adm2", admin=True)
            owner.env.layer.own_traces = EveryTrace()
            headers = auth("flow-user", key="k-1", azp="flow-console")
            started = await owner.http.post(
                "/api/v1/runs",
                json={"workflow": "hello", "input": {}},
                headers=headers | {trace_notice.HEADER: str(number)},
            )
            run_id = started.json()["run_id"]

            owner.api.collector = True
            owner.api.access.pool = pool
            owner.api.deployments.pool = pool
            owner.api.layer = PgExecutionLayer(pool, 0)
            for query in ({"run": run_id}, {"workflow": "hello"}):
                answer = await owner.http.get(
                    "/api/v1/debug-notice", params=query, headers=auth("flow-user")
                )
                assert answer.status_code == 200, answer.text
                assert answer.json()["notice"]["ids"] == [number]
                assert answer.json()["content"] is (True if "run" in query else None)
            async with pool.acquire() as con:
                for forbidden in (
                    "UPDATE flow_api.trace_debug SET ended_at = NULL",
                    "SELECT * FROM flow_api.run_ratings",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await con.execute(forbidden)

    run(body())
