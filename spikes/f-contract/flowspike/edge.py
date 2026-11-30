"""flow-edge stand-in for the back channel (AR-61, OP-103). No database access:
flow-control pushes jobs in and collects results and lost leases
(ENTSCHEIDUNGEN B2). State is in memory; a restart of flow-edge is covered by
flow-control re-pushing jobs it has not seen a result for (not exercised)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from flowspike import common

JOBS: dict[str, dict[str, Any]] = {}  # id -> job with "picked_by", "lease_until"
UPDATES: list[dict[str, Any]] = []


def _expire() -> None:
    now = time.monotonic()
    for job_id, job in list(JOBS.items()):
        if job.get("picked_by") and job["lease_until"] < now:
            del JOBS[job_id]
            UPDATES.append({"kind": "lease_lost", "id": job_id})


async def put_job(request: Request) -> Response:
    job = await request.json()
    JOBS[job["id"]] = job
    return JSONResponse({"ok": True})


async def updates(_request: Request) -> Response:
    _expire()
    out = list(UPDATES)
    UPDATES.clear()
    return JSONResponse({"updates": out})


async def pick_up(request: Request) -> Response:
    instance = request.headers["flow-provider-instance"]
    provider = request.query_params.get("provider", "")
    maximum = min(int(request.query_params.get("max", "1")), 10)
    wait = min(int(request.query_params.get("wait", "0")), 30)
    deadline = time.monotonic() + wait
    while True:
        _expire()
        free = [j for j in JOBS.values() if not j.get("picked_by") and j["provider"] == provider]
        if free or time.monotonic() >= deadline:
            picked = []
            for job in free[:maximum]:
                job["picked_by"] = instance
                job["lease_until"] = time.monotonic() + common.BACKCHANNEL_LEASE_SECONDS
                picked.append({
                    k: job[k]
                    for k in ("id", "action", "execution", "idempotency_key", "deadline", "input")
                } | {"lease_expires_in": common.BACKCHANNEL_LEASE_SECONDS})
            return JSONResponse({"jobs": picked})
        await asyncio.sleep(0.2)


async def result(request: Request) -> Response:
    job_id = request.path_params["id"]
    instance = request.headers["flow-provider-instance"]
    job = JOBS.get(job_id)
    if job is None or job.get("picked_by") != instance or job["lease_until"] < time.monotonic():
        return JSONResponse({"error": "lease lost"}, status_code=409)
    del JOBS[job_id]
    UPDATES.append({"kind": "result", "id": job_id, "result": await request.json()})
    return JSONResponse({"ok": True})


app = Starlette(
    routes=[
        Route("/internal/jobs", put_job, methods=["PUT"]),
        Route("/internal/updates", updates, methods=["GET"]),
        Route("/provider/v1/actions", pick_up, methods=["GET"]),
        Route("/provider/v1/actions/{id}/result", result, methods=["POST"]),
    ]
)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=common.EDGE_PORT, log_level="warning")
