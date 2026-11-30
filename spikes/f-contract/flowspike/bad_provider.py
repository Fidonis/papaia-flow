"""Reference provider with one built-in contract violation, chosen by
SPIKE_F_VIOLATION (see conformance.EXPECTED). Otherwise it behaves like the
sql provider, whose handlers it reuses."""

from __future__ import annotations

import base64
import copy
import json
import os
import uuid
from datetime import UTC, datetime, timedelta

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from flowspike import common, sql_provider

VIOLATION = os.environ.get("SPIKE_F_VIOLATION", "")


async def manifest(_r: Request) -> Response:
    m = copy.deepcopy(sql_provider.MANIFEST)
    if VIOLATION == "missing_license":
        del m["metadata"]["license"]
    if VIOLATION == "bad_retry_class":
        m["spec"]["actions"][1]["retry"] = "sometimes"
    return JSONResponse(m)


async def check(request: Request) -> Response:
    if VIOLATION == "check_always_ok":
        return JSONResponse({"ok": True})
    if VIOLATION == "secret_echo":
        body = await request.json()
        resp = await sql_provider.check(request)
        data = json.loads(bytes(resp.body))
        if not data["ok"]:
            data["message"] = f"cannot connect to {body['connection']['dsn']}"
        return JSONResponse(data)
    return await sql_provider.check(request)


async def action(request: Request) -> Response:
    body = await request.json()
    if VIOLATION == "key_ignored":
        body["idempotency_key"] = str(uuid.uuid4())
    if VIOLATION == "deadline_ignored":
        body["deadline"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    name = request.path_params["name"]
    execution = body["execution"]
    sql_provider.EXECUTIONS[execution] = {"status": "running"}
    result = await sql_provider._run(execution, name, body)  # noqa: SLF001
    sql_provider.EXECUTIONS[execution].update(result)
    if VIOLATION == "unknown_error_class" and result.get("error"):
        result["error"] = "database_error"
    return JSONResponse(result)


async def cancel(request: Request) -> Response:
    if VIOLATION == "cancel_ignored":
        return JSONResponse({"status": "running"})
    return await sql_provider.cancel(request)


async def poll(request: Request) -> Response:
    if VIOLATION not in ("unstable_ids", "page_limit_ignored"):
        return await sql_provider.poll(request)
    body = await request.json()
    table = body["config"]["table"]
    after = sql_provider.decode_position(body.get("position"))
    limit = int(body.get("max_events", common.POLL_PAGE))
    if VIOLATION == "page_limit_ignored":
        limit += 100
    async with sql_provider._pool().acquire() as conn:  # noqa: SLF001
        rows = await conn.fetch(
            f"SELECT id FROM {table} WHERE id > $1 ORDER BY id LIMIT $2",  # noqa: S608
            after, limit,
        )
    suffix = uuid.uuid4().hex[:6] if VIOLATION == "unstable_ids" else ""
    events = [{"specversion": "1.0", "id": f"{table}:{r['id']}{suffix}",
               "source": "urn:flow:provider:sql-bad", "type": "x.sql.row.v1",
               "data": {"id": r["id"]}} for r in rows]
    last = rows[-1]["id"] if rows else after
    position = base64.urlsafe_b64encode(json.dumps({"after": last}).encode()).decode()
    if VIOLATION == "page_limit_ignored":
        position += "=" * 5000  # oversized marker as well
    return JSONResponse({"events": events, "position": position, "more": True})


app = Starlette(
    routes=[
        Route("/v1/manifest", manifest, methods=["GET"]),
        Route("/v1/health", sql_provider.health, methods=["GET"]),
        Route("/v1/connections:check", check, methods=["POST"]),
        Route("/v1/actions/{name}", action, methods=["POST"]),
        Route("/v1/executions/{id}", sql_provider.get_execution, methods=["GET"]),
        Route("/v1/executions/{id}:cancel", cancel, methods=["POST"]),
        Route("/v1/triggers/{name}:poll", poll, methods=["POST"]),
    ],
    lifespan=sql_provider.lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=common.BAD_PROVIDER_PORT, log_level="warning")
