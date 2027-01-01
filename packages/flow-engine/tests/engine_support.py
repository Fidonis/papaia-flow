"""Shared helpers of the database tests (no conftest: module names stay unique).

The tests need ``FLOW_TEST_DSN`` pointing to a database whose name ends in
``_test`` (``make test-db``); without it they are skipped. Every test gets a
fresh schema ``flow_exec``.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Coroutine, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import asyncpg
import pytest

from papaia_flow_engine import pool
from papaia_flow_engine.interface import LEASE_S, RunPlan, StepPlan
from papaia_flow_engine.leadership import Leadership
from papaia_flow_engine.migrate import migrate
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.run_identity import RunIdentity, for_run

DSN_ENV = "FLOW_TEST_DSN"
DIGEST = "sha256:" + "a" * 64
OTHER_DIGEST = "sha256:" + "b" * 64
# The account the runs of the tests act as (FL-14, D-06).
TEST_ACCOUNT = "svc-flow-test"


async def event_identity(_subscription: str, _digest: str) -> RunIdentity:
    """The identity of every run a test event starts: the test account."""
    return for_run("event", "service", service_account=TEST_ACCOUNT)


def require_dsn() -> str:
    dsn = os.environ.get(DSN_ENV)
    if not dsn:
        pytest.skip(f"needs {DSN_ENV} (make test-db)")
    name = (urlparse(dsn).path or "/").lstrip("/")
    if not name.endswith("_test"):
        pytest.fail(f"{DSN_ENV} must point to a database ending in _test, not {name!r}")
    return dsn


@contextmanager
def sqlstate(code: str) -> Iterator[None]:
    """Expect an error of the database with SQLSTATE ``code`` (FX001 to FX004)."""
    with pytest.raises(asyncpg.PostgresError) as caught:
        yield
    assert caught.value.sqlstate == code, caught.value


@pytest.fixture
def dsn() -> str:
    return require_dsn()


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


class EveryTrace:
    """Every run may have a trace of its own (``PgExecutionLayer.own_traces``)."""

    async def starts(self, _con: Any, _start: Any) -> bool:
        return True

    async def goes_on(self, _con: Any, _run_id: int) -> bool:
        return True


@dataclass
class Env:
    dsn: str
    pool: asyncpg.Pool
    layer: PgExecutionLayer
    leader: Leadership

    async def sql(self, query: str, *args: Any) -> str:
        result: str = await self.pool.execute(query, *args)
        return result

    async def val(self, query: str, *args: Any) -> Any:
        return await self.pool.fetchval(query, *args)

    async def rows(self, query: str, *args: Any) -> list[asyncpg.Record]:
        rows: list[asyncpg.Record] = await self.pool.fetch(query, *args)
        return rows

    async def above_run(self, run_id: int) -> int | None:
        """The run above ``run_id`` (ADR 0240)."""
        found: int | None = await self.val(
            "SELECT above_run FROM flow_exec.runs WHERE run_id = $1", run_id
        )
        return found

    async def bare_run(self, workflow: str, above: int | None) -> int:
        """A row of a run without a plan, below ``above``."""
        run_id: int = await self.val(
            "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps, above_run)"
            " VALUES ($1, 'demo', 'sha256:' || repeat('0', 64), '[]', $2) RETURNING run_id",
            workflow,
            above,
        )
        return run_id

    async def ended_run(self, workflow: str, above: int | None) -> int:
        """Like :meth:`bare_run`, of a run that succeeded."""
        run_id: int = await self.val(
            "INSERT INTO flow_exec.runs (workflow, folder, deployment_digest, steps, above_run,"
            " state, input, finished_at) VALUES ($1, 'demo', 'sha256:' || repeat('0', 64), '[]',"
            " $2, 'succeeded', '{}', clock_timestamp()) RETURNING run_id",
            workflow,
            above,
        )
        return run_id

    async def run_row(self, run_id: int) -> dict[str, Any]:
        """Every column of a run (for tests outside the engine package)."""
        row = await self.val(
            "SELECT to_jsonb(r)::text FROM flow_exec.runs r WHERE run_id = $1", run_id
        )
        found: dict[str, Any] = json.loads(row)
        return found

    async def expire_lease(self, run_id: int) -> None:
        await self.sql(
            "UPDATE flow_exec.queue SET lease_until = clock_timestamp() - interval '1 second'"
            " WHERE run_id = $1",
            run_id,
        )

    async def marks(self, run_id: int) -> int:
        """Attempt marks of steps of a run (for tests outside the engine package)."""
        n: int = await self.val(
            "SELECT count(*) FROM flow_exec.attempt_marks WHERE run_id = $1", run_id
        )
        return n

    async def compensation_marks(self, run_id: int, outcome: str) -> int:
        n: int = await self.val(
            "SELECT count(*) FROM flow_exec.compensation_marks WHERE run_id = $1 AND outcome = $2",
            run_id,
            outcome,
        )
        return n

    async def leased(self) -> int:
        n: int = await self.val("SELECT count(*) FROM flow_exec.queue WHERE state = 'leased'")
        return n

    async def expire_compensation_lease(self, run_id: int) -> None:
        await self.sql(
            "UPDATE flow_exec.runs SET comp_lease_until = clock_timestamp()"
            " - interval '1 second' WHERE run_id = $1",
            run_id,
        )

    async def make_due(self, run_id: int) -> None:
        await self.sql(
            "UPDATE flow_exec.queue SET due_at = clock_timestamp() - interval '1 millisecond'"
            " WHERE run_id = $1",
            run_id,
        )


async def reset_schema(dsn: str) -> None:
    con = await pool.connect(dsn)
    try:
        await con.execute(
            "DROP SCHEMA IF EXISTS flow_exec CASCADE;"
            " DROP TABLE IF EXISTS public.flow_exec_migrations"
        )
        await migrate(con)
    finally:
        await con.close()


@asynccontextmanager
async def engine(
    dsn: str, *, lease_s: float = LEASE_S, holder: str = "test", **layer_kw: Any
) -> AsyncIterator[Env]:
    await reset_schema(dsn)
    leader = Leadership(dsn, holder)
    epoch = await leader.try_acquire()
    assert epoch is not None
    p = await pool.create_pool(dsn, min_size=1, max_size=4)
    try:
        yield Env(dsn, p, PgExecutionLayer(p, epoch, lease_s=lease_s, **layer_kw), leader)
        await assert_documents(p)
    finally:
        await p.close()
        await leader.release()


# Columns that hold a JSON document (object or array), never a JSON string
# with an encoded document inside (double encoding: the pool's jsonb codec
# encodes once, so callers pass the value, not json.dumps of it).
DOCUMENT_COLUMNS = (
    "flow_providers.providers.manifest",
    "flow_providers.subscriptions.config",
    "flow_providers.events.envelope",
    "flow_providers.audit.detail",
    "flow_providers.action_jobs.call",
    "flow_providers.action_jobs.answer",
    "flow_providers.callbacks.answer",
    "flow_api.deployments.lock",
    "flow_api.deployments.capabilities",
    "flow_api.idempotency.body",
    "flow_api.commands.answer",
)


async def assert_documents(p: Any) -> None:
    """Fails when a document column holds a JSON string (double encoding)."""
    async with p.acquire() as con:
        for qualified in DOCUMENT_COLUMNS:
            schema, table, column = qualified.split(".")
            exists = await con.fetchval(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_schema = $1 AND table_name = $2 AND column_name = $3",
                schema,
                table,
                column,
            )
            if not exists:
                continue
            strings = await con.fetchval(
                f'SELECT count(*) FROM "{schema}"."{table}"'  # noqa: S608 - fixed identifiers
                f" WHERE jsonb_typeof(\"{column}\") = 'string'"
            )
            assert strings == 0, f"{qualified}: {strings} value(s) stored as a JSON string"


def plan(*steps: StepPlan, folder: str = "f", workflow: str = "w", **kw: Any) -> RunPlan:
    return RunPlan(
        workflow=workflow,
        folder=folder,
        deployment_digest=kw.pop("digest", DIGEST),
        steps=steps or (StepPlan("a"),),
        **kw,
    )


async def as_person(pool: Any, run_id: int, person: str) -> None:
    """Make an enqueued run act as ``person``, started by them in the console
    (D-06), for tests of person runs above the engine (FL-15, FL-17)."""
    await pool.execute(
        "UPDATE flow_exec.runs SET trigger_kind = 'manual', identity_kind = 'person',"
        " subject = $2, initiator_azp = 'flow-console', initiator_sub = $2 WHERE run_id = $1",
        run_id,
        person,
    )


async def record_revoked(pool: Any, run_id: int) -> None:
    """Record the revocation on a run without halting it: the state a path
    that forgets to halt leaves behind, for tests of the checks above the
    engine (FL-17)."""
    await pool.execute(
        "UPDATE flow_exec.runs SET identity_revoked_at = clock_timestamp() WHERE run_id = $1",
        run_id,
    )


async def queue_traces(pool: Any, numbers: list[int]) -> None:
    """Traces that wait for their deletion, each of the run of its number."""
    await pool.execute(
        "INSERT INTO flow_exec.trace_deletions (trace_id, run_id)"
        " SELECT lpad(to_hex(n), 32, '0'), n FROM unnest($1::int[]) n",
        numbers,
    )


async def backdate_wait(pool: Any, run_id: int, at: Any) -> None:
    """Virtual clock for tests above the engine (FA-37 A4): move the start of
    the run's current wait in the journal to ``at``."""
    await pool.execute(
        "UPDATE flow_exec.journal SET at = $2 WHERE run_id = $1 AND target = 'waiting'",
        run_id,
        at,
    )


async def overdue_waits(pool: Any) -> None:
    """Virtual clock for tests above the engine (ADR 0116): every queued
    wake-up was due an hour ago and nobody served it."""
    await pool.execute("UPDATE flow_exec.queue SET due_at = clock_timestamp() - interval '1 hour'")
