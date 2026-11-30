"""Provider `mqtt` (spike), stream bridge. Stateless: subscriptions, configuration
and leases come from Flow (AR-56, AR-63); replay is carried by the broker
(persistent session per subscription, QoS 1). The broker message is acknowledged
only after Flow answered `accepted` or `duplicate` (AR-53). The event id follows
the subscription's strategy (AR-64).

One process is one instance: SPIKE_F_INSTANCE names it.
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import signal
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import paho.mqtt.client as mqtt

from flowspike import common

INSTANCE = os.environ.get("SPIKE_F_INSTANCE", "mqtt-" + uuid.uuid4().hex[:6])
# Spike fault: SIGKILL after Flow answered and before the broker ack (AR-64 test).
# Value: the subscription id whose next delivery triggers the fault.
DIE_BEFORE_ACK = os.environ.get("SPIKE_F_MQTT_DIE_BEFORE_ACK", "")
MANIFEST_DIGEST = "sha256:" + hashlib.sha256(b"spike-mqtt-manifest").hexdigest()


class EventBuffer:
    """Provider-side buffer per GW-56: at most 1,000 events or 10 minutes. When
    full, the provider stops taking from the source (no broker ack, so the broker
    keeps the rest) instead of dropping."""

    def __init__(self, max_events: int = common.PROVIDER_BUFFER_EVENTS,
                 max_age: float = common.PROVIDER_BUFFER_SECONDS) -> None:
        self.items: queue.Queue[tuple[float, Any]] = queue.Queue()
        self.max_events = max_events
        self.max_age = max_age

    def full(self) -> bool:
        if self.items.qsize() >= self.max_events:
            return True
        oldest = self.items.queue[0][0] if self.items.qsize() else time.monotonic()
        return time.monotonic() - oldest > self.max_age

    def put(self, item: Any) -> None:
        self.items.put((time.monotonic(), item))

    def get(self, timeout: float) -> Any:
        return self.items.get(timeout=timeout)[1]


@dataclass
class Bridge:
    sub_id: str
    epoch: int
    config: dict[str, Any]
    client: mqtt.Client | None = None
    # MQTT packet ids are per connection: an ack may only go to the connection
    # the message arrived on. Items from an older connection are dropped; the
    # broker redelivers them from the persistent session.
    generation: int = 0
    buffer: EventBuffer = field(default_factory=EventBuffer)
    stop: threading.Event = field(default_factory=threading.Event)


def event_id(cfg: dict[str, Any], msg: mqtt.MQTTMessage, payload: Any) -> str:
    strategy = cfg.get("event_id", "assigned")
    if strategy == "payload_field":
        return f"{msg.topic}:{payload[cfg['event_id_field']]}"
    if strategy == "content_hash":
        return hashlib.sha256(msg.topic.encode() + b"\0" + msg.payload).hexdigest()
    # assigned: given at first receipt, kept with the buffered event (memory only).
    return str(uuid.uuid4())


def deliver(http: httpx.Client, bridge: Bridge, item: dict[str, Any]) -> bool:
    """Deliver until Flow answers; return False when the lease is stale."""
    backoff = 1.0
    while not bridge.stop.is_set():
        try:
            resp = http.post(
                "/provider/v1/events", headers={"flow-provider-instance": INSTANCE},
                json={"subscription": bridge.sub_id, "epoch": bridge.epoch,
                      "events": [item["event"]]},
            )
        except httpx.TransportError:
            time.sleep(backoff)
            backoff = min(backoff * 2, 5.0)
            continue
        if resp.status_code == 429:  # noqa: PLR2004
            log("429", retry_after=resp.headers.get("retry-after"))
            time.sleep(int(resp.headers.get("retry-after", "1")))
            continue
        if resp.status_code != 200:  # noqa: PLR2004
            time.sleep(backoff)
            continue
        result = resp.json()["results"][0]
        if result.get("reason") == "stale_lease":
            log("stale_lease", sub=bridge.sub_id, epoch=bridge.epoch)
            return False
        return True
    return False


def log(event: str, **kw: Any) -> None:
    print(json.dumps({"t": time.time(), "instance": INSTANCE, "event": event, **kw}), flush=True)


def start_bridge(bridge: Bridge) -> None:
    cfg = bridge.config
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=f"flow-{bridge.sub_id}",
        clean_session=False, manual_ack=True,
    )

    def on_connect(c: mqtt.Client, _u: Any, _f: Any, _rc: Any, _p: Any) -> None:
        bridge.generation += 1
        log("mqtt_connected", sub=bridge.sub_id, generation=bridge.generation)
        c.subscribe(cfg["topic"], qos=int(cfg.get("qos", 1)))

    def on_message(_c: mqtt.Client, _u: Any, msg: mqtt.MQTTMessage) -> None:
        payload = json.loads(msg.payload)
        ev = {
            "specversion": "1.0", "id": event_id(cfg, msg, payload),
            "source": f"urn:flow:provider:mqtt:{bridge.sub_id}", "type": "x.mqtt.message.v1",
            "subject": msg.topic, "datacontenttype": "application/json",
            "flowsubscription": bridge.sub_id,
            "data": {"topic": msg.topic, "payload": payload, "retained": bool(msg.retain)},
        }
        bridge.buffer.put({"event": ev, "mid": msg.mid, "qos": msg.qos,
                           "generation": bridge.generation})

    client.on_connect = on_connect
    client.on_message = on_message
    client.reconnect_delay_set(1, 2)
    client.connect_async(common.MQTT_HOST, common.MQTT_PORT, keepalive=10)
    client.loop_start()
    bridge.client = client

    pump_http = httpx.Client(base_url=common.INGRESS, timeout=10)

    def pump() -> None:
        while not bridge.stop.is_set():
            try:
                item = bridge.buffer.get(timeout=0.5)
            except queue.Empty:
                continue
            if item["generation"] != bridge.generation:
                log("dropped_old_connection", id=item["event"]["id"])
                continue
            if not deliver(pump_http, bridge, item):
                stop_bridge(bridge)
                return
            if DIE_BEFORE_ACK == bridge.sub_id:
                os.kill(os.getpid(), signal.SIGKILL)
            # AR-53: the source is acknowledged only after Flow's answer.
            if item["generation"] != bridge.generation:
                continue
            client.ack(item["mid"], item["qos"])
            log("acked", id=item["event"]["id"])

    threading.Thread(target=pump, daemon=True).start()
    log("bridge_started", sub=bridge.sub_id, epoch=bridge.epoch)


def stop_bridge(bridge: Bridge) -> None:
    bridge.stop.set()
    if bridge.client is not None:
        bridge.client.disconnect()
        bridge.client.loop_stop()
    log("bridge_stopped", sub=bridge.sub_id, epoch=bridge.epoch)


def main() -> int:
    http = httpx.Client(base_url=common.INGRESS, timeout=10)
    while True:
        try:
            http.post("/provider/v1/sessions", headers={"flow-provider-instance": INSTANCE},
                      json={"provider": "mqtt", "manifest_digest": MANIFEST_DIGEST,
                            "contract_versions": ["1.0-alpha"]}).raise_for_status()
            break
        except httpx.HTTPError:
            time.sleep(1)
    log("session")
    bridges: dict[str, Bridge] = {}
    while True:
        known = ",".join(f"{b.sub_id}:{b.epoch}" for b in bridges.values() if not b.stop.is_set())
        try:
            resp = http.get(
                "/provider/v1/subscriptions",
                params={"wait": common.HEARTBEAT_SECONDS - 3, "known": known},
                headers={"flow-provider-instance": INSTANCE}, timeout=30,
            )
            subs = {s["id"]: s for s in resp.json()["subscriptions"]}
        except (httpx.HTTPError, ValueError):
            time.sleep(1)
            continue
        for sub_id, bridge in list(bridges.items()):
            if bridge.stop.is_set() or sub_id not in subs or subs[sub_id]["epoch"] != bridge.epoch:
                if not bridge.stop.is_set():
                    stop_bridge(bridge)
                del bridges[sub_id]
        for sub_id, sub in subs.items():
            if sub_id not in bridges:
                bridges[sub_id] = Bridge(sub_id=sub_id, epoch=sub["epoch"], config=sub["config"])
                start_bridge(bridges[sub_id])


if __name__ == "__main__":
    sys.exit(main())
