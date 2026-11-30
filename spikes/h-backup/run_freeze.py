"""Spike (h), part 2: freeze (docker pause) and crash experiments.

Usage (from spikes/h-backup):
    uv run --locked python run_freeze.py pause --seconds 120 --action-seconds 2
    uv run --locked python run_freeze.py crash --action-seconds 2

Each run starts the prototype from scratch (docker compose project
flow-spike-h), puts load on it, freezes flow-db, control and both workers with
`docker compose pause` (or kills flow-db with SIGKILL), lets it recover, drains,
and writes one JSON result to ../../docs/m0/raw/h/.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

import asyncpg

HERE = Path(__file__).resolve().parent
RAW = HERE.parent.parent / "docs" / "m0" / "raw" / "h"
OUT = HERE / "out"
FLOW = "postgresql://postgres:spike@127.0.0.1:56701/flow"
TARGET = "postgresql://postgres:spike@127.0.0.1:56702/target"
FROZEN = ["flow-db", "control", "worker-1", "worker-2"]


def compose(*args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(["docker", "compose", *args], cwd=HERE, check=True,
                   env={**os.environ, **(env or {})}, capture_output=True)


async def fetch(dsn: str, sql: str) -> list[asyncpg.Record]:
    con = await asyncpg.connect(dsn)
    try:
        return await con.fetch(sql)
    finally:
        await con.close()


def metric() -> str:
    with urllib.request.urlopen("http://127.0.0.1:56780/metrics", timeout=5) as r:  # noqa: S310
        return r.read().decode()


async def snapshot_running() -> dict[str, int]:
    rows = await fetch(FLOW, "select kind, count(*) n from jobs where state='running' group by 1")
    return {r["kind"]: r["n"] for r in rows}


async def drain(timeout: float) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        rows = await fetch(FLOW, "select count(*) n from runs where state in ('pending','running')")
        if rows[0]["n"] == 0:
            return True
        await asyncio.sleep(2)
    return False


async def analyse(run_id: str) -> dict[str, object]:
    sent = [json.loads(line) for line in (OUT / f"feeder-{run_id}.jsonl").read_text().splitlines()]
    sent_ids = {s["id"] for s in sent}
    events = {r["id"] for r in await fetch(FLOW, "select id from events")}
    runs = await fetch(FLOW, "select r.id, r.kind, r.state, r.reason, "
                             "(select sum(attempts) from jobs j where j.run_id = r.id) attempts from runs r")
    states: dict[str, int] = {}
    for r in runs:
        key = f"{r['kind']}:{r['state']}"
        states[key] = states.get(key, 0) + 1
    amo_dup = await fetch(TARGET, "select run_id, count(*) n from effects_amo group by 1 having count(*) > 1")
    attempts = await fetch(TARGET, "select run_id, kind, count(*) n from attempts group by 1, 2")
    amo_done = {r["id"] for r in runs if r["kind"] == "amo" and r["state"] == "done"}
    amo_effect = {r["run_id"] for r in await fetch(TARGET, "select distinct run_id from effects_amo")}
    idem_done = {r["id"] for r in runs if r["kind"] in ("idem", "caller") and r["state"] == "done"}
    idem_effect = {r["run_id"] for r in await fetch(TARGET, "select run_id from effects_idem")}
    freezes = await fetch(FLOW, "select gap_seconds, leases_extended from freeze_log order by id")
    reasons: dict[str, int] = {}
    for r in runs:
        if r["reason"]:
            reasons[r["reason"]] = reasons.get(r["reason"], 0) + 1
    return {
        "events_sent_and_acked": len(sent_ids),
        "events_stored": len(events),
        "lost_events": len(sent_ids - events),
        "runs": len(runs),
        "runs_not_terminal": sum(1 for r in runs if r["state"] in ("pending", "running")),
        "states": states,
        "reasons": reasons,
        "duplicate_effects_amo": len(amo_dup),
        "amo_done_without_effect": len(amo_done - amo_effect),
        "idem_or_caller_done_without_effect": len(idem_done - idem_effect),
        "retried_idem_or_caller_attempts": sum(r["n"] - 1 for r in attempts
                                               if r["kind"] != "amo" and r["n"] > 1),
        "freeze_log": [{"gap_seconds": round(f["gap_seconds"], 3),
                        "leases_extended": f["leases_extended"]} for f in freezes],
        "metric": metric(),
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["pause", "crash"])
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--action-seconds", type=float, default=2)
    ap.add_argument("--rate", type=float, default=3)
    ap.add_argument("--subject-ttl", type=float, default=300)
    ap.add_argument("--warmup", type=float, default=30)
    ap.add_argument("--after", type=float, default=60)
    ap.add_argument("--drain", type=float, default=240)
    args = ap.parse_args()

    run_id = f"{args.mode}-{int(args.seconds)}s-action{args.action_seconds:g}-{time.strftime('%Y%m%dT%H%M%S')}"
    env = {"ACTION_SECONDS": str(args.action_seconds), "RATE": str(args.rate),
           "SUBJECT_TTL": str(args.subject_ttl), "RUN_ID": run_id}
    OUT.mkdir(exist_ok=True)
    (OUT / "stop").unlink(missing_ok=True)
    compose("down", "-v", "--remove-orphans")
    compose("up", "-d", "--wait", "flow-db", "target", env=env)
    compose("up", "-d", "control", "worker-1", "worker-2", "feeder", env=env)
    await asyncio.sleep(args.warmup)

    running_before = await snapshot_running()
    t_start = time.time()
    if args.mode == "pause":
        compose("pause", *FROZEN)
        t_frozen = time.time()
        await asyncio.sleep(args.seconds)
        t_thaw_start = time.time()
        compose("unpause", *FROZEN)
        t_end = time.time()
        interruption = {"pause_cmd_done": t_frozen - t_start, "unpause_cmd": t_end - t_thaw_start,
                        "frozen_seconds_lower": t_thaw_start - t_frozen,
                        "frozen_seconds_upper": t_end - t_start}
    else:
        subprocess.run(["docker", "kill", "-s", "KILL", "flow-spike-h-flow-db-1"], check=True,
                       capture_output=True)
        await asyncio.sleep(args.seconds)
        compose("start", "flow-db")
        interruption = {"db_down_seconds": time.time() - t_start}

    await asyncio.sleep(args.after)
    (OUT / "stop").write_text("stop")
    for _ in range(120):
        if (OUT / f"feeder-{run_id}.done").exists():
            break
        await asyncio.sleep(1)
    drained = await drain(args.drain)
    result = {
        "run_id": run_id, "mode": args.mode, "requested_seconds": args.seconds,
        "action_seconds": args.action_seconds, "rate_per_s": args.rate,
        "subject_ttl_s": args.subject_ttl, "running_jobs_at_interruption": running_before,
        "interruption": interruption, "drained": drained, **(await analyse(run_id)),
        "command": f"uv run --locked python run_freeze.py {args.mode} --seconds {args.seconds:g} "
                   f"--action-seconds {args.action_seconds:g} --rate {args.rate:g} "
                   f"--subject-ttl {args.subject_ttl:g} --drain {args.drain:g}",
    }
    RAW.mkdir(parents=True, exist_ok=True)
    (RAW / f"{run_id}.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))
    compose("logs", "--no-color", "control")  # keeps the run reproducible; output discarded
    compose("down", "-v")


if __name__ == "__main__":
    asyncio.run(main())
