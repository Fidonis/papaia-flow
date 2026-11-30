"""flow-worker prototype (M0 spike a). Throw-away code.

No database access. Claims tasks over HTTP from whichever flow-control
instance leads, heartbeats every 10 s, buffers results until flow-control
accepts (200) or fences (409) them. SIGTERM drains: no new claims, finish
in-flight tasks and deliver results, then exit.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
from typing import Any

import aiohttp

ME = os.environ.get("INSTANCE", "worker")
VERSION = int(os.environ.get("FLOW_VERSION", "1"))
CONTROLS = os.environ.get("CONTROL_URLS", "http://control-1:8080").split(",")
SINK = os.environ.get("SINK_URL", "http://sink:8080")
SLOTS = int(os.environ.get("SLOTS", "16"))
HEARTBEAT_S = 10.0  # GW-20
DRAIN_S = 120.0

log = logging.getLogger("worker")


class Worker:
    def __init__(self, session: aiohttp.ClientSession) -> None:
        self.http = session
        self.inflight: dict[int, dict[str, Any]] = {}  # fence -> task
        self.outbox: list[dict[str, Any]] = []
        self.draining = False
        self.preferred = 0
        self.stats = {"fenced": 0, "delivered": 0, "claimed": 0}

    async def call_control(self, path: str, body: dict[str, Any], timeout: float) -> Any:
        """Try the last good instance first, then the others. Raises on 409."""
        last_exc: Exception | None = None
        for i in range(len(CONTROLS)):
            idx = (self.preferred + i) % len(CONTROLS)
            try:
                async with self.http.post(CONTROLS[idx] + path, json=body,
                                          timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                    if r.status == 409:  # noqa: PLR2004
                        raise FencedError
                    if r.status == 200:  # noqa: PLR2004
                        self.preferred = idx
                        return await r.json()
                    last_exc = RuntimeError(f"{CONTROLS[idx]} {r.status}")
            except FencedError:
                raise
            except (aiohttp.ClientError, TimeoutError) as exc:
                last_exc = exc
        raise ConnectionError(repr(last_exc))

    async def claim_loop(self) -> None:
        while not self.draining:
            free = SLOTS - len(self.inflight)
            if free <= 0:
                await asyncio.sleep(0.05)
                continue
            try:
                res = await self.call_control("/claim", {"worker": ME, "n": free, "wait_s": 5}, 10)
            except (ConnectionError, FencedError):
                await asyncio.sleep(0.5)
                continue
            for task in res["tasks"]:
                self.stats["claimed"] += 1
                self.inflight[task["fence"]] = task
                asyncio.create_task(self.execute(task))

    async def execute(self, task: dict[str, Any]) -> None:
        step = task["step"]
        outcome, output = "ok", None
        if task["repeat"] == "at_most_once" and not await self.announce(task):
            # Lease lost before the call: nothing was attempted, drop the task.
            self.inflight.pop(task["fence"], None)
            return
        try:
            if step["kind"] == "sink":
                key = f"{task['run_id']}/{task['step_idx']}/0"  # origin_run_id/step_path/iteration
                payload = {"run_id": task["run_id"], "step_idx": task["step_idx"],
                           "repeat": task["repeat"], "fence": task["fence"], "worker": ME,
                           "ms": step.get("ms", 0)}
                if task["repeat"] == "idempotent":
                    payload["key"] = key
                try:
                    async with self.http.post(SINK + "/effect", json=payload,
                                              timeout=aiohttp.ClientTimeout(total=30)) as r:
                        outcome = "ok" if r.status == 200 else "unclear"  # noqa: PLR2004
                        output = {"sink": r.status}
                except aiohttp.ClientConnectorError:
                    outcome = "not_sent"  # no connection was made: the target saw nothing
                except (aiohttp.ClientError, TimeoutError):
                    outcome = "unclear"
            else:
                await asyncio.sleep(step.get("ms", 0) / 1000)
                output = {"computed": task["step_idx"]}
        finally:
            if VERSION >= 2:  # noqa: PLR2004
                result = {"run_id": task["run_id"], "fence": task["fence"], "worker": ME,
                          "result": {"status": outcome, "data": output}}
            else:
                result = {"run_id": task["run_id"], "fence": task["fence"], "worker": ME,
                          "outcome": outcome, "output": output}
            self.outbox.append(result)

    async def announce(self, task: dict[str, Any]) -> bool:
        """Ask flow-control to write the attempt marker; retry while no leader answers."""
        body = {"run_id": task["run_id"], "fence": task["fence"]}
        for _ in range(20):
            try:
                await self.call_control("/start", body, 5)
                return True
            except FencedError:
                return False
            except ConnectionError:
                await asyncio.sleep(1.0)
        return False

    async def deliver_loop(self) -> None:
        while True:
            pending, self.outbox = self.outbox, []
            for result in pending:
                try:
                    await self.call_control("/complete", result, 10)
                    self.stats["delivered"] += 1
                except FencedError:
                    self.stats["fenced"] += 1
                    log.info("result fenced run=%s fence=%s", result["run_id"], result["fence"])
                except ConnectionError:
                    self.outbox.append(result)  # buffer until a leader accepts (OP-116)
                    continue
                self.inflight.pop(result["fence"], None)
            await asyncio.sleep(0.02 if not self.outbox else 1.0)

    async def heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            fences = [[t["run_id"], f] for f, t in self.inflight.items()]
            if fences:
                with contextlib.suppress(ConnectionError, FencedError):
                    await self.call_control("/heartbeat", {"fences": fences}, 5)


class FencedError(Exception):
    pass


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s {ME} %(levelname)s %(message)s")
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    async with aiohttp.ClientSession() as session:
        w = Worker(session)
        tasks = [asyncio.create_task(c) for c in
                 (w.claim_loop(), w.deliver_loop(), w.heartbeat_loop())]
        await stop.wait()
        w.draining = True
        deadline = asyncio.get_running_loop().time() + DRAIN_S
        while (w.inflight or w.outbox) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.2)
        log.info("drained: inflight=%d outbox=%d stats=%s", len(w.inflight), len(w.outbox),
                 w.stats)
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    asyncio.run(main())
