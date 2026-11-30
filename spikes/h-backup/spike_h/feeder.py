"""Trigger provider stand-in: sends events to control and retries until acknowledged.

Writes every event id with the time it was first sent and acknowledged to
/out/feeder-<run>.jsonl. Not frozen during the experiment (providers resend
per contract while Flow is paused, OP-92). Stops sending when /out/stop exists.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
import uuid
from pathlib import Path

import aiohttp

CONTROL = os.environ.get("CONTROL_URL", "http://control:8080")
RATE = float(os.environ.get("RATE", "4"))
MIX = os.environ.get("MIX", "idem:0.4,amo:0.4,caller:0.2")
SUBJECT_TTL = float(os.environ.get("SUBJECT_TTL", "600"))
OUT = Path("/out")
RUN = os.environ.get("RUN_ID", "run")


async def send(session: aiohttp.ClientSession, event: dict[str, object], log: list[str]) -> None:
    first = time.time()
    attempts = 0
    while True:
        attempts += 1
        try:
            async with session.post(f"{CONTROL}/ingress/events", json=event,
                                    timeout=aiohttp.ClientTimeout(total=5)) as resp:
                if resp.status == 200:
                    log.append(json.dumps({"id": event["id"], "kind": event["kind"], "sent": first,
                                           "acked": time.time(), "attempts": attempts}))
                    return
        except (aiohttp.ClientError, asyncio.TimeoutError):
            pass
        await asyncio.sleep(min(5.0, 0.5 * attempts))


async def main() -> None:
    kinds, weights = zip(*[(k, float(w)) for k, w in (p.split(":") for p in MIX.split(","))],
                         strict=True)
    log: list[str] = []
    tasks: set[asyncio.Task[None]] = set()
    async with aiohttp.ClientSession() as session:
        while not (OUT / "stop").exists():
            kind = random.choices(kinds, weights)[0]  # noqa: S311 - load mix, not crypto
            event = {"id": str(uuid.uuid4()), "kind": kind, "subject_ttl": SUBJECT_TTL}
            task = asyncio.create_task(send(session, event, log))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            await asyncio.sleep(1.0 / RATE)
            if len(log) >= 50 or (OUT / "stop").exists():
                with (OUT / f"feeder-{RUN}.jsonl").open("a") as fh:
                    fh.write("".join(line + "\n" for line in log))
                log.clear()
        await asyncio.gather(*tasks)
        with (OUT / f"feeder-{RUN}.jsonl").open("a") as fh:
            fh.write("".join(line + "\n" for line in log))
        (OUT / f"feeder-{RUN}.done").write_text(str(time.time()))


if __name__ == "__main__":
    asyncio.run(main())
