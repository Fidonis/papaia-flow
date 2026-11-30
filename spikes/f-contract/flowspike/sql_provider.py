"""Provider `sql` (spike): actions `query` and `execute` with idempotency key,
deadline, cancel and error classes (AR-57); trigger `new_rows` by pull with an
opaque position marker (AR-54). Stateless apart from running executions: the
idempotency record is written in the target database in the same transaction as
the effect.

Spike-only switch: input field `_spike_fault: die_after_commit` makes the
process SIGKILL itself after the commit and before the answer.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import signal
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import asyncpg
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from flowspike import common

POOL: asyncpg.Pool | None = None
EXECUTIONS: dict[str, dict[str, Any]] = {}

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1",
    "kind": "Provider",
    "metadata": {"name": "sql", "vendor": "fidonis", "version": "0.0.1-spike",
                 "license": "MIT", "contract": "1.0-alpha"},
    "spec": {
        "triggers": [{"name": "new_rows", "version": 1, "delivery": "pull",
                      "guarantee": "at_least_once", "replay": "source",
                      "instances": "multiple"}],
        "actions": [
            {"name": "query", "version": 1, "effect": "read", "retry": "safe", "timeout": "30s",
             "errors": ["retryable", "invalid_input", "auth", "forbidden", "not_found",
                        "permanent"]},
            {"name": "execute", "version": 1, "effect": "write", "retry": "idempotent",
             "timeout": "30s",
             "errors": ["retryable", "invalid_input", "auth", "forbidden", "not_found",
                        "conflict", "permanent", "unknown_outcome"]},
        ],
    },
}


def _pool() -> asyncpg.Pool:
    assert POOL is not None
    return POOL


def classify(exc: BaseException) -> str:
    """Map database errors to the contract's error classes (AR-57)."""
    mapping: list[tuple[type[BaseException], str]] = [
        (asyncpg.UniqueViolationError, "conflict"),
        (asyncpg.UndefinedTableError, "not_found"),
        (asyncpg.PostgresSyntaxError, "invalid_input"),
        (asyncpg.InvalidPasswordError, "auth"),
        (asyncpg.InsufficientPrivilegeError, "forbidden"),
        (asyncpg.SerializationError, "retryable"),
        (asyncpg.DeadlockDetectedError, "retryable"),
        (asyncpg.QueryCanceledError, "retryable"),
        (asyncpg.DataError, "invalid_input"),
    ]
    for cls, name in mapping:
        if isinstance(exc, cls):
            return name
    if isinstance(exc, (ConnectionError, asyncpg.ConnectionDoesNotExistError)):
        return "unknown_outcome"
    return "permanent"


async def manifest(_r: Request) -> Response:
    return JSONResponse(MANIFEST)


async def health(_r: Request) -> Response:
    digest = hashlib.sha256(json.dumps(MANIFEST["spec"], sort_keys=True).encode()).hexdigest()
    return JSONResponse({"status": "ok", "capability_hash": f"sha256:{digest}"})


async def check(request: Request) -> Response:
    body = await request.json()
    dsn = body["connection"].get("dsn", common.TARGET_DSN)
    try:
        conn = await asyncpg.connect(dsn, timeout=5)
        await conn.close()
    except Exception as exc:  # noqa: BLE001 - every failure is a check result
        return JSONResponse({"ok": False, "error": classify(exc)})
    return JSONResponse({"ok": True})


