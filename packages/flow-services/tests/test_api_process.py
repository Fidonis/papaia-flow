"""Separate ``flow-api`` process (M2 WP3, ADR 0044; SE-39 a/e, AR-28).

The API reads with its own database role and sends every change as a command
to ``flow-control`` over mTLS. Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import httpx
import pytest
from api_support import ApiRig, api_rig, auth, folders_on_demand, verifier
from contract_support import manifest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, run  # noqa: F401 - fixture
from tls_support import Files, Pki, aserve

from papaia_flow_contract.admin import Catalog
from papaia_flow_contract.tls import Revocations, client_context
from papaia_flow_engine import pool as engine_pool
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.api import PREFIX, FlowApi
from papaia_flow_services.api_service import wait_for_schema
from papaia_flow_services.api_store import Deployments, Idempotency, api_grants, claim_installation
from papaia_flow_services.commands import (
    PREFIX as COMMANDS,
)
from papaia_flow_services.commands import (
    LocalControl,
    RemoteControl,
    command_app,
    start_args,
)
from papaia_flow_services.health import database_probe
from papaia_flow_services.problems import ApiError

ROLE = "flow_api_t"
CID = "c" * 64


@dataclass
class Separate:
    """The in-process rig (owner, ``flow-control`` side) and the API process."""

    owner: ApiRig
    api: ApiRig
    pool: asyncpg.Pool
    ca: Pki
    control_url: str
    control: RemoteControl
    stack: AsyncExitStack


async def _as_api(con: asyncpg.Connection) -> None:
    await engine_pool.init_connection(con)
    await con.execute(f"SET ROLE {ROLE}")


async def _role(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as con:
        if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE):
            await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
            await con.execute(f"DROP ROLE {ROLE}")
        await con.execute(f"CREATE ROLE {ROLE} NOLOGIN")
        for stmt in api_grants(ROLE):
            await con.execute(stmt)


@asynccontextmanager
async def separate(dsn: str, tmp_path: Path) -> AsyncIterator[Separate]:  # noqa: F811
    evaluator = Evaluator()
    try:
        async with api_rig(dsn) as owner, AsyncExitStack() as stack:
            await _role(owner.env.pool)
            pool = await asyncpg.create_pool(owner.env.dsn, min_size=1, max_size=4, init=_as_api)
            stack.push_async_callback(pool.close)
            ca = Pki.create(tmp_path / "pki")
            local = owner.api.control
            assert isinstance(local, LocalControl)  # noqa: S101
            url = await stack.enter_async_context(
                aserve(
                    command_app(local, Revocations(None)),
                    ca.server("control"),
                    ca.ca_file("service"),
                )
            )
            client = ca.write("api", ca.service_ca.issue_service_client("api"))
            http = await _client(stack, ca, client)
            control = RemoteControl(http, url)
            api = FlowApi(
                PgExecutionLayer(pool, 0),
                Interpreter(evaluator),
                Catalog(pool),
                Deployments(pool),
                Idempotency(pool),
                verifier(),
                AccessStore(pool),
                control,
            )
            folders_on_demand(api, owner.env.pool)
            transport = httpx.ASGITransport(app=api.app())
            front = await stack.enter_async_context(
                httpx.AsyncClient(transport=transport, base_url="http://flow")
            )
            yield Separate(
                owner,
                ApiRig(owner.env, api, front, owner.registry),
                pool,
                ca,
                url,
                control,
                stack,
            )
            async with owner.env.pool.acquire() as con:
                await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
                await con.execute(f"DROP ROLE {ROLE}")
    finally:
        evaluator.close()


async def _client(stack: AsyncExitStack, ca: Pki, files: Files) -> httpx.AsyncClient:
    ctx = client_context(files.cert, files.key, ca.ca_file("service"))
    return await stack.enter_async_context(httpx.AsyncClient(verify=ctx))


def test_api_role_cannot_write_state_or_read_key_material(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.owner.apply()
            run_id = await s.owner.start()
            # Runs are read through the execution layer (AR-03; grants there).
            assert (await s.api.api.layer.run(run_id)).run_id == run_id
            async with s.pool.acquire() as con:
                assert await con.fetchval("SELECT current_user") == ROLE
                assert await con.fetchval("SELECT count(*) FROM flow_api.deployments") == 1
                for forbidden in (
                    "SELECT signing_keys FROM flow_providers.providers",
                    "SELECT * FROM flow_providers.instances",
                    "SELECT * FROM flow_providers.callbacks",
                    "SELECT * FROM flow_providers.artifacts",
                    "SELECT * FROM flow_api.commands",
                    "UPDATE flow_providers.subscriptions SET position = 'x'",
                    "UPDATE flow_api.deployments SET state = 'superseded'",
                    "INSERT INTO flow_api.deployments (workflow, folder, state, definition,"
                    " definition_digest, created_by) VALUES ('x', 'demo', 'active', 'x',"
                    " 'sha256:" + "0" * 64 + "', 'P-x')",
                    # The governance chain only through flow_gov.append (SE-60).
                    "SELECT * FROM flow_gov.chain",
                    "INSERT INTO flow_gov.chain VALUES (99, now(), 'x', '\\x00', '\\x00')",
                    "UPDATE flow_gov.head SET seq = 0",
                    "INSERT INTO flow_gov.anchors VALUES (1, '\\x00', now(), 'k', '\\x00')",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await con.execute(forbidden)
                # A draft of flow-api itself is chained through the function.
                assert (
                    await con.fetchval(
                        "SELECT flow_gov.append('access.simulated', 'folder', '/', 'P-x', '{}')"
                    )
                    > 0
                )

    run(body())


def test_own_templates_are_served_with_the_api_role(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """The gallery of the console lists and removes own templates (ADR 0189)
    with the role of flow-api, not with the owner of the schema."""

    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            local = s.owner.api.control
            assert isinstance(local, LocalControl)  # noqa: S101
            local.export_key = Ed25519PrivateKey.generate()
            await s.owner.apply()
            saved = await s.owner.http.post(
                PREFIX + "/workflows/hello/template",
                json={"title": "Hallo"},
                headers=auth("flow-admin", key="template-1"),
            )
            assert saved.status_code == 201, saved.text  # noqa: PLR2004
            ident = saved.json()["own_template"]
            listed = await s.api.http.get(
                PREFIX + "/start/templates", headers=auth("flow-author", sub="anna")
            )
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            assert [own["own_template"] for own in listed.json()["own"]] == [ident]
            gone = await s.api.http.delete(
                f"{PREFIX}/start/templates/{ident}",
                headers=auth("flow-admin", sub="adm", key="template-2"),
            )
            assert gone.status_code == 200, gone.text  # noqa: PLR2004
            assert await s.owner.env.val("SELECT count(*) FROM flow_api.templates") == 0

    run(body())


def test_figures_and_batch_errors_are_read_with_the_api_role(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The figures of a workflow read the model usage, the error list of a
    batch step reads the batch: both with the role of flow-api."""

    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.owner.apply()
            run_id = await s.owner.start()
            admin = auth("flow-admin", sub="adm")
            figures = await s.api.http.get(PREFIX + "/workflows/hello/figures", headers=admin)
            assert figures.status_code == 200, figures.text  # noqa: PLR2004
            assert "usage" in figures.json()
            # No batch at this step: not found, not a refused read.
            errors = await s.api.http.get(
                f"{PREFIX}/runs/{run_id}/batch-errors", params={"step": "rows"}, headers=admin
            )
            assert errors.status_code == 404, errors.text  # noqa: PLR2004

    run(body())


