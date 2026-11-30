"""Non-idempotent counting sink (M0 spike a). Throw-away code.

Every POST /effect is one effect, stored (committed, fsync) before the 200
response. The sink knows no idempotency key: it only records the key a caller
sends, so the harness can tell redeliveries of an idempotent step (same key)
from double effects.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from aiohttp import web

DB = Path("/data/effects.db")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB, isolation_level=None, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS effects (id INTEGER PRIMARY KEY, run_id INTEGER,"
        " step_idx INTEGER, repeat TEXT, key TEXT, fence INTEGER, worker TEXT,"
        " at REAL DEFAULT (julianday('now')))"
    )
    return conn


CONN = connect()
LOCK = asyncio.Lock()


async def effect(req: web.Request) -> web.Response:
    body = await req.json()
    await asyncio.sleep(float(body.get("ms", 0)) / 1000)
    async with LOCK:
        CONN.execute(
            "INSERT INTO effects (run_id, step_idx, repeat, key, fence, worker)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (body["run_id"], body["step_idx"], body["repeat"], body.get("key"), body["fence"],
             body["worker"]),
        )
    return web.json_response({"stored": True})


async def effects(_req: web.Request) -> web.Response:
    rows = CONN.execute("SELECT run_id, step_idx, repeat, key, fence FROM effects").fetchall()
    return web.json_response(rows)


async def reset(_req: web.Request) -> web.Response:
    async with LOCK:
        CONN.execute("DELETE FROM effects")
    return web.json_response({"reset": True})


app = web.Application()
app.add_routes([web.post("/effect", effect), web.get("/effects", effects),
                web.post("/reset", reset)])

if __name__ == "__main__":
    web.run_app(app, host="0.0.0.0", port=8080, access_log=None)  # noqa: S104
