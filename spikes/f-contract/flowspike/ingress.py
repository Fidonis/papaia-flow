"""flow-ingress stand-in: sessions, subscriptions (heartbeat + lease renewal), events,
artifacts. Answers a delivery only after the commit (AR-53)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import signal
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from flowspike import common

POOL: asyncpg.Pool | None = None
CONTRACT = "1.0-alpha"


def _pool() -> asyncpg.Pool:
    assert POOL is not None
    return POOL


def _die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


async def _take_fault(conn: asyncpg.Connection, name: str) -> bool:
    row = await conn.fetchrow(
        "UPDATE faults SET remaining = remaining - 1 WHERE name = $1 AND remaining > 0 "
        "RETURNING remaining",
        name,
    )
    return row is not None


async def sessions(request: Request) -> Response:
    instance = request.headers["flow-provider-instance"]
    body = await request.json()
    if CONTRACT not in body.get("contract_versions", []):
        return JSONResponse({"error": "no common contract version"}, status_code=409)
    session = str(uuid.uuid4())
    async with _pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO provider_instances (instance_id, provider, session, last_seen) "
            "VALUES ($1, $2, $3, now()) ON CONFLICT (instance_id) DO UPDATE "
            "SET provider = EXCLUDED.provider, session = EXCLUDED.session, last_seen = now()",
            instance,
            body["provider"],
            session,
        )
    return JSONResponse(
        {
            "session": session,
            "contract_version": CONTRACT,
            "heartbeat_seconds": common.HEARTBEAT_SECONDS,
            "lease_seconds": common.LEASE_SECONDS,
        },
        status_code=201,
    )


def _sub_view(rows: list[asyncpg.Record]) -> list[dict[str, Any]]:
    return [
        {
            "id": r["id"],
            "trigger": r["trigger"],
            "config": json.loads(r["config"]),
            "position": r["position"],
            "epoch": r["lease_epoch"],
            "lease_expires_in": float(r["left"]),
        }
        for r in rows
    ]


async def _heartbeat(conn: asyncpg.Connection, instance: str) -> list[dict[str, Any]]:
    """Record the heartbeat, renew the leases this instance holds, return them."""
    await conn.execute(
        "UPDATE provider_instances SET last_seen = now() WHERE instance_id = $1", instance
    )
    rows = await conn.fetch(
        "UPDATE subscriptions SET lease_expires = now() + make_interval(secs => $2), "
        "disturbed_since = NULL "
        "WHERE lease_instance = $1 AND lease_expires > now() "
        "RETURNING id, trigger, config, position, lease_epoch, "
        "extract(epoch FROM lease_expires - now()) AS left",
        instance,
        float(common.LEASE_SECONDS),
    )
    return _sub_view(rows)


async def _held(conn: asyncpg.Connection, instance: str) -> set[str]:
    rows = await conn.fetch(
        "SELECT id, lease_epoch FROM subscriptions WHERE lease_instance = $1 "
        "AND lease_expires > now()",
        instance,
    )
    return {f"{r['id']}:{r['lease_epoch']}" for r in rows}


async def subscriptions(request: Request) -> Response:
    """Long poll. One call is one heartbeat (GW-58): it is recorded and the
    leases are renewed when the call starts, never when it answers. A call that
    is still waiting when its caller dies must not count as a sign of life (the
    first version renewed at the answer too and delayed disturbed by 12 s)."""
    instance = request.headers["flow-provider-instance"]
    wait = min(int(request.query_params.get("wait", "0")), common.HEARTBEAT_SECONDS)
    known = set(filter(None, request.query_params.get("known", "").split(",")))
    deadline = time.monotonic() + wait
    async with _pool().acquire() as conn:
        await _heartbeat(conn, instance)
        while (await _held(conn, instance)) == known and time.monotonic() < deadline:
            await asyncio.sleep(0.25)
        rows = await conn.fetch(
            "SELECT id, trigger, config, position, lease_epoch, "
            "extract(epoch FROM lease_expires - now()) AS left FROM subscriptions "
            "WHERE lease_instance = $1 AND lease_expires > now()",
            instance,
        )
        return JSONResponse({"subscriptions": _sub_view(rows)})


async def events(request: Request) -> Response:
    instance = request.headers["flow-provider-instance"]
    body = await request.json()
    batch = body["events"]
    if len(batch) > common.MAX_BATCH:
        return JSONResponse({"error": "batch above GW-52"}, status_code=413)
    position = body.get("position")
    if position is not None and len(position) > common.POSITION_MAX:
        return JSONResponse({"error": "position above GW-57"}, status_code=413)
    kill_after_commit = False
    async with _pool().acquire() as conn:
        if await _take_fault(conn, "ingress_kill_before_commit"):
            _die()
        async with conn.transaction():
            sub = await conn.fetchrow(
                "SELECT *, extract(epoch FROM now() - tokens_at) AS dt FROM subscriptions "
                "WHERE id = $1 FOR UPDATE",
                body["subscription"],
            )
            if sub is None:
                return JSONResponse(
                    {"results": [{"id": e.get("id"), "status": "rejected",
                                  "reason": "unknown_subscription"} for e in batch]}
                )
            if sub["lease_instance"] != instance or sub["lease_epoch"] != body["epoch"]:
                return JSONResponse(
                    {"results": [{"id": e.get("id"), "status": "rejected",
                                  "reason": "stale_lease"} for e in batch]}
                )
            cfg = json.loads(sub["config"])
            backlog_limit = int(cfg.get("backlog_limit", common.BACKLOG_LIMIT))
            pending = await conn.fetchval(
                "SELECT count(*) FROM runs WHERE subscription = $1 AND state = 'pending'",
                sub["id"],
            )
            if pending + len(batch) > backlog_limit:
                return JSONResponse(
                    {"error": "backlog full"}, status_code=429, headers={"Retry-After": "2"}
                )
            rate = float(cfg.get("rate_per_s", common.RATE_PER_SECOND))
            burst = float(cfg.get("rate_burst", common.RATE_BURST))
            tokens = min(burst, sub["tokens"] + float(sub["dt"]) * rate)
            if tokens < len(batch):
                retry = max(1, min(60, int((len(batch) - tokens) / rate) + 1))
                return JSONResponse(
                    {"error": "rate above GW-53"}, status_code=429,
                    headers={"Retry-After": str(retry)},
                )
            results = []
            seq = sub["next_seq"]
            for ev in batch:
                if not ev.get("id") or not ev.get("source") or ev.get("specversion") != "1.0":
                    results.append({"id": ev.get("id"), "status": "rejected",
                                    "reason": "invalid_event"})
                    continue
                if len(json.dumps(ev)) > 64 * 1024:
                    results.append({"id": ev["id"], "status": "rejected", "reason": "too_large"})
                    continue
                pk = await conn.fetchval(
                    "INSERT INTO events (subscription, source, event_id, seq, epoch, instance, "
                    "envelope) VALUES ($1, $2, $3, $4, $5, $6, $7) "
                    "ON CONFLICT (source, event_id) DO NOTHING RETURNING pk",
                    sub["id"], ev["source"], ev["id"], seq, body["epoch"], instance,
                    json.dumps(ev),
                )
                if pk is None:
                    results.append({"id": ev["id"], "status": "duplicate"})
                    continue
                await conn.execute(
                    "INSERT INTO runs (event_pk, subscription) VALUES ($1, $2)", pk, sub["id"]
                )
                results.append({"id": ev["id"], "status": "accepted", "sequence": seq})
                seq += 1
            await conn.execute(
                "UPDATE subscriptions SET tokens = $2, tokens_at = now(), next_seq = $3, "
                "position = COALESCE($4, position) WHERE id = $1",
                sub["id"], tokens - len(batch), seq, position,
            )
            kill_after_commit = await _take_fault(conn, "ingress_kill_after_commit")
    if kill_after_commit:
        # Committed, but the provider never sees the answer (AR-53 test).
        _die()
    return JSONResponse({"results": results})


async def upload_artifact(request: Request) -> Response:
    content = await request.body()
    digest = hashlib.sha256(content).hexdigest()
    if digest != request.query_params["sha256"]:
        return JSONResponse({"error": "checksum mismatch"}, status_code=400)
    ref = "art_" + secrets.token_hex(12)
    async with _pool().acquire() as conn:
        await conn.execute(
            "INSERT INTO artifacts (ref, sha256, size, subscription, execution, content) "
            "VALUES ($1, $2, $3, $4, $5, $6)",
            ref, digest, len(content), request.query_params.get("subscription"),
            request.query_params.get("execution"), content,
        )
    return JSONResponse({"ref": ref, "sha256": digest, "size": len(content)}, status_code=201)


async def fetch_artifact(request: Request) -> Response:
    ref = request.path_params["ref"]
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return JSONResponse({"error": "missing token"}, status_code=401)
    status, reason = common.verify_artifact_token(auth[7:], ref)
    if status != 200:  # noqa: PLR2004
        return JSONResponse({"error": reason}, status_code=status)
    async with _pool().acquire() as conn:
        content = await conn.fetchval("SELECT content FROM artifacts WHERE ref = $1", ref)
    if content is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return Response(content, media_type="application/octet-stream")


@asynccontextmanager
async def lifespan(_app: Starlette):  # type: ignore[no-untyped-def]
    global POOL  # noqa: PLW0603
    POOL = await asyncpg.create_pool(common.DB_DSN, min_size=2, max_size=20)
    yield
    await POOL.close()


app = Starlette(
    routes=[
        Route("/provider/v1/sessions", sessions, methods=["POST"]),
        Route("/provider/v1/subscriptions", subscriptions, methods=["GET"]),
        Route("/provider/v1/events", events, methods=["POST"]),
        Route("/provider/v1/artifacts", upload_artifact, methods=["POST"]),
        Route("/provider/v1/artifacts/{ref}", fetch_artifact, methods=["GET"]),
    ],
    lifespan=lifespan,
)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=common.INGRESS_PORT, log_level="warning")
