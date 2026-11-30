"""GW-67 / AR-18: extra wait of a single run in folder B under batch load in folder A.

Runs against the execution layer on PostgreSQL (``FLOW_TEST_DSN``, database
name ending in ``_test``; ``make test-db-up``). Workers are simulated with
the claim loop of ``flow-worker`` (claim again at once after starting a step,
otherwise wait ``--poll``); each step takes ``--step`` seconds. With the
defaults (2 workers x 20 slots, 1 s steps) the system carries 40 steps/s,
the load of GW-40.

Phase 1 (baseline): one run in folder B every ``--interval`` seconds, no
other load. Phase 2 (load): folder A holds a backlog of ``--batch`` runs over
``--batch-workflows`` workflows (more than GW-40 can drain in the phase), and
B starts runs at the same cadence. The wait of a B run is the time from the
end of its enqueue to its claim. GW-67: p95(load) - p95(baseline) <= 5 s.

Writes one JSON document with every sample to stdout.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform
import statistics
import time
from typing import Any
from urllib.parse import urlparse

from papaia_flow_engine import pool
from papaia_flow_engine.interface import RunPlan, StepPlan
from papaia_flow_engine.leadership import Leadership
from papaia_flow_engine.migrate import migrate
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.retry import Outcome

DIGEST = "sha256:" + "f" * 64


def p95(xs: list[float]) -> float:
    return statistics.quantiles(xs, n=20, method="inclusive")[18] if len(xs) > 1 else xs[0]


class Bench:
    def __init__(self, layer: PgExecutionLayer, args: argparse.Namespace) -> None:
        self.layer = layer
        self.args = args
        self.enqueued: dict[int, float] = {}
        self.claimed: dict[int, float] = {}
        self.steps_done = 0
        self.batch_done = 0
        self.max_busy: dict[str, int] = {}

    async def worker(self, name: str, stop: asyncio.Event) -> None:
        busy: set[asyncio.Task[None]] = set()
        while not stop.is_set():
            free = self.args.slots - len(busy)
            claims = await self.layer.claim(name, free) if free > 0 else []
            now = time.monotonic()
            for c in claims:
                self.claimed.setdefault(c.run_id, now)
                task = asyncio.create_task(self.execute(c))
                busy.add(task)
                task.add_done_callback(busy.discard)
            self.max_busy[name] = max(self.max_busy.get(name, 0), len(busy))
            if not claims:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), self.args.poll)
        await asyncio.gather(*busy, return_exceptions=True)

    async def execute(self, claim: Any) -> None:
        await self.layer.mark(claim)
        await asyncio.sleep(self.args.step)
        await self.layer.report(claim, Outcome.OK)
        self.steps_done += 1
        if claim.run_id not in self.enqueued:
            self.batch_done += 1

    async def singles(self, seconds: float) -> list[int]:
        ids = []
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            run_id = await self.layer.enqueue(
                RunPlan(
                    workflow="single",
                    folder="b",
                    deployment_digest=DIGEST,
                    steps=(StepPlan("s"),),
                )
            )
            self.enqueued[run_id] = time.monotonic()
            ids.append(run_id)
            await asyncio.sleep(self.args.interval)
        # Let the last ones be claimed.
        deadline = time.monotonic() + 60
        for _ in range(1200):
            if all(i in self.claimed for i in ids) or time.monotonic() > deadline:
                break
            await asyncio.sleep(0.05)
        return ids

    def waits(self, ids: list[int]) -> list[float]:
        return [self.claimed[i] - self.enqueued[i] for i in ids if i in self.claimed]


async def main(args: argparse.Namespace) -> dict[str, Any]:
    dsn = os.environ["FLOW_TEST_DSN"]
    if not (urlparse(dsn).path or "/").lstrip("/").endswith("_test"):
        raise SystemExit("FLOW_TEST_DSN must name a database ending in _test")
    con = await pool.connect(dsn)
    await con.execute(
        "DROP SCHEMA IF EXISTS flow_exec CASCADE; DROP TABLE IF EXISTS public.flow_exec_migrations"
    )
    await migrate(con)
    await con.close()
    leader = Leadership(dsn, "bench")
    epoch = await leader.try_acquire()
    if epoch is None:
        raise SystemExit("another leader holds the test database")
    p = await pool.create_pool(dsn, min_size=4, max_size=args.pool_size)
    try:
        bench = Bench(PgExecutionLayer(p, epoch), args)
        stop = asyncio.Event()
        workers = [asyncio.create_task(bench.worker(f"w{i}", stop)) for i in range(args.workers)]
        base_ids = await bench.singles(args.phase)
        t0 = time.monotonic()
        for i in range(args.batch):
            await bench.layer.enqueue(
                RunPlan(
                    workflow=f"batch{i % args.batch_workflows}",
                    folder="a",
                    deployment_digest=DIGEST,
                    steps=(StepPlan("s"),),
                )
            )
        enqueue_s = time.monotonic() - t0
        steps_before = bench.steps_done
        t1 = time.monotonic()
        load_ids = await bench.singles(args.phase)
        load_s = time.monotonic() - t1
        steps_load = bench.steps_done - steps_before
        # Runs of A not finished yet (in flight or still queued).
        backlog = args.batch - bench.batch_done
        stop.set()
        await asyncio.gather(*workers)
    finally:
        await p.close()
        await leader.release()
    base, load = bench.waits(base_ids), bench.waits(load_ids)
    return {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "host": {"machine": platform.machine(), "system": platform.platform()},
        "parameters": vars(args),
        "batch_enqueue_s": round(enqueue_s, 3),
        "load_phase": {
            "seconds": round(load_s, 3),
            "steps": steps_load,
            "steps_per_s": round(steps_load / load_s, 2),
            "backlog_a_at_end": backlog,
        },
        "max_concurrent_per_worker": bench.max_busy,
        "baseline": {
            "n": len(base),
            "p50_s": round(statistics.median(base), 4),
            "p95_s": round(p95(base), 4),
            "max_s": round(max(base), 4),
        },
        "load": {
            "n": len(load),
            "p50_s": round(statistics.median(load), 4),
            "p95_s": round(p95(load), 4),
            "max_s": round(max(load), 4),
        },
        "extra_wait_p95_s": round(p95(load) - p95(base), 4),
        "unclaimed": len(base_ids) + len(load_ids) - len(base) - len(load),
        "samples": {"baseline": base, "load": load},
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--slots", type=int, default=20, help="per worker (GW-19)")
    ap.add_argument("--step", type=float, default=1.0, help="seconds per step")
    ap.add_argument("--poll", type=float, default=1.0, help="idle wait of a worker")
    ap.add_argument("--interval", type=float, default=2.0, help="seconds between B runs")
    ap.add_argument("--phase", type=float, default=120.0, help="seconds per phase")
    ap.add_argument("--batch", type=int, default=8000)
    ap.add_argument("--batch-workflows", type=int, default=8)
    ap.add_argument("--pool-size", type=int, default=16)
    print(json.dumps(asyncio.run(main(ap.parse_args())), indent=2))
