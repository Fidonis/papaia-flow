"""flow-control stand-in for spike (h).

Owns the database. Accepts events (ingress stand-in), hands out steps to
workers over HTTP (workers have no database access), keeps leases with
heartbeats and fencing tokens (GW-20: lease 30 s, heartbeat 10 s), holds the
subject tokens of `caller` sections in an UNLOGGED table and issues exchanged
tokens of at most 300 s (P-01) per step.

Freeze handling (OP-92, OP-93): a 1 s ticker measures its own wake-up gap on
the monotonic clock. A gap above FREEZE_DETECT seconds is a freeze: all
running leases are extended by the gap *before* any lease is expired, and
the gap is written to `freeze_log` and exposed as `flow_freeze_seconds`.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from typing import Any

import asyncpg
from aiohttp import web

LEASE = 30.0
EXCHANGED_TOKEN_TTL = 300.0
TICK = 1.0
FREEZE_DETECT = float(os.environ.get("FREEZE_DETECT", "3"))
# A caller section has this many steps; each needs its own exchanged token.
CALLER_STEPS = int(os.environ.get("CALLER_STEPS", "3"))
DSN = os.environ["FLOW_DSN"]

SCHEMA = """
create table if not exists events(id text primary key, received_at double precision not null);
create table if not exists runs(
  id bigserial primary key, event_id text not null unique, kind text not null,
  state text not null default 'pending', reason text, created_at double precision not null,
  finished_at double precision);
create table if not exists jobs(
  id bigserial primary key, run_id bigint not null, kind text not null,
  step int not null default 1, state text not null default 'ready', fencing bigint not null default 0,
  attempts int not null default 0, lease_expires double precision, worker text,
  started_at double precision);
create index if not exists jobs_ready on jobs(id) where state = 'ready';
create unlogged table if not exists session_tokens(
  run_id bigint primary key, subject_token text not null, subject_exp double precision not null);
create table if not exists freeze_log(
  id bigserial primary key, detected_at double precision not null, gap_seconds double precision not null,
  leases_extended int not null);
