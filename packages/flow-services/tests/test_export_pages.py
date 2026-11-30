"""A9 end to end over the provider contract (ADR 0078, ADR 0080; AR-62, GW-02).

The step ``fetch`` runs at the shipped provider (``sql`` ``query``, ``docs``
``csv_read``) with ``export: true``. The provider uploads the rows as
JSON-lines pages to the Flow side of the contract (``POST
/provider/v1/artifacts`` on PostgreSQL), bound to the call's execution, and
answers the page references. ``batch@1`` reads exactly that answer: every row
reaches the body once.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import asyncpg
import httpx
from api_support import ApiRig, api_rig
from contract_support import KEY
from engine_support import dsn, run  # noqa: F401 - fixture
from test_batches import BAD, PAGED, Target, finish, start_with

from papaia_flow_contract import spec
from papaia_flow_contract.actions import PgActions, execution_id
from papaia_flow_contract.app import create_app as flow_side
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import build_call
from papaia_flow_providers import docs, sql
from papaia_flow_sdk import FlowClient
from papaia_flow_services.batches import Batches

PAGE_BYTES = 120  # a few rows per page, so that the batch reads many pages


def _workflow(step: str) -> str:
    return PAGED.replace("      type: crm/export@1\n      input: {}\n", step)


SQL_STEP = """\
      type: sql/query@1
      input:
        statement: "SELECT id FROM export_rows WHERE id < :n ORDER BY id"
        params: {n: 45}
        export: true
"""
CSV = "id,name\n" + "".join(f"{i},row {i}\n" for i in range(30))
DOCS_STEP = f"""\
      type: docs/csv_read@1
      input:
        text: {json.dumps(CSV)}
        export: true
"""


async def _flow_client(r: ApiRig, manifest: dict[str, Any]) -> FlowClient:
    """The provider's client of the Flow side, on the database of the test."""
    ingress = PgIngress(r.env.pool, KEY)
    http = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=flow_side(ingress)), base_url="http://flow-ingress"
    )
    name = manifest["metadata"]["name"]
    return FlowClient(http, name, f"{name}-1", spec.manifest_digest(manifest))


async def _call_provider(
    app: Any, call: Any, execution: str, connection: dict[str, Any]
) -> dict[str, Any]:
    """The call envelope of the worker (AR-57) over HTTP to the provider."""
    key = str(uuid.uuid4())
    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)
    envelope = {
        "idempotency_key": key,
        "execution_id": execution,
        "deadline": deadline.isoformat(),
        "input": call.config["input"],
        "connection": connection,
    }
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
        r = await http.post(
            f"/v1/actions/{call.type.split('/')[1].split('@')[0]}",
            json=envelope,
            headers={"Idempotency-Key": key},
        )
    answer: dict[str, Any] = r.json()
    return answer


async def _a9(
    r: ApiRig,
    make_app: Callable[[FlowClient], Any],
    manifest: dict[str, Any],
    step: str,
    connection: dict[str, Any],
) -> tuple[int, Target, dict[str, Any], Any]:
    await r.registry.register(_crm(), endpoint="https://127.0.0.1:9")
    await r.apply(_workflow(step))
    run_id = await start_with(r, "mass", {})
    (claim,) = await r.env.layer.claim("w", 5)
    assert claim.step_id == "fetch"
    view = await r.env.layer.run(run_id)
    workflow = await r.api.interpreter.workflow(view.deployment_digest)
    assert claim.plan is not None
    call = build_call(workflow, run_id, claim.plan, claim.idempotency_key, claim.attempt)
    app = make_app(await _flow_client(r, manifest))
    await r.env.layer.mark(claim)
    execution = execution_id(run_id, "fetch", claim.attempt)
    # As flow-control does at the claim: the step goes to this provider (ADR 0080).
    provider = manifest["metadata"]["name"]
    await PgActions(r.env.pool).grant_execution(provider, execution, claim.deadline)
    answer = await _call_provider(app, call, execution, connection)
    assert answer["status"] == "succeeded", answer
    await r.env.layer.report(claim, Outcome.OK, answer["output"])
    target = Target()
    batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
    finished = await finish(r, batches, target, run_id)
    return run_id, target, answer["output"], finished


def _crm() -> dict[str, Any]:
    from test_batches import crm_manifest  # noqa: PLC0415

    return crm_manifest()


def _connection() -> dict[str, Any]:
    parts = urlsplit(os.environ["FLOW_TEST_DSN"])
    return {
        "config": {
            "host": parts.hostname,
            "port": parts.port or 5432,
            "database": parts.path.lstrip("/"),
            "user": parts.username,
            "tables": ["export_rows"],
            "tls": "disable",
        },
        "secrets": {"password": parts.password or ""},
    }


async def _pages_in_db(r: ApiRig, output: dict[str, Any], execution: str) -> None:
    for page in output["pages"]:
        row = await r.env.pool.fetchrow(
            "SELECT provider, execution, size, media_type FROM flow_providers.artifacts"
            " WHERE ref = $1",
            page["ref"],
        )
        assert row is not None
        assert row["execution"] == execution
        assert row["media_type"] == "application/x-ndjson" == page["media_type"]
        assert row["size"] == page["size"] <= PAGE_BYTES


def test_sql_export_pages_feed_the_batch(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        con = await asyncpg.connect(dsn)
        try:
            await con.execute(
                "DROP TABLE IF EXISTS export_rows;"
                " CREATE TABLE export_rows AS SELECT generate_series(0, 99) AS id"
            )
        finally:
            await con.close()
        async with api_rig(dsn, shipped=("sql",)) as r:
            run_id, target, output, view = await _a9(
                r,
                lambda flow: sql.create_app(artifacts=flow, page_max_bytes=PAGE_BYTES),
                sql.MANIFEST,
                SQL_STEP,
                _connection(),
            )
            assert output["row_count"] == 45 and not output["truncated"]
            assert len(output["pages"]) > 3 and "rows" not in output
            await _pages_in_db(r, output, f"{run_id}:fetch:1")
            assert view.state == "succeeded", view.output
            assert set(target.accepted) == set(range(45)) - BAD
            assert all(n == 1 for n in target.accepted.values())

    run(body())


def test_docs_csv_export_pages_feed_the_batch(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("docs",)) as r:
            run_id, target, output, view = await _a9(
                r,
                lambda flow: docs.create_app(artifacts=flow, page_max_bytes=PAGE_BYTES),
                docs.MANIFEST,
                DOCS_STEP,
                {},
            )
            assert output["row_count"] == 30 and output["columns"] == ["id", "name"]
            await _pages_in_db(r, output, f"{run_id}:fetch:1")
            assert view.state == "succeeded", view.output
            assert {str(k) for k in target.accepted} == {str(i) for i in range(30)}

    run(body())
