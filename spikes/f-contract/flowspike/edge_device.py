"""Remote provider with outgoing connections only (AR-61): picks up action jobs
from flow-edge, runs them against the target database, returns the result.

SPIKE_F_DEVICE_DIE_AFTER_PICKUP=1 makes it SIGKILL itself right after pickup."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys

import asyncpg
import httpx

from flowspike import common

INSTANCE = os.environ.get("SPIKE_F_INSTANCE", "device-1")
DIE = os.environ.get("SPIKE_F_DEVICE_DIE_AFTER_PICKUP") == "1"


async def main() -> int:
    pool = await asyncpg.create_pool(common.TARGET_DSN, min_size=1, max_size=2)
    async with httpx.AsyncClient(base_url=common.EDGE, timeout=40) as edge:
        while True:
            try:
                resp = await edge.get(
                    "/provider/v1/actions", params={"provider": "sqlremote", "max": 1, "wait": 10},
                    headers={"flow-provider-instance": INSTANCE},
                )
            except httpx.HTTPError:
                await asyncio.sleep(1)
                continue
            for job in resp.json()["jobs"]:
                if DIE:
                    os.kill(os.getpid(), signal.SIGKILL)
                async with pool.acquire() as conn, conn.transaction():
                    stored = await conn.fetchval(
                        "SELECT response FROM flow_idempotency WHERE key = $1",
                        job["idempotency_key"],
                    )
                    if stored is None:
                        status = await conn.execute(job["input"]["sql"])
                        result = {"status": "succeeded", "output": {"command": status}}
                        await conn.execute(
                            "INSERT INTO flow_idempotency (key, response) VALUES ($1, $2)",
                            job["idempotency_key"], json.dumps(result),
                        )
                    else:
                        result = json.loads(stored)
                await edge.post(
                    f"/provider/v1/actions/{job['id']}/result", json=result,
                    headers={"flow-provider-instance": INSTANCE},
                )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