def test_api_process_is_ready_with_its_own_database_role(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            app = s.api.api.app({"database": database_probe(s.pool)})
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://flow") as http:
                assert (await http.get("/healthz")).json() == {"status": "ok"}
                ready = await http.get("/readyz")
                assert ready.status_code == 200, ready.text
                assert ready.json()["checks"] == {"database": "ok"}

    run(body())


def test_api_process_sends_changes_to_control(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            draft = await s.api.apply(state="draft")
            assert draft["state"] == "draft"
            active = await s.api.apply()
            assert active["state"] == "active"
            assert active["subscriptions"] == {"active": [], "deactivated": []}
            run_id = await s.api.start()
            got = await s.api.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-user"))
            assert got.json()["state"] == "queued"
            cancelled = await s.api.http.post(
                f"{PREFIX}/runs/{run_id}/cancel",
                json={"reason": "test"},
                headers=auth("flow-operator", key=str(uuid.uuid4())),
            )
            assert cancelled.json() == {"run_id": run_id, "state": "cancelled"}, cancelled.text
            again = await s.api.http.post(
                f"{PREFIX}/runs/{run_id}/cancel",
                json={"reason": "test"},
                headers=auth("flow-operator", key=str(uuid.uuid4())),
            )
            assert json.loads(again.text)["code"] == "FLOW-API-CONFLICT"
            registered = await s.api.http.post(
                f"{PREFIX}/providers",
                json={"manifest": manifest(name="other")},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert registered.status_code == 201, registered.text  # noqa: PLR2004
            # Active deployments are written by flow-control only.
            async with s.owner.env.pool.acquire() as con:
                assert (
                    await con.fetchval(
                        "SELECT count(*) FROM flow_api.commands WHERE name = 'activate'"
                    )
                    == 1
                )

    run(body())


def test_a_repeated_command_has_no_second_effect(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.owner.apply()
            interp = s.owner.api.interpreter
            (workflow,) = interp.workflows.values()
            start = start_args(
                interp.run_start(workflow, {"id": "e", "data": {}}, trigger="manual")
            )
            first = await s.control.send("start", start, CID)
            assert await s.control.send("start", start, CID) == first
            assert len(await s.owner.env.layer.runs()) == 1
            with pytest.raises(ApiError) as err:
                await s.control.send("cancel", {"run_id": first["run_id"], "actor": "x"}, CID)
            assert err.value.code == "FLOW-API-IDEMPOTENCY-KEY-REUSED"
            for name, args, cid, code in (
                ("nope", {}, CID, "FLOW-API-INVALID-REQUEST"),
                ("start", start, "short", "FLOW-API-INVALID-REQUEST"),
                ("start", {}, "d" * 64, "FLOW-API-INVALID-REQUEST"),
                ("cancel", {"run_id": 999, "actor": "x"}, "e" * 64, "FLOW-API-NOT-FOUND"),
            ):
                with pytest.raises(ApiError) as err:
                    await s.control.send(name, args, cid)
                assert err.value.code == code, name

    run(body())


def test_only_the_api_service_may_send_commands(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            other = await _client(
                s.stack, s.ca, s.ca.write("x", s.ca.service_ca.issue_service_client("other"))
            )
            resp = await other.post(f"{s.control_url}{COMMANDS}/start", json={})
            assert resp.status_code == 403  # noqa: PLR2004
            worker = await _client(s.stack, s.ca, s.ca.worker("default", "w1"))
            with pytest.raises(httpx.HTTPError):
                await worker.post(f"{s.control_url}{COMMANDS}/start", json={})
            plain = await s.control.http.post(
                f"{s.control_url}{COMMANDS}/start", content=b"[", headers={"Command-Id": CID}
            )
            assert plain.json()["code"] == "FLOW-API-INVALID-REQUEST"

    run(body())


def test_reads_go_on_without_a_leader(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.api.apply()
            run_id = await s.api.start()
            # The leader goes away: nothing listens on its address any more.
            s.api.api.control = RemoteControl(s.control.http, "https://127.0.0.1:9")
            got = await s.api.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-user"))
            assert got.status_code == 200  # noqa: PLR2004
            listed = await s.api.http.get(f"{PREFIX}/workflows", headers=auth("flow-user"))
            assert [w["workflow"] for w in listed.json()["workflows"]] == ["hello"]
            key = str(uuid.uuid4())
            refused = await s.api.http.post(
                f"{PREFIX}/runs", json={"workflow": "hello"}, headers=auth("flow-user", key=key)
            )
            assert refused.status_code == 503  # noqa: PLR2004
            assert refused.json()["code"] == "FLOW-API-CONTROL-UNAVAILABLE"
            # The failed request left no key: the same key works once the leader is back.
            s.api.api.control = s.control
            back = await s.api.http.post(
                f"{PREFIX}/runs", json={"workflow": "hello"}, headers=auth("flow-user", key=key)
            )
            assert back.status_code == 201, back.text  # noqa: PLR2004

    run(body())


def test_api_process_waits_for_the_schema(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            # Schema there, but flow-control has not recorded the environment yet.
            early = asyncio.Event()
            waiting = asyncio.create_task(wait_for_schema(dsn, early))
            await asyncio.sleep(0.1)
            early.set()
            assert await waiting is False
            async with r.env.pool.acquire() as con:
                await claim_installation(con, "dev")
        stop = asyncio.Event()
        assert await wait_for_schema(dsn, stop) is True
        unreachable = "postgresql://nobody:x@127.0.0.1:9/none"
        waiting = asyncio.create_task(wait_for_schema(unreachable, stop))
        await asyncio.sleep(0.1)
        stop.set()
        assert await waiting is False

    run(body())