"""


class Control:
    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None
        self.last_freeze = 0.0
        self.total_freeze = 0.0

    @property
    def db(self) -> asyncpg.Pool:
        assert self.pool is not None
        return self.pool

    async def start(self, _app: web.Application) -> None:
        for _ in range(120):
            try:
                self.pool = await asyncpg.create_pool(DSN, min_size=2, max_size=10)
                break
            except (OSError, asyncpg.PostgresError):
                await asyncio.sleep(1)
        async with self.db.acquire() as con:
            await con.execute(SCHEMA)
        asyncio.get_running_loop().create_task(self.ticker())

    # --- ingress ---------------------------------------------------------
    async def ingress(self, req: web.Request) -> web.Response:
        body = await req.json()
        now = time.time()
        async with self.db.acquire() as con, con.transaction():
            inserted = await con.fetchval(
                "insert into events(id, received_at) values($1,$2) on conflict do nothing returning 1",
                body["id"], now)
            if inserted:
                run_id = await con.fetchval(
                    "insert into runs(event_id, kind, state, created_at) values($1,$2,'running',$3) "
                    "returning id", body["id"], body["kind"], now)
                await con.execute("insert into jobs(run_id, kind) values($1,$2)", run_id, body["kind"])
                if body["kind"] == "caller":
                    await con.execute(
                        "insert into session_tokens values($1,$2,$3)",
                        run_id, secrets.token_hex(16), now + float(body.get("subject_ttl", 600)))
        return web.json_response({"accepted": True, "duplicate": not inserted})

    # --- worker protocol -------------------------------------------------
    async def claim(self, req: web.Request) -> web.Response:
        worker = (await req.json())["worker"]
        now = time.time()
        async with self.db.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "select id, run_id, kind from jobs where state='ready' order by id "
                "for update skip locked limit 1")
            if row is None:
                return web.json_response({"job": None})
            token: dict[str, Any] | None = None
            if row["kind"] == "caller":
                token = await self._exchange(con, row["run_id"], now)
                if token is None:
                    await self._finish(con, row["id"], row["run_id"], "needs_reauth", "subject token gone")
                    return web.json_response({"job": None})
            fencing = await con.fetchval(
                "update jobs set state='running', fencing=fencing+1, attempts=attempts+1, "
                "lease_expires=$2, worker=$3, started_at=$4 where id=$1 returning fencing",
                row["id"], now + LEASE, worker, now)
        return web.json_response(
            {"job": {"id": row["id"], "run_id": row["run_id"], "kind": row["kind"],
                     "fencing": fencing, "token": token}})

    async def _exchange(self, con: asyncpg.Connection, run_id: int, now: float) -> dict[str, Any] | None:
        sub = await con.fetchrow("select subject_exp from session_tokens where run_id=$1", run_id)
        if sub is None or sub["subject_exp"] <= now:
            return None
        return {"value": secrets.token_hex(8), "exp": min(now + EXCHANGED_TOKEN_TTL, sub["subject_exp"])}

    async def token(self, req: web.Request) -> web.Response:
        body = await req.json()
        async with self.db.acquire() as con, con.transaction():
            ok = await con.fetchval(
                "select 1 from jobs where id=$1 and fencing=$2 and state='running'",
                body["job"], body["fencing"])
            token = await self._exchange(con, body["run_id"], time.time()) if ok else None
        if token is None:
            return web.json_response({"error": "needs_reauth"}, status=401)
        return web.json_response({"token": token})

    async def heartbeat(self, req: web.Request) -> web.Response:
        body = await req.json()
        async with self.db.acquire() as con:
            ok = await con.fetchval(
                "update jobs set lease_expires=$3 where id=$1 and fencing=$2 and state='running' "
                "returning 1", body["job"], body["fencing"], time.time() + LEASE)
        return web.json_response({"ok": bool(ok)}, status=200 if ok else 409)

    async def result(self, req: web.Request) -> web.Response:
        body = await req.json()
        outcome = body["outcome"]  # done | unclear | failed | reauth
        async with self.db.acquire() as con, con.transaction():
            job = await con.fetchrow(
                "select id, run_id, kind, step from jobs where id=$1 and fencing=$2 and state='running' "
                "for update", body["job"], body["fencing"])
            if job is None:
                # Fencing: a stale holder never writes (AR-14).
                return web.json_response({"ok": False}, status=409)
            if outcome == "done" and job["kind"] == "caller" and job["step"] < CALLER_STEPS:
                await con.execute("update jobs set state='done' where id=$1", job["id"])
                await con.execute("insert into jobs(run_id, kind, step) values($1,'caller',$2)",
                                  job["run_id"], job["step"] + 1)
            elif outcome == "done":
                await self._finish(con, job["id"], job["run_id"], "done", None)
            elif outcome == "reauth":
                await self._finish(con, job["id"], job["run_id"], "needs_reauth", body.get("reason"))
            elif job["kind"] == "amo":
                await self._finish(con, job["id"], job["run_id"], "needs_review", body.get("reason"))
            else:
                await con.execute("update jobs set state='ready', worker=null where id=$1", job["id"])
        return web.json_response({"ok": True})

    async def _finish(self, con: asyncpg.Connection, job_id: int, run_id: int, state: str,
                      reason: str | None) -> None:
        await con.execute("update jobs set state=$2 where id=$1", job_id, state)
        await con.execute("update runs set state=$2, reason=$3, finished_at=$4 where id=$1",
                          run_id, state, reason, time.time())
        await con.execute("delete from session_tokens where run_id=$1", run_id)

    # --- ticker: freeze detection and lease expiry --------------------------
    async def ticker(self) -> None:
        last = time.monotonic()
        while True:
            await asyncio.sleep(TICK)
            now_mono = time.monotonic()
            gap = now_mono - last - TICK
            last = now_mono
            try:
                async with self.db.acquire() as con, con.transaction():
                    if gap > FREEZE_DETECT:
                        n = await con.fetchval(
                            "with u as (update jobs set lease_expires = lease_expires + $1 "
                            "where state='running' returning 1) select count(*) from u", gap)
                        await con.execute(
                            "insert into freeze_log(detected_at, gap_seconds, leases_extended) "
                            "values($1,$2,$3)", time.time(), gap, n)
                        self.last_freeze = gap
                        self.total_freeze += gap
                    expired = await con.fetch(
                        "select id, run_id, kind from jobs where state='running' and lease_expires < $1 "
                        "for update skip locked", time.time())
                    for job in expired:
                        if job["kind"] == "amo":
                            await self._finish(con, job["id"], job["run_id"], "needs_review",
                                               "lease expired during at_most_once step")
                        else:
                            await con.execute(
                                "update jobs set state='ready', worker=null where id=$1", job["id"])
            except (OSError, asyncpg.PostgresError, asyncio.TimeoutError) as exc:
                print(f"ticker: database unavailable: {exc!r}", flush=True)
                # The database may itself have been frozen; measure from here.
                last = time.monotonic()

    async def metrics(self, _req: web.Request) -> web.Response:
        text = (
            "# TYPE flow_freeze_seconds gauge\n"
            f"flow_freeze_seconds {self.last_freeze:.3f}\n"
            f"flow_freeze_seconds_total {self.total_freeze:.3f}\n"
        )
        return web.Response(text=text)


def main() -> None:
    control = Control()
    app = web.Application()
    app.on_startup.append(control.start)
    app.add_routes([
        web.post("/ingress/events", control.ingress),
        web.post("/worker/claim", control.claim),
        web.post("/worker/token", control.token),
        web.post("/worker/heartbeat", control.heartbeat),
        web.post("/worker/result", control.result),
        web.get("/metrics", control.metrics),
    ])
    web.run_app(app, host="0.0.0.0", port=8080, print=None)  # noqa: S104 - container-internal


if __name__ == "__main__":
    main()
