"""Worker stand-in: leases steps of its pool, calls the target at the start and
at the end of the step with the token it was given, reports the outcome.

Run: python -m spike_b.worker w1 exec

The worker logs step metadata only. For the canary check it records the
SHA-256 of every token it ever received (never the token itself).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
import time
from typing import Any

import httpx

from spike_b.common import CONTROL_URL, OUT, TARGETS, pool_secrets

WORKER = sys.argv[1] if len(sys.argv) > 1 else "w1"
POOL = sys.argv[2] if len(sys.argv) > 2 else "exec"
SLOTS = 600

OUT.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    filename=OUT / f"worker-{WORKER}.log", level=logging.INFO, format="%(asctime)s %(message)s"
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(WORKER)
received_hashes = open(OUT / f"worker-{WORKER}-received.sha256", "a")  # noqa: SIM115


async def run_step(http: httpx.AsyncClient, auth: dict[str, str], lease: dict[str, Any]) -> None:
    token = lease["access_token"]
    received_hashes.write(hashlib.sha256(token.encode()).hexdigest() + "\n")
    received_hashes.flush()
    url = f"{TARGETS[lease['audience']]}/resource"
    headers = {"Authorization": f"Bearer {token}"}
    start = await http.get(url, headers=headers)
    outcome = "ok"
    if start.status_code != 200:
        outcome = f"start_{start.status_code}_{start.json().get('error')}"
    else:
        await asyncio.sleep(lease["duration"])
        end = await http.get(url, headers=headers)
        if end.status_code != 200:
            outcome = f"end_{end.status_code}_{end.json().get('error')}"
    del token, headers
    log.info("lease=%s audience=%s outcome=%s", lease["lease_id"], lease["audience"], outcome)
    await http.post(
        f"{CONTROL_URL}/complete",
        headers=auth,
        json={"lease_id": lease["lease_id"], "outcome": outcome},
    )


async def main() -> None:
    auth = {"Authorization": f"Bearer {pool_secrets()[POOL]}"}
    busy: set[asyncio.Task[None]] = set()
    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=400)) as http:
        while True:
            free = SLOTS - len(busy)
            if free > 0:
                t0 = time.time()
                try:
                    r = await http.post(
                        f"{CONTROL_URL}/lease",
                        headers=auth,
                        json={"pool": POOL, "worker": WORKER, "max": min(free, 50)},
                    )
                    leases = r.json().get("leases", []) if r.status_code == 200 else []
                except httpx.HTTPError as exc:
                    log.info("lease error %s", type(exc).__name__)
                    leases = []
                for lease in leases:
                    task = asyncio.create_task(run_step(http, auth, lease))
                    busy.add(task)
                    task.add_done_callback(busy.discard)
                if leases:
                    log.info("leased %d in %.3fs", len(leases), time.time() - t0)
                    continue
            await asyncio.sleep(0.25)


if __name__ == "__main__":
    asyncio.run(main())
