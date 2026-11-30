"""Spike (f) harness. Runs every scenario once and writes raw JSON results.

Usage: uv run --locked python -m flowspike.harness --run 1 [--only A,B]
Results: docs/m0/raw/f/run-<n>/<scenario>.json
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import statistics
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import paho.mqtt.client as mqtt

from flowspike import common, conformance
from flowspike.infra import Proc, kill_broker, q, qv, reset_db, start_broker, wait_http
from flowspike.mqtt_provider import EventBuffer

RAW = Path(__file__).resolve().parents[3] / "docs" / "m0" / "raw" / "f"
TAG = uuid.uuid4().hex[:6]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Setup helpers
# ---------------------------------------------------------------------------
class Stack:
    def __init__(self) -> None:
        self.ingress = Proc("ingress", "flowspike.ingress")
        self.control = Proc("control", "flowspike.control")
        self.edge = Proc("edge", "flowspike.edge")
        self.others: list[Proc] = []

    def up(self) -> Stack:
        run(reset_db())
        for p in (self.ingress, self.control, self.edge):
            p.start()
        wait_http(common.INGRESS)
        wait_http(common.CONTROL)
        wait_http(common.EDGE)
        return self

    def add(self, proc: Proc) -> Proc:
        self.others.append(proc)
        return proc.start()

    def down(self) -> None:
        for p in [*self.others, self.ingress, self.control, self.edge]:
            p.stop()


def add_sub(sub_id: str, delivery: str, config: dict[str, Any], provider: str = "mqtt",
            holder: str | None = None) -> None:
    async def go() -> None:
        await q(
            "INSERT INTO subscriptions (id, provider, trigger, delivery, config, lease_instance, "
            "lease_epoch, lease_expires) VALUES ($1, $2, $3, $4, $5, $6, $7, "
            "CASE WHEN $6::text IS NULL THEN NULL ELSE now() + interval '1 day' END)",
            sub_id, provider, "message" if delivery == "stream" else "new_rows", delivery,
            json.dumps(config), holder, 1 if holder else 0,
        )
    run(go())


def wait_until(pred: Callable[[], bool], timeout: float, step: float = 0.25) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return pred()


def runs_per_key(sub: str, key: str = "n") -> dict[str, int]:
    rows = run(q(
        "SELECT e.envelope->'data'->'payload'->>$2 AS k, count(r.pk) AS c FROM events e "
        "JOIN runs r ON r.event_pk = e.pk WHERE e.subscription = $1 GROUP BY 1", sub, key,
    ))
    return {r["k"]: r["c"] for r in rows}


def ev(i: Any, source: str = "urn:spike:harness", data: Any = None) -> dict[str, Any]:
    return {"specversion": "1.0", "id": str(i), "source": source, "type": "x.spike.v1",
            "data": data if data is not None else {"i": i}}


def post(sub: str, epoch: int, events: list[dict[str, Any]], instance: str = "h1",
         position: str | None = None, timeout: float = 10) -> httpx.Response:
    return httpx.post(
        f"{common.INGRESS}/provider/v1/events", headers={"flow-provider-instance": instance},
        json={"subscription": sub, "epoch": epoch, "events": events, "position": position},
        timeout=timeout,
    )


class Publisher:
    """QoS 1 publisher that survives broker restarts (paho resends unacked)."""

    def __init__(self) -> None:
        self.c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"pub-{TAG}-"
                             + uuid.uuid4().hex[:4], clean_session=False)
        self.c.reconnect_delay_set(1, 2)
        self.c.max_queued_messages_set(0)
        self.c.connect(common.MQTT_HOST, common.MQTT_PORT, keepalive=10)
        self.c.loop_start()
        self.infos: list[mqtt.MQTTMessageInfo] = []

    def pub(self, topic: str, payload: dict[str, Any]) -> None:
        # The source holds its messages while the broker is away, as a QoS 1
        # device with a persistent session would.
        end = time.time() + 60
        while not self.c.is_connected() and time.time() < end:
            time.sleep(0.05)
        self.infos.append(self.c.publish(topic, json.dumps(payload), qos=1))

    def series(self, topic: str, n: int, rate: float, start: int = 0) -> threading.Thread:
        def go() -> None:
            for i in range(start, start + n):
                self.pub(topic, {"n": i})
                time.sleep(1 / rate)
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t

    def wait_all(self, timeout: float = 60) -> bool:
        end = time.time() + timeout
        for info in self.infos:
            while info.rc == mqtt.MQTT_ERR_SUCCESS and not info.is_published() and time.time() < end:
                time.sleep(0.05)
        return all(i.rc == mqtt.MQTT_ERR_SUCCESS and i.is_published() for i in self.infos)

    def close(self) -> None:
        self.c.loop_stop()
        self.c.disconnect()


def exactly_once(counts: dict[str, int], expected: int) -> dict[str, Any]:
    keys = {str(i) for i in range(expected)}
    return {
        "expected": expected,
        "distinct_with_run": len(set(counts) & keys),
        "missing": sorted(keys - set(counts), key=int)[:20],
        "duplicates": {k: v for k, v in counts.items() if v != 1},
        "ok": set(counts) == keys and all(v == 1 for v in counts.values()),
    }


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------
def s_ingress_kill(stack: Stack) -> dict[str, Any]:
    """AR-53: SIGKILL of flow-ingress between receipt and answer; GW-55 latency."""
    sub = f"a-{TAG}"
    add_sub(sub, "stream", {"rate_per_s": 10000, "rate_burst": 10000}, holder="h1")
    trials = []
    for i in range(20):
        fault = "ingress_kill_after_commit" if i % 2 else "ingress_kill_before_commit"
        run(q("INSERT INTO faults VALUES ($1, 1) ON CONFLICT (name) DO UPDATE SET remaining=1",
              fault))
        first = None
        try:
            first = post(sub, 1, [ev(f"k{i}")]).status_code
        except httpx.TransportError as exc:
            first = type(exc).__name__
        stack.ingress.p.wait()  # type: ignore[union-attr]
        stack.ingress.start()
        wait_http(common.INGRESS)
        status = post(sub, 1, [ev(f"k{i}")]).json()["results"][0]["status"]
        stored = run(qv("SELECT count(*) FROM events WHERE event_id = $1", f"k{i}"))
        runs = run(qv("SELECT count(*) FROM runs r JOIN events e ON e.pk = r.event_pk "
                      "WHERE e.event_id = $1", f"k{i}"))
        trials.append({"fault": fault, "first": first, "retry_status": status,
                       "stored": stored, "runs": runs})
    lat = []
    for i in range(1000):
        t0 = time.perf_counter()
        r = post(sub, 1, [ev(f"l{i}")])
        lat.append(time.perf_counter() - t0)
        assert r.json()["results"][0]["status"] == "accepted"
    lat.sort()
    return {
        "trials": trials,
        "ok": all(t["stored"] == 1 and t["runs"] == 1 for t in trials),
        "ack_latency_s": {"n": len(lat), "p50": statistics.median(lat),
                          "p95": lat[int(0.95 * len(lat)) - 1], "max": lat[-1]},
    }


def s_stream_restart(stack: Stack) -> dict[str, Any]:
    """AR-54/OP-105 stream: SIGKILL provider, then SIGKILL broker, during a stream."""
    sub = f"b-{TAG}"
    topic = f"spike/{TAG}/b"
    add_sub(sub, "stream", {"topic": topic, "event_id": "payload_field", "event_id_field": "n",
                            "rate_per_s": 1000, "rate_burst": 1000})
    m1 = stack.add(Proc("mqtt-b1", "flowspike.mqtt_provider", {"SPIKE_F_INSTANCE": f"b1-{TAG}"}))
    wait_until(lambda: run(qv("SELECT lease_instance FROM subscriptions WHERE id=$1", sub))
               is not None, 10)
    time.sleep(2)
    pub = Publisher()
    n = 400
    t = pub.series(topic, n, rate=40)
    time.sleep(2.5)
    m1.kill()
    time.sleep(1.5)
    m1.start()
    time.sleep(3)
    t_broker = kill_broker()
    time.sleep(2)
    start_broker()
    t.join()
    published = pub.wait_all(60)
    wait_until(lambda: len(runs_per_key(sub)) >= n, 60)
    time.sleep(3)
    pub.close()
    result = exactly_once(runs_per_key(sub), n)
    return {"published_acked_by_broker": published, "broker_killed_at": t_broker, **result}


def s_event_ids(stack: Stack) -> dict[str, Any]:
    """AR-52/AR-64: duplicate publish and broker redelivery after session loss."""
    out: dict[str, Any] = {}
    for strategy in ("payload_field", "content_hash", "assigned"):
        sub = f"c-{strategy[:4]}-{TAG}"
        topic = f"spike/{TAG}/c/{strategy}"
        add_sub(sub, "stream", {"topic": topic, "event_id": strategy, "event_id_field": "n"})
    inst = Proc("mqtt-c", "flowspike.mqtt_provider", {"SPIKE_F_INSTANCE": f"c1-{TAG}"})
    stack.add(inst)
    time.sleep(4)
    pub = Publisher()
    for strategy in ("payload_field", "content_hash", "assigned"):
        topic = f"spike/{TAG}/c/{strategy}"
        pub.pub(topic, {"n": 1})
        pub.pub(topic, {"n": 1})  # the source sends the same message twice
    pub.wait_all()
    time.sleep(3)
    for strategy in ("payload_field", "content_hash", "assigned"):
        out[f"duplicate_publish_runs_{strategy}"] = runs_per_key(f"c-{strategy[:4]}-{TAG}")
    # Repetition from the provider buffer: flow-ingress dies after its commit and
    # before its answer; the provider retries the buffered event with the same id.
    for strategy in ("assigned", "payload_field"):
        run(q("INSERT INTO faults VALUES ('ingress_kill_after_commit', 1) "
              "ON CONFLICT (name) DO UPDATE SET remaining = 1"))
        pub.pub(f"spike/{TAG}/c/{strategy}", {"n": 3})
        pub.wait_all()
        stack.ingress.p.wait(timeout=20)  # type: ignore[union-attr]
        stack.ingress.start()
        wait_http(common.INGRESS)
        time.sleep(4)
        out[f"buffer_retry_after_ingress_kill_runs_{strategy}"] = runs_per_key(
            f"c-{strategy[:4]}-{TAG}")
    # Redelivery by the broker: the provider dies after Flow's answer, before the
    # ack. One strategy at a time; the next process receives the redelivery.
    inst.kill()
    for strategy in ("payload_field", "content_hash", "assigned"):
        sub = f"c-{strategy[:4]}-{TAG}"
        die = Proc(f"mqtt-c-die-{strategy}", "flowspike.mqtt_provider",
                   {"SPIKE_F_INSTANCE": f"c1-{TAG}", "SPIKE_F_MQTT_DIE_BEFORE_ACK": sub})
        stack.add(die)
        time.sleep(3)
        pub.pub(f"spike/{TAG}/c/{strategy}", {"n": 2})
        pub.wait_all()
        die.p.wait(timeout=30)  # type: ignore[union-attr]
    inst.start()
    time.sleep(6)
    pub.close()
    for strategy in ("payload_field", "content_hash", "assigned"):
        out[f"redelivery_runs_{strategy}"] = runs_per_key(f"c-{strategy[:4]}-{TAG}")
    out["ok"] = (
        out["redelivery_runs_payload_field"].get("2") == 1
        and out["redelivery_runs_content_hash"].get("2") == 1
        and out["duplicate_publish_runs_payload_field"].get("1") == 1
        and out["buffer_retry_after_ingress_kill_runs_assigned"].get("3") == 1
    )
    return out


def s_poll(stack: Stack) -> dict[str, Any]:
    """AR-54/GW-57 pull: worker killed after a page and repeatedly during delivery."""
    sql = stack.add(Proc("sql", "flowspike.sql_provider"))
    wait_http(common.SQL_PROVIDER)
    sub = f"d-{TAG}"

    async def rows(n: int) -> None:
        import asyncpg  # noqa: PLC0415

        conn = await asyncpg.connect(common.TARGET_DSN)
        await conn.executemany("INSERT INTO items (val) VALUES ($1)", [(f"v{i}",) for i in range(n)])
        await conn.close()

    run(rows(1200))
    add_sub(sub, "pull", {"provider_url": common.SQL_PROVIDER, "table": "items",
                          "poll_interval": 5, "rate_per_s": 10000, "rate_burst": 10000},
            provider="sql")
    w1 = stack.add(Proc("worker-die", "flowspike.worker", {"SPIKE_F_WORKER_KILL_AFTER_POLL": "1"}))
    w1.p.wait(timeout=30)  # type: ignore[union-attr]
    after_kill_after_poll = run(qv("SELECT count(*) FROM runs WHERE subscription = $1", sub))
    w2 = stack.add(Proc("worker-die2", "flowspike.worker",
                        {"SPIKE_F_WORKER_KILL_AFTER_CHUNK": "1"}))
    w2.p.wait(timeout=40)  # type: ignore[union-attr]
    after_kill_mid_page = run(qv("SELECT count(*) FROM runs WHERE subscription = $1", sub))
    pos_mid_page = run(qv("SELECT position FROM subscriptions WHERE id = $1", sub))
    stack.add(Proc("worker", "flowspike.worker"))
    wait_until(lambda: run(qv("SELECT count(*) FROM runs WHERE subscription=$1", sub)) >= 1200, 60)
    run(rows(1500))
    wait_until(lambda: run(qv("SELECT count(*) FROM runs WHERE subscription=$1", sub)) >= 2700, 60)
    time.sleep(6)  # one more poll interval: nothing new must arrive
    rows_runs = run(q(
        "SELECT (e.envelope->'data'->>'id')::int AS id, count(r.pk) AS c FROM events e "
        "JOIN runs r ON r.event_pk = e.pk WHERE e.subscription = $1 GROUP BY 1", sub))
    counts = {r["id"]: r["c"] for r in rows_runs}
    pos = run(qv("SELECT position FROM subscriptions WHERE id = $1", sub))
    return {
        "rows": 2700, "runs_after_kill_after_poll": after_kill_after_poll,
        "runs_after_kill_mid_page": after_kill_mid_page,
        "position_after_kill_mid_page": pos_mid_page,
        "distinct_rows_with_run": len(counts),
        "missing": sorted(set(range(1, 2701)) - set(counts))[:20],
        "duplicates": {k: v for k, v in counts.items() if v != 1},
        "ok": set(counts) == set(range(1, 2701)) and all(v == 1 for v in counts.values()),
        "final_position": pos, "final_position_bytes": len(pos or ""),
        "page_size": common.POLL_PAGE, "default_interval_s": common.POLL_INTERVAL_SECONDS,
        "test_interval_s": 5,
        "position_and_events_one_transaction": "by construction: ingress.events() commits "
        "events, runs and position in one transaction",
    }


def s_takeover(stack: Stack) -> dict[str, Any]:
    """AR-63/OP-06/GW-29: two instances, SIGKILL the holder."""
    sub = f"e-{TAG}"
    topic = f"spike/{TAG}/e"
    add_sub(sub, "stream", {"topic": topic, "event_id": "payload_field", "event_id_field": "n"})
    i1 = stack.add(Proc("mqtt-e1", "flowspike.mqtt_provider", {"SPIKE_F_INSTANCE": f"e1-{TAG}"}))
    wait_until(lambda: run(qv("SELECT lease_instance FROM subscriptions WHERE id=$1", sub))
               is not None, 10)
    i2 = stack.add(Proc("mqtt-e2", "flowspike.mqtt_provider", {"SPIKE_F_INSTANCE": f"e2-{TAG}"}))
    time.sleep(2)
    holder, epoch = run(q("SELECT lease_instance, lease_epoch FROM subscriptions WHERE id=$1",
                          sub))[0]
    victim = i1 if holder == f"e1-{TAG}" else i2
    pub = Publisher()
    n = 120
    t = pub.series(topic, n, rate=2)
    time.sleep(10)
    t_kill = victim.kill()
    t.join()
    pub.wait_all()
    wait_until(lambda: len(runs_per_key(sub)) >= n, 60)
    time.sleep(2)
    pub.close()
    new = run(q("SELECT instance, epoch, extract(epoch FROM at) AS at FROM lease_log "
                "WHERE subscription=$1 AND epoch > $2 ORDER BY epoch LIMIT 1", sub, epoch))
    first_new = run(qv("SELECT extract(epoch FROM min(received_at)) FROM events "
                       "WHERE subscription=$1 AND epoch > $2", sub, epoch))
    stale = post(sub, epoch, [ev(f"stale-{TAG}", source=f"urn:flow:provider:mqtt:{sub}")],
                 instance=holder).json()["results"][0]
    return {
        "holder": holder, "old_epoch": epoch,
        "new_lease": dict(new[0]) if new else None,
        "assignment_after_kill_s": (float(new[0]["at"]) - t_kill) if new else None,
        "first_event_from_new_instance_after_kill_s":
            (float(first_new) - t_kill) if first_new else None,
        "stale_delivery_result": stale,
        **exactly_once(runs_per_key(sub), n),
    }


def s_backpressure(stack: Stack) -> dict[str, Any]:
    """AR-55/GW-54/GW-56: 429 with Retry-After, provider holds, no loss."""
    sub = f"f-{TAG}"
    topic = f"spike/{TAG}/f"
    add_sub(sub, "stream", {"topic": topic, "event_id": "payload_field", "event_id_field": "n",
                            "backlog_limit": 50, "rate_per_s": 1000, "rate_burst": 1000})
    run(q("INSERT INTO settings VALUES ('consumer_rate', '0') "
          "ON CONFLICT (name) DO UPDATE SET value = '0'"))
    m = stack.add(Proc("mqtt-f", "flowspike.mqtt_provider", {"SPIKE_F_INSTANCE": f"f1-{TAG}"}))
    time.sleep(4)
    pub = Publisher()
    n = 300
    pub.series(topic, n, rate=100).join()
    pub.wait_all()
    time.sleep(8)
    held = len(runs_per_key(sub))
    run(q("UPDATE settings SET value = '40' WHERE name = 'consumer_rate'"))
    wait_until(lambda: len(runs_per_key(sub)) >= n, 90)
    time.sleep(2)
    pub.close()
    log = (Path(__file__).resolve().parent.parent / "out" / "logs" / "mqtt-f.log").read_text()
    retry_after = [json.loads(line)["retry_after"] for line in log.splitlines()
                   if '"429"' in line and f"f1-{TAG}" in line]
    run(q("DELETE FROM settings WHERE name = 'consumer_rate'"))
    m.stop()
    buf = EventBuffer()
    for i in range(1000):
        buf.put(i)
    full_by_count = buf.full()
    aged = EventBuffer()
    aged.put(1)
    aged.items.queue[0] = (time.monotonic() - 601, 1)
    return {
        "runs_while_backlog_full": held, "count_429": len(retry_after),
        "retry_after_values": sorted(set(retry_after)),
        "buffer_full_at_1000_events": full_by_count, "buffer_full_after_600s": aged.full(),
        **exactly_once(runs_per_key(sub), n),
    }


def s_rate(stack: Stack) -> dict[str, Any]:
    """GW-53: 2/s sustained, 200 in 10 s accepted; above is 429."""
    sub = f"g-{TAG}"
    add_sub(sub, "stream", {}, holder="h1")
    burst = [post(sub, 1, [ev(f"g{b}-{i}") for i in range(10)]).status_code for b in range(20)]
    over = post(sub, 1, [ev(f"g-over-{i}") for i in range(10)])
    time.sleep(1)
    sustained = []
    for i in range(60):
        sustained.append(post(sub, 1, [ev(f"s{i}")]).status_code)
        time.sleep(0.5)
    return {
        "burst_200_statuses": sorted(set(burst)), "burst_200_accepted": burst.count(200) * 10,
        "next_10_status": over.status_code, "next_10_retry_after": over.headers.get("retry-after"),
        "sustained_2_per_s_30s_statuses": sorted(set(sustained)),
        "ok": set(burst) == {200} and over.status_code == 429 and set(sustained) == {200},
    }


def s_heartbeat(stack: Stack) -> dict[str, Any]:
    """GW-58: heartbeat 15 s, disturbed after 3 misses."""
    sub = f"h-{TAG}"
    add_sub(sub, "stream", {"topic": f"spike/{TAG}/h", "event_id": "content_hash"})
    inst = stack.add(Proc("mqtt-h", "flowspike.mqtt_provider", {"SPIKE_F_INSTANCE": f"h1-{TAG}"}))
    seen: list[float] = []
    end = time.time() + 40
    while time.time() < end:
        v = run(qv("SELECT extract(epoch FROM last_seen) FROM provider_instances "
                   "WHERE instance_id=$1", f"h1-{TAG}"))
        if v is not None and (not seen or float(v) != seen[-1]):
            seen.append(float(v))
        time.sleep(0.2)
    intervals = [b - a for a, b in zip(seen, seen[1:], strict=False)]
    t_kill = inst.kill()
    wait_until(lambda: run(qv("SELECT disturbed_since FROM subscriptions WHERE id=$1", sub))
               is not None, 70)
    disturbed = run(qv("SELECT extract(epoch FROM disturbed_since) FROM subscriptions "
                       "WHERE id=$1", sub))
    return {
        "heartbeat_intervals_s": intervals,
        "max_heartbeat_interval_s": max(intervals) if intervals else None,
        "disturbed_after_last_heartbeat_s": float(disturbed) - seen[-1] if disturbed else None,
        "disturbed_after_kill_s": float(disturbed) - t_kill if disturbed else None,
    }


def _enqueue(body: dict[str, Any]) -> str:
    return str(httpx.post(f"{common.CONTROL}/internal/actions", json=body).json()["id"])


def _job(job_id: str) -> dict[str, Any]:
    row = run(q("SELECT state, result, attempts, history FROM action_jobs WHERE id=$1", job_id))[0]
    return {"state": row["state"], "result": json.loads(row["result"]) if row["result"] else None,
            "attempts": row["attempts"], "history": json.loads(row["history"])}


def _wait_state(job_id: str, states: set[str], timeout: float = 30) -> dict[str, Any]:
    wait_until(lambda: _job(job_id)["state"] in states, timeout)
    return _job(job_id)


async def _orders(ref: str) -> int:
    import asyncpg  # noqa: PLC0415

    conn = await asyncpg.connect(common.TARGET_DSN)
    try:
        return int(await conn.fetchval("SELECT count(*) FROM orders WHERE ref = $1", ref))
    finally:
        await conn.close()


def s_actions(stack: Stack) -> dict[str, Any]:
    """AR-57/AR-60: same key same answer; unclear effect; back channel; artifacts."""
    sql = stack.add(Proc("sql-i", "flowspike.sql_provider"))
    wait_http(common.SQL_PROVIDER)
    stack.add(Proc("worker-i", "flowspike.worker"))
    out: dict[str, Any] = {}
    ins = "INSERT INTO orders (ref) VALUES ('{}')"
    key = f"key-{TAG}"
    a = _enqueue({"provider": "sql", "action": "execute", "retry": "idempotent", "mode": "direct",
                  "idempotency_key": key,
                  "input": {"provider_url": common.SQL_PROVIDER, "sql": ins.format(f"a-{TAG}")}})
    b = _enqueue({"provider": "sql", "action": "execute", "retry": "idempotent", "mode": "direct",
                  "idempotency_key": key,
                  "input": {"provider_url": common.SQL_PROVIDER, "sql": ins.format(f"a-{TAG}")}})
    ja, jb = _wait_state(a, {"succeeded", "failed"}), _wait_state(b, {"succeeded", "failed"})
    out["same_key"] = {"first": ja["result"], "second": jb["result"],
                       "same_answer": ja["result"] == jb["result"],
                       "rows_written": run(_orders(f"a-{TAG}"))}
    # Unclear effect, at_most_once: provider dies after commit, before the answer.
    c = _enqueue({"provider": "sql", "action": "execute", "retry": "at_most_once",
                  "mode": "direct",
                  "input": {"provider_url": common.SQL_PROVIDER, "sql": ins.format(f"c-{TAG}"),
                            "_spike_fault": "die_after_commit"}})
    jc = _wait_state(c, {"needs_review", "succeeded", "failed"})
    sql.p.wait(timeout=10)  # type: ignore[union-attr]
    out["at_most_once_unclear"] = {**jc, "rows_written": run(_orders(f"c-{TAG}"))}
    sql.start()
    wait_http(common.SQL_PROVIDER)
    # Same fault, idempotent: retried with the same key, stored answer, one effect.
    d = _enqueue({"provider": "sql", "action": "execute", "retry": "idempotent", "mode": "direct",
                  "input": {"provider_url": common.SQL_PROVIDER, "sql": ins.format(f"d-{TAG}"),
                            "_spike_fault": "die_after_commit"}})
    time.sleep(2)
    if not sql.alive():
        sql.start()
    jd = _wait_state(d, {"needs_review", "succeeded", "failed"}, 40)
    out["idempotent_unclear"] = {**jd, "rows_written": run(_orders(f"d-{TAG}"))}
    # Back channel.
    dev = stack.add(Proc("device-die", "flowspike.edge_device",
                         {"SPIKE_F_INSTANCE": f"dev-{TAG}", "SPIKE_F_DEVICE_DIE_AFTER_PICKUP": "1"}))
    e = _enqueue({"provider": "sqlremote", "action": "execute", "retry": "at_most_once",
                  "mode": "backchannel", "input": {"sql": ins.format(f"e-{TAG}")}})
    dev.p.wait(timeout=30)  # type: ignore[union-attr]
    je = _wait_state(e, {"needs_review", "succeeded"}, 30)
    out["backchannel_abort_at_most_once"] = {**je, "rows_written": run(_orders(f"e-{TAG}"))}
    stack.add(Proc("device", "flowspike.edge_device", {"SPIKE_F_INSTANCE": f"dev2-{TAG}"}))
    f = _enqueue({"provider": "sqlremote", "action": "execute", "retry": "idempotent",
                  "mode": "backchannel", "input": {"sql": ins.format(f"f-{TAG}")}})
    jf = _wait_state(f, {"succeeded", "failed", "needs_review"}, 40)
    out["backchannel_roundtrip"] = {**jf, "rows_written": run(_orders(f"f-{TAG}"))}
    out["ok"] = (
        out["same_key"]["same_answer"] and out["same_key"]["rows_written"] == 1
        and jc["state"] == "needs_review" and jd["state"] == "succeeded"
        and out["idempotent_unclear"]["rows_written"] == 1
        and je["state"] == "needs_review" and jf["state"] == "succeeded"
    )
    return out


def s_artifacts(stack: Stack) -> dict[str, Any]:
    """AR-62: upload, reference in an event, fetch with token, foreign token rejected."""
    sub = f"l-{TAG}"
    add_sub(sub, "stream", {}, holder="h1")
    blob = hashlib.sha256(TAG.encode()).digest() * 40000  # 1.28 MB
    up = httpx.post(f"{common.INGRESS}/provider/v1/artifacts",
                    params={"subscription": sub, "sha256": hashlib.sha256(blob).hexdigest()},
                    headers={"flow-provider-instance": "h1"}, content=blob, timeout=30)
    ref = up.json()["ref"]
    bad = httpx.post(f"{common.INGRESS}/provider/v1/artifacts",
                     params={"subscription": sub, "sha256": "0" * 64},
                     headers={"flow-provider-instance": "h1"}, content=b"x")
    other = httpx.post(f"{common.INGRESS}/provider/v1/artifacts",
                       params={"subscription": sub, "sha256": hashlib.sha256(b"y").hexdigest()},
                       headers={"flow-provider-instance": "h1"}, content=b"y").json()["ref"]
    delivered = post(sub, 1, [ev(f"art-{TAG}", data={"artifact": up.json()})]).json()
    stored_ref = run(qv("SELECT envelope->'data'->'artifact'->>'ref' FROM events "
                        "WHERE event_id=$1", f"art-{TAG}"))
    url = f"{common.INGRESS}/provider/v1/artifacts/{ref}"
    good = httpx.get(url, headers={"authorization": "Bearer "
                                   + common.issue_artifact_token(ref, "exe-1", 60)})
    foreign = httpx.get(url, headers={"authorization": "Bearer "
                                      + common.issue_artifact_token(other, "exe-2", 60)})
    expired = httpx.get(url, headers={"authorization": "Bearer "
                                      + common.issue_artifact_token(ref, "exe-1", -1)})
    forged_body = base64.urlsafe_b64encode(json.dumps(
        {"ref": ref, "exe": "x", "exp": time.time() + 60}).encode()).decode()
    forged = httpx.get(url, headers={"authorization": f"Bearer {forged_body}.00"})
    none = httpx.get(url)
    return {
        "upload_status": up.status_code, "size": len(blob),
        "checksum_mismatch_status": bad.status_code,
        "event_result": delivered["results"][0]["status"], "ref_in_event": stored_ref == ref,
        "fetch_ok_status": good.status_code, "fetch_bytes_equal": good.content == blob,
        "foreign_token_status": foreign.status_code, "expired_token_status": expired.status_code,
        "forged_token_status": forged.status_code, "no_token_status": none.status_code,
        "ok": up.status_code == 201 and good.content == blob and foreign.status_code == 403
        and expired.status_code == 401 and forged.status_code == 401 and none.status_code == 401,
    }


def s_conformance(stack: Stack) -> dict[str, Any]:
    """AR-60: suite against the good provider and the reference provider with 10 violations."""
    stack.add(Proc("sql-j", "flowspike.sql_provider"))
    wait_http(common.SQL_PROVIDER)
    good = conformance.run_suite(common.SQL_PROVIDER, levels=("core", "pull"))
    found = {}
    for violation in conformance.VIOLATIONS:
        bad = Proc(f"bad-{violation}", "flowspike.bad_provider",
                   {"SPIKE_F_VIOLATION": violation})
        stack.add(bad)
        wait_http(common.BAD_PROVIDER)
        report = conformance.run_suite(common.BAD_PROVIDER, levels=("core", "pull"))
        failed = [c for c, r in report.items() if not r["pass"]]
        found[violation] = {"failed_checks": failed,
                            "detected": conformance.EXPECTED[violation] in failed}
        bad.stop()
        time.sleep(0.3)
    return {
        "good_provider_all_pass": all(r["pass"] for r in good.values()), "good_report": good,
        "violations": found, "detected": sum(v["detected"] for v in found.values()),
        "of": len(found),
    }


SCENARIOS: dict[str, Callable[[Stack], dict[str, Any]]] = {
    "A_ingress_kill": s_ingress_kill,
    "B_stream_restart": s_stream_restart,
    "C_event_ids": s_event_ids,
    "D_poll": s_poll,
    "E_takeover": s_takeover,
    "F_backpressure": s_backpressure,
    "G_rate": s_rate,
    "H_heartbeat": s_heartbeat,
    "I_actions": s_actions,
    "L_artifacts": s_artifacts,
    "J_conformance": s_conformance,
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=int, required=True)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    out = RAW / f"run-{args.run}"
    out.mkdir(parents=True, exist_ok=True)
    only = set(filter(None, args.only.split(",")))
    for name, fn in SCENARIOS.items():
        if only and name.split("_")[0] not in only:
            continue
        stack = Stack().up()
        t0 = time.time()
        try:
            result = fn(stack)
        except Exception as exc:  # noqa: BLE001 - record and continue with the next scenario
            result = {"error": repr(exc)}
        finally:
            stack.down()
        result["duration_s"] = round(time.time() - t0, 1)
        result["tag"] = TAG
        (out / f"{name}.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
        print(name, json.dumps({k: v for k, v in result.items()
                                if k in ("ok", "error", "detected", "duration_s")}), flush=True)


if __name__ == "__main__":
    main()
