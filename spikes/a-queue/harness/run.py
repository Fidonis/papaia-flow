"""Measurement harness for M0 spike (a). Runs on the host; drives the compose
project `flow-spike-a`, injects faults with the docker CLI and writes raw
results to docs/m0/raw/a/.

Usage (from spikes/a-queue):
    uv run python harness/run.py disturb --label 1
    uv run python harness/run.py waiting --n 100000 --spread 900
    uv run python harness/run.py throughput --minutes 15 [--open-txn]
    uv run python harness/run.py nonotify --minutes 2
    uv run python harness/run.py failover [--no-standby]
    uv run python harness/run.py upgrade
    uv run python harness/run.py notifylock
    uv run python harness/run.py workerkill
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import subprocess
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp
import asyncpg

HERE = Path(__file__).resolve().parents[1]
RAW = HERE.parents[1] / "docs" / "m0" / "raw" / "a"
DSN = "postgresql://flow:spike-only-not-a-secret@127.0.0.1:56101/flow"
SINK = "http://127.0.0.1:56102"
PROJECT = "flow-spike-a"
SERVICES = ["db", "sink", "control-1", "control-2", "worker-1", "worker-2"]


def cname(service: str) -> str:
    return f"{PROJECT}-{service}-1"


def sh(*args: str, env: dict[str, str] | None = None, check: bool = True) -> str:
    full_env = {**os.environ, **(env or {})}
    res = subprocess.run(args, capture_output=True, text=True, env=full_env, check=False)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(args)}: {res.stderr.strip()}")
    return res.stdout


def dc(*args: str, env: dict[str, str] | None = None) -> str:
    return sh("docker", "compose", "-p", PROJECT, "-f", str(HERE / "docker-compose.yml"), *args,
              env=env)


def now() -> float:
    return time.time()


class Log:
    def __init__(self, name: str) -> None:
        RAW.mkdir(parents=True, exist_ok=True)
        self.name = name
        self.events: list[dict[str, Any]] = []
        self.started = datetime.now(UTC).isoformat()

    def event(self, kind: str, **kw: Any) -> None:
        entry = {"t": now(), "kind": kind, **kw}
        self.events.append(entry)
        print(f"[{datetime.now(UTC).strftime('%H:%M:%S')}] {kind} {kw}", flush=True)

    def save(self, result: dict[str, Any]) -> Path:
        path = RAW / f"{self.name}.json"
        payload = {"scenario": self.name, "started": self.started,
                   "finished": datetime.now(UTC).isoformat(), "result": result,
                   "events": self.events}
        path.write_text(json.dumps(payload, indent=2, default=str) + "\n")
        logs = sh("docker", "compose", "-p", PROJECT, "-f", str(HERE / "docker-compose.yml"),
                  "logs", "--no-color", "--timestamps", check=False)
        keep = [ln for ln in logs.splitlines()
                if any(k in ln for k in ("WARNING", "ERROR", "leader", "fenced", "drained",
                                         "lost", "Traceback"))]
        (RAW / f"{self.name}-logs.txt").write_text("\n".join(keep[-4000:]) + "\n")
        print(f"saved {path}")
        return path


# --- stack control -----------------------------------------------------------
def up(env: dict[str, str] | None = None, services: list[str] | None = None) -> None:
    dc("up", "-d", "--wait", *(services or SERVICES), env=env)


def down() -> None:
    dc("down", "-v", "--remove-orphans")


async def connect() -> asyncpg.Connection:
    for _ in range(60):
        try:
            return await asyncpg.connect(DSN, timeout=3)
        except (OSError, asyncpg.PostgresError):
            await asyncio.sleep(1)
    raise RuntimeError("database not reachable")


async def reset_state() -> None:
    conn = await connect()
    await conn.execute((HERE / "flowspike" / "schema.sql").read_text())
    await conn.execute("TRUNCATE runs, queue, journal, attempt_marks")
    await conn.close()
    async with aiohttp.ClientSession() as s, s.post(SINK + "/reset") as r:
        r.raise_for_status()


async def leader(conn: asyncpg.Connection) -> tuple[int, str | None]:
    row = await conn.fetchrow("SELECT epoch, holder FROM leadership WHERE id = 1")
    return int(row["epoch"]), row["holder"]


# --- load --------------------------------------------------------------------
DEF_MAIN = {"steps": [
    {"kind": "sink", "repeat": "idempotent", "ms": 100},
    {"kind": "wait", "s": 3},
    {"kind": "sink", "repeat": "at_most_once", "ms": 100},
    {"kind": "compute", "repeat": "safe", "ms": 50},
]}
DEF_LONG = {"steps": [
    {"kind": "sink", "repeat": "idempotent", "ms": 12000},
    {"kind": "compute", "repeat": "safe", "ms": 20},
]}
DEF_FAST = {"steps": [
    {"kind": "sink", "repeat": "idempotent", "ms": 20},
    {"kind": "compute", "repeat": "safe", "ms": 20},
]}


async def load(release: str, rate: float, total: int | None, seconds: float | None,
               pick: Any) -> int:
    """Insert runs at `rate` per second (stand-in for flow-ingress)."""
    pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
    sent, start = 0, now()
    try:
        while (total is None or sent < total) and (seconds is None or now() - start < seconds):
            due = int((now() - start) * rate) + 1 - sent
            if total is not None:
                due = min(due, total - sent)
            for _ in range(max(due, 0)):
                definition = pick()
                for _attempt in range(120):
                    try:
                        await pool.fetchval("SELECT enqueue_run($1, $2::jsonb, 0)", release,
                                            json.dumps(definition))
                        break
                    except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
                        await asyncio.sleep(0.5)  # database restarting; ingress would buffer
                else:
                    raise RuntimeError("could not enqueue")
                sent += 1
            await asyncio.sleep(0.05)
    finally:
        await pool.close()
    return sent


async def settle(release: str, timeout: float) -> float:
    conn = await connect()
    start = now()
    try:
        while now() - start < timeout:
            try:
                n = await conn.fetchval(
                    "SELECT count(*) FROM queue q JOIN runs r USING (run_id)"
                    " WHERE r.release = $1 AND q.state <> 'needs_review'", release)
                if n == 0:
                    return now() - start
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
                await conn.close()
                conn = await connect()
            await asyncio.sleep(1)
        return -1.0
    finally:
        await conn.close()


async def verify(release: str) -> dict[str, Any]:
    conn = await connect()
    runs = await conn.fetch("SELECT run_id, state, definition, state_format FROM runs"
                            " WHERE release = $1", release)
    review_notes = await conn.fetch(
        "SELECT j.note, count(*) FROM journal j JOIN runs r USING (run_id) WHERE r.release = $1"
        " AND j.to_state = 'needs_review' GROUP BY 1", release)
    released = await conn.fetchval(
        "SELECT count(*) FROM journal j JOIN runs r USING (run_id) WHERE r.release = $1"
        " AND j.note = 'released'", release)
    queue_states = await conn.fetch(
        "SELECT q.state, count(*) FROM queue q JOIN runs r USING (run_id) WHERE r.release = $1"
        " GROUP BY 1", release)
    await conn.close()
    async with aiohttp.ClientSession() as s, s.get(SINK + "/effects") as r:
        effects = await r.json()
    by_step: dict[tuple[int, int], list[Any]] = defaultdict(list)
    for run_id, step_idx, _rep, key, _fence in effects:
        by_step[(run_id, step_idx)].append(key)
    states: dict[str, int] = defaultdict(int)
    formats: dict[int, int] = defaultdict(int)
    double_amo, double_idem, redeliveries, lost_effect, review_amo_effects = 0, 0, 0, 0, 0
    for row in runs:
        states[row["state"]] += 1
        formats[row["state_format"]] += 1
        steps = json.loads(row["definition"])["steps"]
        for idx, step in enumerate(steps):
            if step["kind"] != "sink":
                continue
            keys = by_step.get((row["run_id"], idx), [])
            if step["repeat"] == "at_most_once":
                double_amo += len(keys) > 1
                if row["state"] == "needs_review":
                    review_amo_effects += len(keys)
            else:
                double_idem += len(set(keys)) > 1
                redeliveries += max(len(keys) - 1, 0)
            if row["state"] == "succeeded" and not keys:
                lost_effect += 1
    lost_runs = sum(n for s, n in states.items() if s not in ("succeeded", "needs_review"))
    return {
        "runs": len(runs), "states": dict(states), "queue_states": {r[0]: r[1] for r in
                                                                    queue_states},
        "lost_runs": lost_runs, "lost_effects": lost_effect,
        "double_effect_at_most_once": double_amo, "double_effect_idempotent": double_idem,
        "idempotent_redeliveries_same_key": redeliveries,
        "needs_review": states.get("needs_review", 0),
        "needs_review_by_reason": {r[0]: r[1] for r in review_notes},
        "claims_released_client_gone": released,
        "effects_of_needs_review_steps": review_amo_effects,
        "state_formats": dict(formats),
    }


async def running_on(conn: asyncpg.Connection, worker: str | None) -> dict[str, Any]:
    cond = "" if worker is None else " AND worker = $1"
    args = [] if worker is None else [worker]
    rows = await conn.fetch(
        "SELECT run_id, step_idx, repeat, fence, EXISTS (SELECT 1 FROM attempt_marks m"
        " WHERE m.run_id = q.run_id AND m.fence = q.fence) AS started FROM queue q"
        f" WHERE state = 'running'{cond}", *args)
    # A hit is an at_most_once step whose call was announced (attempt marker).
    return {"amo": sum(r["repeat"] == "at_most_once" and r["started"] for r in rows),
            "repeatable": [[r["run_id"], r["step_idx"], r["fence"]] for r in rows
                           if r["repeat"] != "at_most_once"]}


async def recovery_times(conn: asyncpg.Connection, t_kill: float,
                         tasks: list[list[int]]) -> list[dict[str, Any]]:
    """Restart of repeatable steps a killed worker held (NF-07): time from the kill
    to the new claim of the same step, and to its completion."""
    out = []
    for run_id, idx, fence in tasks:
        row = await conn.fetchrow(
            "SELECT min(j1.at) AS reclaimed, min(j2.at) AS completed FROM journal j1"
            " LEFT JOIN journal j2 ON j2.run_id = j1.run_id AND j2.fence = j1.fence"
            " AND j2.note IN ('advanced', 'done')"
            " WHERE j1.run_id = $1 AND j1.step_idx = $2 AND j1.note = 'claimed'"
            " AND j1.fence > $3", run_id, idx, fence)
        if row["reclaimed"] is not None:
            out.append({"run_id": run_id, "step": idx,
                        "restart_s": round(row["reclaimed"].timestamp() - t_kill, 2),
                        "completed_s": (round(row["completed"].timestamp() - t_kill, 2)
                                        if row["completed"] else None)})
    return out


async def claim_gaps(conn: asyncpg.Connection, t0: float, t1: float) -> float:
    rows = await conn.fetch(
        "SELECT extract(epoch FROM at) AS t FROM journal WHERE note = 'claimed'"
        " AND at BETWEEN to_timestamp($1) AND to_timestamp($2) ORDER BY at", t0, t1)
    ts = [float(r["t"]) for r in rows]
    return round(max((b - a for a, b in zip(ts, ts[1:], strict=False)), default=-1), 2)


async def latency(conn: asyncpg.Connection, release: str, note_from: str) -> dict[str, Any]:
    rows = await conn.fetch(
        "SELECT extract(epoch FROM j.at - j.due_at) AS d FROM journal j JOIN runs r USING"
        " (run_id) WHERE r.release = $1 AND j.note = 'claimed' AND j.from_state = $2",
        release, note_from)
    d = sorted(float(r["d"]) for r in rows)
    if not d:
        return {"n": 0}
    return {"n": len(d), "p50": round(d[len(d) // 2], 3), "p95": round(d[int(len(d) * .95)], 3),
            "p99": round(d[int(len(d) * .99)], 3), "max": round(d[-1], 3)}


# --- scenarios ----------------------------------------------------------------
async def disturb(label: str) -> None:
    """B-05 style: 1,000 runs, SIGKILL on every service, network cut, pause."""
    lg = Log(f"disturb-{label}")
    down()
    up()
    await reset_state()
    release = f"disturb-{label}"
    conn = await connect()

    def pick() -> dict[str, Any]:
        return DEF_LONG if random.random() < 0.05 else DEF_MAIN

    # Spread the 1,000 runs over the whole fault plan so every fault meets load.
    load_task = asyncio.create_task(load(release, 1000 / 300, 1000, None, pick))
    plan = [
        (15, "kill", "worker-1"), (35, "kill", "leader"), (55, "pause", "worker-2"),
        (110, "netcut", "worker-1"), (160, "kill", "sink"), (180, "kill", "db"),
        (200, "kill", "standby"), (220, "netcut", "leader"), (270, "kill", "worker-2"),
    ]
    t0 = now()
    hits = 0
    recov: list[dict[str, Any]] = []
    pending_recovery: list[tuple[float, list[list[int]]]] = []
    for at, action, target in plan:
        await asyncio.sleep(max(0, t0 + at - now()))
        try:
            epoch, holder = await leader(conn)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            conn = await connect()
            epoch, holder = await leader(conn)
        if target == "leader":
            target = holder or "control-1"
        elif target == "standby":
            target = "control-2" if holder == "control-1" else "control-1"
        snap = await running_on(conn, target if target.startswith("worker") else None)
        amo_hit = snap["amo"] if (target.startswith("worker") or target == "sink") else 0
        hits += amo_hit
        t_ev = now()
        lg.event(action, target=target, epoch=epoch, amo_in_flight_hit=amo_hit,
                 repeatable_in_flight=len(snap["repeatable"]))
        if action == "kill":
            sh("docker", "kill", "-s", "KILL", cname(target))
            if target == "db":
                await conn.close()
            await asyncio.sleep(3 if target in ("db", "sink") else 5)
            sh("docker", "start", cname(target))
            if target == "db":
                conn = await connect()
            if target.startswith("worker"):
                pending_recovery.append((t_ev, snap["repeatable"]))
        elif action == "pause":
            sh("docker", "pause", cname(target))
            await asyncio.sleep(45)
            sh("docker", "unpause", cname(target))
        elif action == "netcut":
            net = "exec" if target.startswith("worker") else "data"
            sh("docker", "network", "disconnect", f"{PROJECT}_{net}", cname(target))
            await asyncio.sleep(40 if target.startswith("worker") else 30)
            sh("docker", "network", "connect", f"{PROJECT}_{net}", cname(target))
        if action == "kill" and target.startswith("control"):
            for _ in range(300):
                e2, _h = await leader(conn)
                if e2 > epoch or target != holder:
                    break
                await asyncio.sleep(0.1)
            lg.event("leader_after", epoch=(await leader(conn))[0],
                     seconds=round(now() - t_ev, 2))
    sent = await load_task
    settle_s = await settle(release, 300)
    for t_ev, tasks in pending_recovery:
        recov += await recovery_times(conn, t_ev, tasks)
    fenced = sh("docker", "compose", "-p", PROJECT, "-f", str(HERE / "docker-compose.yml"),
                "logs", "worker-1", "worker-2", check=False).count("result fenced")
    res = await verify(release)
    res.update({"sent": sent, "settle_seconds": round(settle_s, 1),
                "at_most_once_hits": hits, "worker_restart_recovery_s": recov,
                "fenced_results_rejected": fenced})
    await conn.close()
    lg.save(res)


async def waiting(n: int, spread: float) -> None:
    lg = Log(f"waiting-{n}")
    down()
    up()
    await reset_state()
    conn = await connect()
    t0 = now()
    await conn.execute(
        "SELECT enqueue_run('waiting', $1::jsonb, 60 + random() * $3) FROM generate_series(1, $2)",
        json.dumps({"steps": [{"kind": "compute", "repeat": "safe", "ms": 10}]}), n, spread)
    lg.event("inserted", n=n, seconds=round(now() - t0, 1))
    samples = []
    while True:
        row = await conn.fetchrow(
            "SELECT count(*) FILTER (WHERE state = 'running') AS running,"
            " count(*) FILTER (WHERE state = 'waiting') AS waiting,"
            " count(*) FILTER (WHERE state = 'waiting' AND due_at <= clock_timestamp()) AS overdue,"
            " extract(epoch FROM clock_timestamp() - min(due_at) FILTER (WHERE state = 'waiting'"
            " AND due_at <= clock_timestamp())) AS oldest_overdue_s FROM queue")
        samples.append({"t": round(now() - t0, 1), **{k: (float(v) if v is not None else None)
                                                      for k, v in row.items()}})
        if row["waiting"] == 0 and row["running"] == 0:
            break
        await asyncio.sleep(5)
    before_due = [s for s in samples if s["t"] < 55]
    res = {"n": n, "spread_s": spread,
           "occupied_slots_before_first_due_max": max(s["running"] for s in before_due),
           "samples_before_first_due": len(before_due),
           "wake_up_latency": await latency(conn, "waiting", "waiting"),
           "max_overdue_backlog": max(s["overdue"] for s in samples),
           "samples": samples}
    res.update(await verify("waiting"))
    await conn.close()
    lg.save(res)


async def throughput(minutes: float, rate: float, open_txn: bool) -> None:
    name = f"throughput-{int(minutes)}min{'-opentxn' if open_txn else ''}"
    lg = Log(name)
    down()
    up()
    await reset_state()
    conn = await connect()
    holder = None
    if open_txn:
        # Holds the visibility horizon for the whole run (spec: open transaction 15 min).
        holder = await connect()
        await holder.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        await holder.fetchval("SELECT count(*) FROM runs")
        lg.event("open_transaction_started")
    load_task = asyncio.create_task(load(name, rate, None, minutes * 60, lambda: DEF_FAST))
    t0 = now()
    samples = []
    while not load_task.done():
        row = await conn.fetchrow(
            "SELECT (SELECT extract(epoch FROM clock_timestamp() - min(due_at)) FROM queue"
            "  WHERE state IN ('queued','waiting') AND due_at <= clock_timestamp()) AS queue_age_s,"
            " (SELECT count(*) FROM queue) AS queue_rows,"
            " pg_total_relation_size('queue') AS queue_bytes,"
            " (SELECT n_dead_tup FROM pg_stat_user_tables WHERE relname = 'queue') AS dead,"
            " (SELECT count(*) FROM journal WHERE note IN ('advanced','done')"
            "  AND at > clock_timestamp() - interval '10 s') AS steps_10s")
        samples.append({"t": round(now() - t0, 1),
                        **{k: (float(v) if v is not None else None) for k, v in row.items()}})
        await asyncio.sleep(10)
    sent = load_task.result()
    if holder is not None:
        await holder.execute("ROLLBACK")
        await holder.close()
    settle_s = await settle(name, 300)
    steady = [s for s in samples if s["t"] >= 60]
    res = {"rate_runs_per_s": rate, "steps_per_run": 2, "minutes": minutes, "sent": sent,
           "open_transaction": open_txn, "settle_seconds": round(settle_s, 1),
           "steps_per_s_mean": round(statistics.mean(s["steps_10s"] for s in steady) / 10, 2),
           "steps_per_s_min_10s": round(min(s["steps_10s"] for s in steady) / 10, 2),
           "queue_age_s_max": max((s["queue_age_s"] or 0) for s in steady),
           "queue_bytes_first_steady": steady[0]["queue_bytes"],
           "queue_bytes_last": steady[-1]["queue_bytes"],
           "queue_bytes_max": max(s["queue_bytes"] for s in steady),
           "trigger_to_start": await latency(conn, name, "queued"),
           "samples": samples}
    res.update(await verify(name))
    await conn.close()
    lg.save(res)


async def nonotify(minutes: float) -> None:
    lg = Log("nonotify")
    down()
    up(env={"DISABLE_LISTEN": "1"})
    await reset_state()
    sent = await load("nonotify", 10, None, minutes * 60, lambda: DEF_FAST)
    await settle("nonotify", 120)
    conn = await connect()
    res = {"sent": sent, "listen": False, "trigger_to_start": await latency(conn, "nonotify",
                                                                            "queued")}
    res.update(await verify("nonotify"))
    await conn.close()
    lg.save(res)


async def failover(standby: bool) -> None:
    name = "failover-standby" if standby else "failover-no-standby"
    lg = Log(name)
    down()
    env = {"SCHEDULE_EVERY_S": "5"}
    up(env=env, services=[s for s in SERVICES if standby or s != "control-2"])
    await reset_state()
    conn = await connect()
    await asyncio.sleep(3)
    load_task = asyncio.create_task(load(name, 20, None, 240, lambda: DEF_FAST))
    await asyncio.sleep(60)
    epoch, holder = await leader(conn)
    snap = await running_on(conn, None)
    t_kill = now()
    lg.event("kill_leader", target=holder, epoch=epoch, running=len(snap["repeatable"]))
    sh("docker", "kill", "-s", "KILL", cname(holder or "control-1"))
    restarted = None
    if not standby:
        await asyncio.sleep(10)
        sh("docker", "start", cname(holder or "control-1"))
        restarted = now()
        lg.event("restarted", target=holder)
    while (await leader(conn))[0] == epoch:
        await asyncio.sleep(0.1)
    takeover = now() - t_kill
    lg.event("new_leader", epoch=(await leader(conn))[0], holder=(await leader(conn))[1],
             seconds=round(takeover, 2))
    first_claim = await conn.fetchval(
        "SELECT extract(epoch FROM min(at)) FROM journal WHERE note = 'claimed'"
        " AND at > to_timestamp($1)", t_kill)
    while first_claim is None:
        await asyncio.sleep(0.2)
        first_claim = await conn.fetchval(
            "SELECT extract(epoch FROM min(at)) FROM journal WHERE note = 'claimed'"
            " AND at > to_timestamp($1)", t_kill)
    netcut = {}
    if standby:
        sh("docker", "start", cname(holder or "control-1"))
        await asyncio.sleep(30)
        epoch2, holder2 = await leader(conn)
        t_cut = now()
        lg.event("netcut_leader", target=holder2, epoch=epoch2)
        sh("docker", "network", "disconnect", f"{PROJECT}_data", cname(holder2 or "control-2"))
        while (await leader(conn))[0] == epoch2:
            await asyncio.sleep(0.1)
        netcut = {"takeover_s": round(now() - t_cut, 2), "new_holder": (await leader(conn))[1]}
        lg.event("netcut_takeover", **netcut)
        await asyncio.sleep(20)
        sh("docker", "network", "connect", f"{PROJECT}_data", cname(holder2 or "control-2"))
        netcut["claim_gap_s"] = await claim_gaps(conn, t_cut - 5, now())
    await load_task
    settle_s = await settle(name, 240)
    ticks = [float(r[0]) for r in await conn.fetch(
        "SELECT split_part(schedule_key, '@', 2)::float8 FROM runs WHERE schedule_key IS NOT NULL"
        " ORDER BY 1")]
    keys = await conn.fetchval("SELECT count(*) - count(DISTINCT schedule_key) FROM runs"
                               " WHERE schedule_key IS NOT NULL")
    gaps = [b - a for a, b in zip(ticks, ticks[1:], strict=False) if b - a != 5]
    res = {"standby": standby,
           "takeover_s": round(takeover, 2),
           "assignment_resumed_after_kill_s": round(float(first_claim) - t_kill, 2),
           "assignment_resumed_after_restart_s": (round(float(first_claim) - restarted, 2)
                                                  if restarted else None),
           "claim_gap_around_kill_s": await claim_gaps(conn, t_kill - 5, t_kill + 60),
           "netcut": netcut, "settle_seconds": round(settle_s, 1),
           "schedule_ticks": len(ticks), "schedule_duplicate_ticks": keys,
           "schedule_gaps": gaps}
    res.update(await verify(name))
    res["schedule_runs"] = await conn.fetchval(
        "SELECT count(*) FROM runs WHERE release = 'schedule' AND state = 'succeeded'")
    await conn.close()
    lg.save(res)


async def upgrade() -> None:
    """Rolling upgrade v1 -> v2 (changed state format, protocol) under load."""
    lg = Log("upgrade")
    down()
    up()
    await reset_state()
    conn = await connect()
    waiting_def = {"steps": [{"kind": "sink", "repeat": "idempotent", "ms": 20},
                             {"kind": "wait", "s": 90},
                             {"kind": "sink", "repeat": "at_most_once", "ms": 20},
                             {"kind": "compute", "repeat": "safe", "ms": 20}]}
    await conn.execute("SELECT enqueue_run('upgrade', $1::jsonb, 0) FROM generate_series(1, 300)",
                       json.dumps(waiting_def))
    load_task = asyncio.create_task(load("upgrade", 10, None, 300, lambda: DEF_MAIN))
    t0 = now()
    await asyncio.sleep(30)
    epoch, holder = await leader(conn)
    standby = "control-2" if holder == "control-1" else "control-1"
    var = "CONTROL2_VERSION" if standby == "control-2" else "CONTROL_VERSION"
    lg.event("replace_standby_with_v2", target=standby)
    dc("up", "-d", "--no-deps", "--wait", standby, env={var: "2"})
    await asyncio.sleep(5)
    lg.event("stop_v1_leader", target=holder, epoch=epoch)
    t_stop = now()
    dc("stop", "-t", "30", holder or "control-1")
    while (await leader(conn))[0] == epoch:
        await asyncio.sleep(0.1)
    lg.event("v2_leader", holder=(await leader(conn))[1], seconds=round(now() - t_stop, 2))
    await asyncio.sleep(20)
    for w, var in (("worker-1", "WORKER1_VERSION"), ("worker-2", "WORKER2_VERSION")):
        t_w = now()
        envs = {var: "2", "CONTROL2_VERSION": "2", "CONTROL_VERSION": "2"}
        if w == "worker-2":
            envs["WORKER1_VERSION"] = "2"
        dc("up", "-d", "--no-deps", "--wait", w, env=envs)
        lg.event("worker_replaced", target=w, seconds=round(now() - t_w, 1))
        await asyncio.sleep(20)
    dc("up", "-d", "--no-deps", "--wait", holder or "control-1",
       env={"CONTROL_VERSION": "2", "CONTROL2_VERSION": "2", "WORKER1_VERSION": "2",
            "WORKER2_VERSION": "2"})
    lg.event("old_leader_back_as_v2", target=holder)
    await load_task
    settle_s = await settle("upgrade", 300)
    res = {"interruption_max_claim_gap_s": await claim_gaps(conn, t0, now()),
           "settle_seconds": round(settle_s, 1)}
    res.update(await verify("upgrade"))
    res["waiting_runs_from_v1"] = 300
    await conn.close()
    lg.save(res)


async def workerkill() -> None:
    """NF-07: SIGKILL a worker that holds repeatable steps; time to their restart."""
    lg = Log("workerkill")
    down()
    up()
    await reset_state()
    conn = await connect()
    slow = {"steps": [{"kind": "sink", "repeat": "idempotent", "ms": 4000},
                      {"kind": "compute", "repeat": "safe", "ms": 4000}]}
    load_task = asyncio.create_task(load("workerkill", 8, None, 240, lambda: slow))
    recov: list[dict[str, Any]] = []
    for i, target in enumerate(["worker-1", "worker-2", "worker-1"]):
        await asyncio.sleep(40 if i == 0 else 60)
        snap = await running_on(conn, target)
        t_ev = now()
        lg.event("kill", target=target, repeatable_in_flight=len(snap["repeatable"]))
        sh("docker", "kill", "-s", "KILL", cname(target))
        await asyncio.sleep(5)
        sh("docker", "start", cname(target))
        await asyncio.sleep(50)
        recov += await recovery_times(conn, t_ev, snap["repeatable"])
    await load_task
    settle_s = await settle("workerkill", 240)
    restart = [r["restart_s"] for r in recov]
    res = {"tasks_measured": len(recov), "restart_s_max": max(restart, default=None),
           "restart_s_p50": sorted(restart)[len(restart) // 2] if restart else None,
           "recovery": recov, "settle_seconds": round(settle_s, 1)}
    res.update(await verify("workerkill"))
    await conn.close()
    lg.save(res)


async def notifylock() -> None:
    """Does a committing NOTIFY serialize other committing NOTIFY transactions?"""
    lg = Log("notifylock")
    down()
    up(services=["db"])
    conn = await connect()
    await conn.execute("CREATE TABLE IF NOT EXISTS t (x int)")
    await conn.close()

    # "select1" has the same number of round trips as "notify" and isolates
    # the cost of the NOTIFY itself from the cost of the extra statement.
    second = {"plain": None, "select1": "SELECT 1", "notify": "SELECT pg_notify('ch', 'x')"}

    async def writer(mode: str, seconds: float) -> int:
        c = await connect()
        n, end = 0, now() + seconds
        while now() < end:
            async with c.transaction():
                await c.execute("INSERT INTO t VALUES (1)")
                if second[mode]:
                    await c.execute(second[mode])
            n += 1
        await c.close()
        return n

    listener = await connect()
    await listener.add_listener("ch", lambda *_: None)
    res: dict[str, Any] = {"writers": 16, "seconds_per_mode": 20}
    for mode in ("plain", "select1", "notify"):
        counts = await asyncio.gather(*(writer(mode, 20) for _ in range(16)))
        res["commits_per_s_" + mode] = round(sum(counts) / 20, 1)
    await listener.close()
    res["pg_version"] = sh("docker", "exec", cname("db"), "postgres", "--version").strip()
    lg.save(res)


def main() -> None:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("disturb")
    d.add_argument("--label", required=True)
    w = sub.add_parser("waiting")
    w.add_argument("--n", type=int, default=100000)
    w.add_argument("--spread", type=float, default=900)
    t = sub.add_parser("throughput")
    t.add_argument("--minutes", type=float, default=15)
    t.add_argument("--rate", type=float, default=20)
    t.add_argument("--open-txn", action="store_true")
    n = sub.add_parser("nonotify")
    n.add_argument("--minutes", type=float, default=2)
    f = sub.add_parser("failover")
    f.add_argument("--no-standby", action="store_true")
    sub.add_parser("upgrade")
    sub.add_parser("notifylock")
    sub.add_parser("workerkill")
    sub.add_parser("down")
    a = p.parse_args()
    random.seed(20261115)
    if a.cmd == "disturb":
        asyncio.run(disturb(a.label))
    elif a.cmd == "waiting":
        asyncio.run(waiting(a.n, a.spread))
    elif a.cmd == "throughput":
        asyncio.run(throughput(a.minutes, a.rate, a.open_txn))
    elif a.cmd == "nonotify":
        asyncio.run(nonotify(a.minutes))
    elif a.cmd == "failover":
        asyncio.run(failover(not a.no_standby))
    elif a.cmd == "upgrade":
        asyncio.run(upgrade())
    elif a.cmd == "workerkill":
        asyncio.run(workerkill())
    elif a.cmd == "notifylock":
        asyncio.run(notifylock())
    else:
        down()


if __name__ == "__main__":
    main()
