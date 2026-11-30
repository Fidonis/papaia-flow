"""Worker stand-in for spike (h). No access to the Flow database.

Claims steps from control over HTTP, heartbeats every 10 s, and performs the
step's action against the SQL target (a separate, non-idempotent PostgreSQL
that is *not* frozen, like a foreign system):

* ``idem``   idempotent action: insert keyed by run id, duplicates impossible
             at the target; every attempt is logged.
* ``amo``    at_most_once action: plain insert without key; a second insert
             for the same run is a duplicate effect.
* ``caller`` like ``idem`` but needs a valid exchanged token at call time;
             without one the section ends in ``needs_reauth``.

ACTION_SECONDS sets how long the action holds its transaction open at the
target (pg_sleep), i.e. how likely a freeze hits an action in flight.
STEP_DEADLINE is the action deadline; when it passes, the outcome is unclear.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import time
from typing import Any

import aiohttp
import asyncpg

CONTROL = os.environ.get("CONTROL_URL", "http://control:8080")
TARGET_DSN = os.environ["TARGET_DSN"]
ACTION_SECONDS = float(os.environ.get("ACTION_SECONDS", "2"))
STEP_DEADLINE = float(os.environ.get("STEP_DEADLINE", "60"))
HEARTBEAT = 10.0
NAME = os.environ.get("WORKER_NAME", socket.gethostname())


async def post(session: aiohttp.ClientSession, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    async with session.post(CONTROL + path, json=body, timeout=aiohttp.ClientTimeout(total=15)) as r:
        return r.status, await r.json()


async def deliver(session: aiohttp.ClientSession, body: dict[str, Any]) -> None:
    """Report a result; retry until control answers (results are buffered)."""
    while True:
        try:
            await post(session, "/worker/result", body)
            return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            await asyncio.sleep(1)


async def act(target: asyncpg.Pool, job: dict[str, Any]) -> None:
    async with target.acquire() as con, con.transaction():
        await con.execute("select pg_sleep($1)", ACTION_SECONDS)
        await con.execute(
            "insert into attempts(run_id, kind, worker, at) values($1,$2,$3,$4)",
            job["run_id"], job["kind"], NAME, time.time())
        if job["kind"] == "amo":
            await con.execute("insert into effects_amo(run_id, at) values($1,$2)", job["run_id"], time.time())
        else:
            await con.execute(
                "insert into effects_idem(run_id, at) values($1,$2) on conflict do nothing",
                job["run_id"], time.time())


async def run_step(session: aiohttp.ClientSession, target: asyncpg.Pool, job: dict[str, Any]) -> None:
    ident = {"job": job["id"], "fencing": job["fencing"]}

    async def beat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT)
            with contextlib.suppress(aiohttp.ClientError, asyncio.TimeoutError):
                await post(session, "/worker/heartbeat", ident)

    hb = asyncio.create_task(beat())
    try:
        if job["kind"] == "caller" and job["token"]["exp"] <= time.time():
            status, body = await post(session, "/worker/token", {**ident, "run_id": job["run_id"]})
            if status != 200:
                await deliver(session, {**ident, "outcome": "reauth", "reason": "token expired"})
                return
            job["token"] = body["token"]
        try:
            await asyncio.wait_for(act(target, job), STEP_DEADLINE)
            outcome, reason = "done", None
        except (asyncio.TimeoutError, OSError, asyncpg.PostgresError) as exc:
            outcome, reason = "unclear", f"action failed or deadline passed: {type(exc).__name__}"
        # A caller step needs a token that was valid while the action ran.
        if outcome == "done" and job["kind"] == "caller" and job["token"]["exp"] <= time.time():
            outcome, reason = "reauth", "exchanged token expired during the step"
        await deliver(session, {**ident, "outcome": outcome, "reason": reason})
    finally:
        hb.cancel()


async def main() -> None:
    target: asyncpg.Pool | None = None
    while target is None:
        try:
            target = await asyncpg.create_pool(TARGET_DSN, min_size=1, max_size=8)
        except (OSError, asyncpg.PostgresError):
            await asyncio.sleep(1)
    slots = asyncio.Semaphore(int(os.environ.get("SLOTS", "4")))
    async with aiohttp.ClientSession() as session:
        while True:
            await slots.acquire()
            try:
                _, body = await post(session, "/worker/claim", {"worker": NAME})
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                slots.release()
                await asyncio.sleep(1)
                continue
            job = body.get("job")
            if job is None:
                slots.release()
                await asyncio.sleep(0.2)
                continue

            async def one(j: dict[str, Any]) -> None:
                try:
                    await run_step(session, target, j)
                finally:
                    slots.release()

            asyncio.get_running_loop().create_task(one(job))


if __name__ == "__main__":
    asyncio.run(main())