async def _run(execution: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
    deadline = datetime.fromisoformat(body["deadline"])
    remaining = (deadline - datetime.now(UTC)).total_seconds()
    if remaining <= 0:
        return {"status": "failed", "error": "retryable", "message": "deadline passed"}
    inp = body["input"]
    if not isinstance(inp.get("sql"), str):
        return {"status": "failed", "error": "invalid_input", "message": "sql missing"}
    key = body["idempotency_key"]
    async with _pool().acquire() as conn:
        EXECUTIONS[execution]["pid"] = conn.get_server_pid()
        await conn.execute(f"SET statement_timeout = {int(remaining * 1000)}")
        try:
            if name == "query":
                async with conn.transaction(readonly=True):
                    rows = await conn.fetch(inp["sql"], *inp.get("params", []))
                return {"status": "succeeded", "output": {"rows": [dict(r) for r in rows]}}
            async with conn.transaction():
                stored = await conn.fetchval(
                    "SELECT response FROM flow_idempotency WHERE key = $1", key
                )
                if stored is not None:
                    return dict(json.loads(stored))
                status = await conn.execute(inp["sql"], *inp.get("params", []))
                response = {"status": "succeeded", "output": {"command": status}}
                await conn.execute(
                    "INSERT INTO flow_idempotency (key, response) VALUES ($1, $2)",
                    key, json.dumps(response),
                )
            if inp.get("_spike_fault") == "die_after_commit":
                os.kill(os.getpid(), signal.SIGKILL)
            return response
        except asyncpg.QueryCanceledError as exc:
            if EXECUTIONS[execution].get("cancelled"):
                return {"status": "cancelled"}
            return {"status": "failed", "error": classify(exc), "message": "deadline"}
        except Exception as exc:  # noqa: BLE001 - mapped to an error class
            return {"status": "failed", "error": classify(exc), "message": type(exc).__name__}
        finally:
            await conn.execute("RESET statement_timeout")


async def action(request: Request) -> Response:
    name = request.path_params["name"]
    if name not in ("query", "execute"):
        return JSONResponse({"status": "failed", "error": "not_found"}, status_code=404)
    body = await request.json()
    execution = body["execution"]
    EXECUTIONS[execution] = {"status": "running"}
    task = asyncio.create_task(_run(execution, name, body))
    EXECUTIONS[execution]["task"] = task
    result = await task
    EXECUTIONS[execution].update(result)
    return JSONResponse(result)


async def get_execution(request: Request) -> Response:
    ex = EXECUTIONS.get(request.path_params["id"])
    if ex is None:
        return JSONResponse({"error": "unknown"}, status_code=404)
    return JSONResponse({k: v for k, v in ex.items() if k in ("status", "output", "error")})


async def cancel(request: Request) -> Response:
    ex = EXECUTIONS.get(request.path_params["id"])
    if ex is None:
        return JSONResponse({"error": "unknown"}, status_code=404)
    ex["cancelled"] = True
    if ex.get("status") == "running" and ex.get("pid"):
        async with _pool().acquire() as conn:
            await conn.execute("SELECT pg_cancel_backend($1)", ex["pid"])
    return JSONResponse({"status": "running" if ex.get("status") == "running" else ex["status"]})


def encode_position(last_id: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"after": last_id}).encode()).decode()


def decode_position(position: str | None) -> int:
    if not position:
        return 0
    return int(json.loads(base64.urlsafe_b64decode(position))["after"])


async def poll(request: Request) -> Response:
    body = await request.json()
    table = body["config"].get("table", "items")
    if not table.isidentifier():
        return JSONResponse({"error": "invalid_input"}, status_code=400)
    limit = min(int(body.get("max_events", common.POLL_PAGE)), common.POLL_PAGE)
    after = decode_position(body.get("position"))
    async with _pool().acquire() as conn:
        rows = await conn.fetch(
            f"SELECT id, val, version FROM {table} WHERE id > $1 ORDER BY id LIMIT $2",  # noqa: S608
            after, limit + 1,
        )
    more = len(rows) > limit
    rows = rows[:limit]
    events = [
        {"specversion": "1.0", "id": f"{table}:{r['id']}:v{r['version']}",
         "source": f"urn:flow:provider:sql:{table}", "type": "x.sql.row.v1",
         "datacontenttype": "application/json",
         "data": {"id": r["id"], "val": r["val"]}}
        for r in rows
    ]
    new_after = rows[-1]["id"] if rows else after
    return JSONResponse({"events": events, "position": encode_position(new_after), "more": more})


@asynccontextmanager
async def lifespan(_app: Starlette):  # type: ignore[no-untyped-def]
    global POOL  # noqa: PLW0603
    POOL = await asyncpg.create_pool(common.TARGET_DSN, min_size=2, max_size=20)
    yield
    await POOL.close()


app = Starlette(
    routes=[
        Route("/v1/manifest", manifest, methods=["GET"]),
        Route("/v1/health", health, methods=["GET"]),
        Route("/v1/connections:check", check, methods=["POST"]),
        Route("/v1/actions/{name}", action, methods=["POST"]),
        Route("/v1/executions/{id}", get_execution, methods=["GET"]),
        Route("/v1/executions/{id}:cancel", cancel, methods=["POST"]),
        Route("/v1/triggers/{name}:poll", poll, methods=["POST"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    port = int(os.environ.get("SPIKE_F_PORT", common.SQL_PROVIDER_PORT))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
