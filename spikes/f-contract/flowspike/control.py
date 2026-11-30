"""flow-control stand-in: registry lease assignment (OP-06), disturbed detection
(GW-58), poll scheduling (it plans, workers fetch, OP-13), action dispatch with
retry classes (AR-57, AR-61) and a run consumer that stands in for the engine.

flow-control never calls a provider. For the back channel it connects out to
flow-edge (ENTSCHEIDUNGEN B2)."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from flowspike import common

POOL: asyncpg.Pool | None = None
TASKS: list[asyncio.Task[None]] = []


def _pool() -> asyncpg.Pool:
    assert POOL is not None
    return POOL


async def _decide_unknown(conn: asyncpg.Connection, job_id: str, why: str) -> None:
    """Unclear outcome: retry only what is safe to retry (ADR 0006)."""
    job = await conn.fetchrow("SELECT retry FROM action_jobs WHERE id = $1", job_id)
    if job["retry"] == "at_most_once":
        state = "needs_review"
    else:
        state = "pending"
    await conn.execute(
        "UPDATE action_jobs SET state = $2, lease_owner = NULL, lease_expires = NULL, "
        "history = history || $3::jsonb WHERE id = $1",
        job_id, state, json.dumps([{"event": why, "next": state}]),
    )


async def lease_loop() -> None:
    while True:
        try:
            async with _pool().acquire() as conn, conn.transaction():
                # Stream subscriptions: reassign expired leases to a live instance.
                rows = await conn.fetch(
                    "SELECT s.id, s.provider, s.lease_instance FROM subscriptions s "
                    "WHERE s.delivery = 'stream' AND (s.lease_expires IS NULL "
                    "OR s.lease_expires < now()) FOR UPDATE SKIP LOCKED"
                )
                for row in rows:
                    target = await conn.fetchval(
                        "SELECT instance_id FROM provider_instances WHERE provider = $1 "
                        "AND last_seen > now() - make_interval(secs => $2) "
                        "ORDER BY last_seen DESC LIMIT 1",
                        row["provider"], float(common.LEASE_SECONDS),
                    )
                    if target is None:
                        continue
                    epoch = await conn.fetchval(
                        "UPDATE subscriptions SET lease_instance = $2, "
                        "lease_epoch = lease_epoch + 1, "
                        "lease_expires = now() + make_interval(secs => $3), "
                        "disturbed_since = NULL WHERE id = $1 RETURNING lease_epoch",
                        row["id"], target, float(common.LEASE_SECONDS),
                    )
                    await conn.execute(
                        "INSERT INTO lease_log (subscription, instance, epoch) VALUES ($1,$2,$3)",
                        row["id"], target, epoch,
                    )
                # GW-58: no heartbeat of any holder for 3 intervals -> disturbed.
                await conn.execute(
                    "UPDATE subscriptions s SET disturbed_since = now() "
                    "WHERE s.delivery = 'stream' AND s.disturbed_since IS NULL "
                    "AND NOT EXISTS (SELECT 1 FROM provider_instances i "
                    "  WHERE i.instance_id = s.lease_instance "
                    "  AND i.last_seen > now() - make_interval(secs => $1))",
                    float(common.HEARTBEAT_SECONDS * common.DISTURBED_AFTER_MISSES),
                )
                # Pull subscriptions: plan a poll job; the job's epoch fences the worker.
                due = await conn.fetch(
                    "SELECT id FROM subscriptions s WHERE delivery = 'pull' AND next_poll <= now() "
                    "AND NOT EXISTS (SELECT 1 FROM poll_jobs j WHERE j.subscription = s.id "
                    "AND j.state IN ('pending', 'leased')) FOR UPDATE SKIP LOCKED"
                )
                for row in due:
                    epoch = await conn.fetchval(
                        "UPDATE subscriptions SET lease_instance = 'fetch', "
                        "lease_epoch = lease_epoch + 1 WHERE id = $1 RETURNING lease_epoch",
                        row["id"],
                    )
                    await conn.execute(
                        "INSERT INTO poll_jobs (subscription, epoch) VALUES ($1, $2)",
                        row["id"], epoch,
                    )
                # Poll jobs whose worker vanished: fail them; the next plan re-fences.
                await conn.execute(
                    "UPDATE poll_jobs SET state = 'expired' WHERE state = 'leased' "
                    "AND lease_expires < now()"
                )
                # Direct action jobs whose worker vanished: outcome unknown.
                lost = await conn.fetch(
                    "SELECT id FROM action_jobs WHERE mode = 'direct' AND state = 'leased' "
                    "AND lease_expires < now() FOR UPDATE SKIP LOCKED"
                )
                for row in lost:
                    await _decide_unknown(conn, row["id"], "worker_lease_lost")
        except (OSError, asyncpg.PostgresError) as exc:
            print("lease_loop:", exc, flush=True)
        await asyncio.sleep(0.5)


async def consumer_loop() -> None:
    """Engine stand-in: completes pending runs at the rate in settings."""
    while True:
        async with _pool().acquire() as conn:
            rate = await conn.fetchval("SELECT value FROM settings WHERE name = 'consumer_rate'")
            limit = 100000 if rate is None else int(float(rate) / 4)
            if limit > 0:
                await conn.execute(
                    "UPDATE runs SET state = 'done' WHERE pk IN (SELECT pk FROM runs "
                    "WHERE state = 'pending' ORDER BY pk LIMIT $1 FOR UPDATE SKIP LOCKED)",
                    limit,
                )
        await asyncio.sleep(0.25)


async def backchannel_loop() -> None:
    async with httpx.AsyncClient(base_url=common.EDGE, timeout=5) as edge:
        while True:
            try:
                async with _pool().acquire() as conn:
                    jobs = await conn.fetch(
                        "SELECT * FROM action_jobs WHERE mode = 'backchannel' "
                        "AND state = 'pending'"
                    )
                    for job in jobs:
                        payload = {
                            "id": job["id"], "action": job["action"],
                            "execution": job["execution"],
                            "idempotency_key": job["idempotency_key"],
                            "deadline": "2099-01-01T00:00:00Z",
                            "input": json.loads(job["input"]),
                            "provider": job["provider"], "retry": job["retry"],
                        }
                        resp = await edge.put("/internal/jobs", json=payload)
                        resp.raise_for_status()
                        await conn.execute(
                            "UPDATE action_jobs SET state = 'at_edge', attempts = attempts + 1 "
                            "WHERE id = $1", job["id"],
                        )
                    updates = (await edge.get("/internal/updates")).json()["updates"]
                    for up in updates:
                        if up["kind"] == "result":
                            await conn.execute(
                                "UPDATE action_jobs SET state = $2, result = $3 WHERE id = $1",
                                up["id"], up["result"]["status"], json.dumps(up["result"]),
                            )
                        elif up["kind"] == "lease_lost":
                            await _decide_unknown(conn, up["id"], "edge_lease_lost")
            except (httpx.HTTPError, OSError) as exc:
                print("backchannel_loop:", exc, flush=True)
            await asyncio.sleep(0.5)


async def claim_poll(request: Request) -> Response:
    worker = (await request.json())["worker"]
    async with _pool().acquire() as conn, conn.transaction():
        job = await conn.fetchrow(
            "UPDATE poll_jobs SET state = 'leased', worker = $1, "
            "lease_expires = now() + make_interval(secs => $2) WHERE id = ("
            "SELECT id FROM poll_jobs WHERE state = 'pending' ORDER BY id LIMIT 1 "
            "FOR UPDATE SKIP LOCKED) RETURNING *",
            worker, float(common.WORKER_JOB_LEASE_SECONDS),
        )
        if job is None:
            return Response(status_code=204)
        sub = await conn.fetchrow("SELECT * FROM subscriptions WHERE id = $1", job["subscription"])
    return JSONResponse({
        "job": job["id"], "subscription": sub["id"], "epoch": job["epoch"],
        "trigger": sub["trigger"], "config": json.loads(sub["config"]),
        "position": sub["position"],
    })


async def complete_poll(request: Request) -> Response:
    job_id = int(request.path_params["id"])
    async with _pool().acquire() as conn:
        await conn.execute(
            "WITH j AS (UPDATE poll_jobs SET state = 'done' WHERE id = $1 AND state = 'leased' "
            "RETURNING subscription) UPDATE subscriptions s SET next_poll = now() + "
            "make_interval(secs => COALESCE((s.config->>'poll_interval')::float, $2)) "
            "FROM j WHERE s.id = j.subscription",
            job_id, float(common.POLL_INTERVAL_SECONDS),
        )
    return JSONResponse({"ok": True})


async def claim_action(request: Request) -> Response:
    worker = (await request.json())["worker"]
    async with _pool().acquire() as conn:
        job = await conn.fetchrow(
            "UPDATE action_jobs SET state = 'leased', lease_owner = $1, attempts = attempts + 1, "
            "lease_expires = now() + make_interval(secs => $2) WHERE id = ("
            "SELECT id FROM action_jobs WHERE mode = 'direct' AND state = 'pending' "
            "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *",
            worker, float(common.WORKER_JOB_LEASE_SECONDS),
        )
    if job is None:
        return Response(status_code=204)
    return JSONResponse({
        "id": job["id"], "action": job["action"], "provider": job["provider"],
        "retry": job["retry"], "execution": job["execution"],
        "idempotency_key": job["idempotency_key"], "input": json.loads(job["input"]),
    })


async def report_action(request: Request) -> Response:
    job_id = request.path_params["id"]
    body: dict[str, Any] = await request.json()
    async with _pool().acquire() as conn:
        if body.get("outcome") == "unknown":
            await _decide_unknown(conn, job_id, "worker_no_answer")
        else:
            result = body["result"]
            state = result["status"]
            if result.get("error") == "unknown_outcome":
                state = "needs_review"
            elif result.get("error") in ("retryable", "rate_limited"):
                state = "pending"
            await conn.execute(
                "UPDATE action_jobs SET state = $2, result = $3, lease_owner = NULL, "
                "history = history || $4::jsonb WHERE id = $1",
                job_id, state, json.dumps(result),
                json.dumps([{"event": "result", "next": state}]),
            )
    return JSONResponse({"ok": True})


async def enqueue_action(request: Request) -> Response:
    body = await request.json()
    job_id = body.get("id") or str(uuid.uuid4())
    async with _pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO action_jobs (id, provider, action, retry, mode, execution, "
            "idempotency_key, input) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
            job_id, body["provider"], body["action"], body["retry"], body["mode"],
            body.get("execution", job_id), body.get("idempotency_key", job_id),
            json.dumps(body["input"]),
        )
    return JSONResponse({"id": job_id}, status_code=201)


@asynccontextmanager
async def lifespan(_app: Starlette):  # type: ignore[no-untyped-def]
    global POOL  # noqa: PLW0603
    POOL = await asyncpg.create_pool(common.DB_DSN, min_size=2, max_size=10)
    TASKS.extend(
        asyncio.create_task(c()) for c in (lease_loop, consumer_loop, backchannel_loop)
    )
    yield
    for t in TASKS:
        t.cancel()
    await POOL.close()


app = Starlette(
    routes=[
        Route("/worker/v1/poll/claim", claim_poll, methods=["POST"]),
        Route("/worker/v1/poll/{id}/complete", complete_poll, methods=["POST"]),
        Route("/worker/v1/actions/claim", claim_action, methods=["POST"]),
        Route("/worker/v1/actions/{id}/report", report_action, methods=["POST"]),
        Route("/internal/actions", enqueue_action, methods=["POST"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=common.CONTROL_PORT, log_level="warning")
