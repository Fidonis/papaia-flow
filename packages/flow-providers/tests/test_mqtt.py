"""Shipped provider ``mqtt`` (AR-51, AR-53, AR-63, AR-64, FA-36, GW-53, GW-56;
R4; ADR 0089, ADR 0090).

Unit tests run always. With ``FLOW_MQTT_TEST=<plain host:port>,<tls host:port>``
the rest runs against a real broker (eclipse-mosquitto 2.0.22): its TLS
listener serves a certificate for ``broker.test`` signed by the CA in
``FLOW_MQTT_TEST_CA`` and takes user ``flow`` with ``FLOW_MQTT_TEST_PASSWORD``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import paho.mqtt.client as paho
import pytest
from paho.mqtt.enums import CallbackAPIVersion

from papaia_flow_providers import mqtt
from papaia_flow_sdk import ActionFailure, FlowClient, StaleLeaseError
from papaia_flow_sdk.conformance import Target, run_suite
from papaia_flow_sdk.flow_stub import FlowStub

ENV = os.environ.get("FLOW_MQTT_TEST", "")
broker_test = pytest.mark.skipif(not ENV, reason="FLOW_MQTT_TEST not set")
FLOW_URL = "http://flow.test"


def _addr(i: int) -> tuple[str, int]:
    host, _, port = ENV.split(",")[i].rpartition(":")
    return host, int(port)


def plain_config(**kw: Any) -> dict[str, Any]:
    host, port = _addr(0)
    return {"host": host, "port": port, "security": "none", **kw}


def tls_config(**kw: Any) -> dict[str, Any]:
    host, port = _addr(1)
    ca = Path(os.environ["FLOW_MQTT_TEST_CA"]).read_text()
    # The broker's own name is verified while the forward is dialled (ADR 0090).
    return {"host": "broker.test", "port": 8883, "via": f"{host}:{port}", "tls_ca": ca, **kw}


SECRETS = {"username": "flow", "password": os.environ.get("FLOW_MQTT_TEST_PASSWORD", "")}


@pytest.fixture
def plaintext(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLOW_MQTT_ALLOW_PLAINTEXT", "1")


# -- units -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "topic", "match"),
    [
        ("plant/+/temp", "plant/a/temp", True),
        ("plant/#", "plant/a/b", True),
        ("plant/#", "plant", True),  # MQTT 3.1.1, 4.7.1.2: "#" includes the parent
        ("plant/+", "plant/a/b", False),
        ("plant/a", "plant/a", True),
        ("#", "x", True),
    ],
)
def test_topic_filters(pattern: str, topic: str, match: bool) -> None:
    assert mqtt.topic_matches(pattern, topic) is match


def test_plain_mqtt_only_in_development(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FLOW_MQTT_ALLOW_PLAINTEXT", raising=False)
    with pytest.raises(ActionFailure) as exc:
        mqtt.broker({"host": "b", "security": "none"})
    assert exc.value.error_class == "forbidden"
    where = mqtt.broker({"host": "broker.example", "via": "10.0.0.1:18883"})
    assert (where.host, where.port, where.dial) == ("broker.example", 8883, ("10.0.0.1", 18883))
    assert where.tls is not None


@pytest.mark.parametrize(
    "config",
    [
        {},
        {"topic": "a", "qos": 3},
        {"topic": "a", "filter": {"deadband": 1}},
        {"topic": "a", "event_id": "payload_field"},
        {"topic": "a", "event_id": "random"},
    ],
)
def test_trigger_settings_are_checked(config: dict[str, Any]) -> None:
    with pytest.raises(ActionFailure):
        mqtt.Rules.parse(config)


def test_publish_only_to_topics_of_the_connection() -> None:
    sent: list[Any] = []

    async def publisher(*args: Any) -> None:
        sent.append(args)

    async def go(topic: str, config: dict[str, Any]) -> Any:
        call = {"connection": {"config": config, "secrets": {}}}
        return await mqtt.publish_action(publisher, {"topic": topic, "payload": {"a": 1}}, call)

    allowed = {"host": "b", "publish_topics": ["plant/+/setpoint"]}
    assert asyncio.run(go("plant/a/setpoint", allowed)) == {"topic": "plant/a/setpoint", "qos": 1}
    for topic, config in (
        ("plant/a/other", allowed),
        ("plant/a/setpoint", {"host": "b"}),  # no publish_topics: read only
    ):
        with pytest.raises(ActionFailure) as exc:
            asyncio.run(go(topic, config))
        assert exc.value.error_class == "forbidden"
    with pytest.raises(ActionFailure) as exc:
        asyncio.run(go("plant/+/setpoint", allowed))
    assert exc.value.error_class == "invalid_input"
    assert sent[0][1:] == ("plant/a/setpoint", b'{"a":1}', 1, False)


def _msg(topic: str, payload: bytes) -> mqtt.Message:
    return mqtt.Message(topic, payload, False, 1, 1, 1)


def test_event_id_strategies() -> None:
    def rules(**kw: Any) -> mqtt.Rules:
        return mqtt.Rules.parse({"topic": "a/#", **kw})

    m1, m2 = _msg("a/1", b'{"id": 7}'), _msg("a/1", b'{"id": 7}')
    hashed = rules(event_id="content_hash")
    assert mqtt.event_id(hashed, m1, {}) == mqtt.event_id(hashed, m2, {})
    field = rules(event_id="payload_field", event_id_field="id")
    assert mqtt.event_id(field, m1, {"id": 7}) == "a/1:7"
    assigned = rules()
    first = mqtt.event_id(assigned, m1, {})
    # Kept with the buffered message: the same id on every retry.
    assert mqtt.event_id(assigned, m1, {}) == first
    assert mqtt.event_id(assigned, m2, {}) != first


def test_thinning_keeps_its_state_in_the_marker() -> None:
    now = [100.0]
    rules = mqtt.Rules.parse(
        {"topic": "t", "value_path": "v", "filter": {"deadband": 1.0, "min_interval": "1s"}}
    )
    thin = mqtt.Thinning(rules, None, lambda: now[0])
    seen = []
    for value in (20.0, 20.5, 21.6, 21.7, 25.0):
        now[0] += 2
        seen.append(thin.passes(value))
    assert seen == [True, False, True, False, True]
    # The instance that takes over continues from the marker.
    after = mqtt.Thinning(rules, thin.marker(), lambda: now[0] + 2)
    assert after.passes(25.5) is False
    assert after.passes(26.5) is True
    assert mqtt.Thinning(rules, None, lambda: 0).passes("not a number") is False


# -- against the broker -------------------------------------------------------------------


@contextlib.contextmanager
def listener(topic: str) -> Any:
    """A plain test client that records what the broker forwards."""
    got: list[tuple[str, bytes]] = []
    client = paho.Client(CallbackAPIVersion.VERSION2, client_id="t-" + uuid.uuid4().hex[:8])
    client.on_message = lambda _c, _u, m: got.append((m.topic, bytes(m.payload)))
    client.connect(*_addr(0))
    client.subscribe(topic, qos=1)
    client.loop_start()
    time.sleep(0.3)
    try:
        yield got
    finally:
        client.disconnect()
        client.loop_stop()


def publish_plain(topic: str, payloads: list[bytes]) -> None:
    client = paho.Client(CallbackAPIVersion.VERSION2, client_id="p-" + uuid.uuid4().hex[:8])
    client.connect(*_addr(0))
    client.loop_start()
    for payload in payloads:
        client.publish(topic, payload, qos=1).wait_for_publish(5)
    client.disconnect()
    client.loop_stop()


def _wait(check: Any, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def _publish(config: dict[str, Any], secrets: dict[str, str], topic: str) -> Any:
    call = {"connection": {"config": config, "secrets": secrets}}
    data = {"topic": topic, "payload": {"set": 21.5}}
    return asyncio.run(mqtt.publish_action(mqtt._publish, data, call))


@broker_test
def test_publish_over_tls_through_the_forward_verifies_the_broker_name() -> None:
    topic = f"plant/{uuid.uuid4().hex[:6]}/setpoint"
    config = tls_config(publish_topics=["plant/+/setpoint"])
    with listener(topic) as got:
        assert _publish(config, SECRETS, topic) == {"topic": topic, "qos": 1}
        assert _wait(lambda: got == [(topic, b'{"set":21.5}')])
    # Another name than the certificate's: refused before anything is sent.
    with pytest.raises(ActionFailure) as exc:
        _publish({**config, "host": "elsewhere.test"}, SECRETS, topic)
    assert exc.value.error_class == "permanent"
    with pytest.raises(ActionFailure) as exc:
        _publish(config, {"username": "flow", "password": "wrong"}, topic)
    assert exc.value.error_class == "auth"


@broker_test
def test_publish_passes_core(plaintext: None) -> None:
    async def go() -> Any:
        transport = httpx.ASGITransport(app=mqtt.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            target = Target(
                action="publish",
                input={"topic": "conformance/out", "payload": {"n": "{n}"}},
                invalid_input={"topic": "conformance/+"},
                connection=plain_config(publish_topics=["conformance/#"]),
            )
            return await run_suite(http, target, ["core"])

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


# Stream bridge against FlowStub (conformance level stream) and fakes.


def _flow_http(flow: FlowStub) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=flow.app()), base_url=FLOW_URL)


@broker_test
def test_bridge_passes_stream(plaintext: None) -> None:
    topic = f"conformance/{uuid.uuid4().hex[:6]}"

    async def connector(_sid: str, _epoch: int) -> dict[str, Any]:
        return {"name": "c", "config": plain_config(), "secrets": {}}

    async def go() -> Any:
        flow = FlowStub(
            trigger="message",
            trigger_config={"topic": topic, "event_id": "content_hash"},
            heartbeat_interval_s=0.5,
            retry_after_s=0,
        )
        async with _flow_http(flow) as fhttp:

            async def no_wait(_: float) -> None:
                await asyncio.sleep(0.05)

            client = FlowClient(fhttp, "mqtt", "i-1", "sha256:" + "0" * 64, sleep=no_wait)
            bridges = mqtt.MqttBridges(client, connector)

            async def run() -> None:
                await client.open()
                while True:
                    await bridges.refresh(wait_s=0.2)

            async def source() -> None:
                n = 0
                while True:
                    n += 1
                    await asyncio.to_thread(publish_plain, topic, [json.dumps({"n": n}).encode()])
                    await asyncio.sleep(0.05)

            tasks = [asyncio.create_task(run()), asyncio.create_task(source())]
            try:
                async with httpx.AsyncClient(base_url="http://provider") as http:
                    return await run_suite(
                        http, Target(trigger="message", wait_s=8), ["stream"], flow, FLOW_URL
                    )
            finally:
                for task in tasks:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
                await bridges.close()

    report = asyncio.run(go())
    assert report.passed, [r for r in report.results if not r.passed]


class HoldingFlow:
    """Answers deliveries only when released; records what it took."""

    def __init__(self, sid: str, answer: Any = "accepted") -> None:
        self.config: dict[str, Any] = {}
        self.sid = sid
        self.answer = answer
        self.release = asyncio.Event()
        self.taken: list[dict[str, Any]] = []
        self.positions: list[str | None] = []
        self.epoch = 1

    async def subscriptions(self, wait_s: float = 0.0, revision: str | None = None) -> Any:
        sub = {"id": self.sid, "epoch": self.epoch, "source": "urn:t", "position": None}
        return {"revision": f"r{self.epoch}", "subscriptions": [{**sub, "config": self.config}]}

    async def deliver(
        self, sid: str, epoch: int, events: list[Any], position: str | None = None
    ) -> Any:
        await self.release.wait()
        if self.answer == "stale":
            raise StaleLeaseError(sid)
        self.taken += events
        self.positions.append(position)
        return [{"id": e["id"], "status": "accepted"} for e in events]


async def _bridges(flow: HoldingFlow) -> mqtt.MqttBridges:
    async def connector(_sid: str, _epoch: int) -> dict[str, Any]:
        return {"name": "c", "config": plain_config(), "secrets": {}}

    bridges = mqtt.MqttBridges(flow, connector)  # type: ignore[arg-type]
    await bridges.refresh()
    assert bridges.bridges, bridges.errors
    for bridge in bridges.bridges.values():
        assert await _until(lambda b=bridge: b.subscribed > 0)
    return bridges


async def _until(check: Any, limit_s: float = 5.0) -> bool:
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if check():
            return True
        await asyncio.sleep(0.05)
    return False


@broker_test
@pytest.mark.parametrize(("strategy", "same_id"), [("content_hash", True), ("assigned", False)])
def test_broker_message_is_acknowledged_only_after_flow_answered(
    plaintext: None, strategy: str, same_id: bool
) -> None:
    """AR-53, AR-64: the bridge goes down while Flow has not answered; the
    broker sends the message again to the next connection of the session.
    With ``content_hash`` the id is the same (one run), with ``assigned`` not."""
    sid = f"ack-{strategy}-{uuid.uuid4().hex[:6]}"
    topic = f"plant/{sid}"

    async def go() -> tuple[list[str], list[str]]:
        flow = HoldingFlow(sid)
        flow.config = {"topic": topic, "event_id": strategy}
        first = await _bridges(flow)
        await asyncio.to_thread(publish_plain, topic, [b'{"v": 1}'])
        bridge = first.bridges[sid]
        assert await _until(lambda: bridge.queue.qsize() == 0 and bridge.generation == 1)
        await asyncio.sleep(0.3)  # the pump waits for Flow's answer
        await first.close()  # hard stop before the answer: nothing acknowledged
        flow.release.set()
        second = await _bridges(flow)
        try:
            assert await _until(lambda: len(flow.taken) >= 1)
            await asyncio.sleep(0.5)
            redelivered = [e["id"] for e in flow.taken]
            acked = list(second.bridges[sid].acked)
        finally:
            await second.close()
        return redelivered, acked

    ids, acked = asyncio.run(go())
    assert len(ids) == 1
    assert acked == ids
    # A third session gets nothing: the second one acknowledged it.
    assert _nothing_left(topic, sid)
    if same_id:
        assert ids[0].startswith("sha256:")
    else:
        assert ids[0].startswith("mqtt/")


def _nothing_left(topic: str, sid: str) -> bool:
    got: list[bytes] = []
    client = paho.Client(CallbackAPIVersion.VERSION2, client_id=f"flow-{sid}", clean_session=False)
    client.on_message = lambda _c, _u, m: got.append(bytes(m.payload))
    client.connect(*_addr(0))
    client.subscribe(topic, qos=1)
    client.loop_start()
    time.sleep(0.8)
    client.disconnect()
    client.loop_stop()
    return got == []


@broker_test
def test_stale_lease_acknowledges_nothing_and_stops_the_bridge(plaintext: None) -> None:
    sid = f"stale-{uuid.uuid4().hex[:6]}"
    topic = f"plant/{sid}"

    async def go() -> tuple[bool, list[str]]:
        flow = HoldingFlow(sid, answer="stale")
        flow.config = {"topic": topic, "event_id": "content_hash"}
        flow.release.set()
        bridges = await _bridges(flow)
        bridge = bridges.bridges[sid]
        await asyncio.to_thread(publish_plain, topic, [b'{"v": 1}'])
        stopped = await _until(bridge.stopped.is_set)
        await bridges.close()
        return stopped, bridge.acked

    stopped, acked = asyncio.run(go())
    assert stopped
    assert acked == []
    # The new holder of the lease gets the message from the broker.
    assert not _nothing_left(topic, sid)


@broker_test
def test_fast_stream_gives_only_the_expected_events(plaintext: None) -> None:
    """FA-36, GW-53: a fast value stream with deadband; the filter state goes
    with every delivery as position marker."""
    sid = f"fast-{uuid.uuid4().hex[:6]}"
    topic = f"plant/{sid}/temp"
    values = [20.0, 20.2, 20.4, 21.5, 21.6, 21.0, 19.9, 30.0]

    async def go() -> HoldingFlow:
        flow = HoldingFlow(sid)
        flow.config = {
            "topic": topic,
            "value_path": "t",
            "filter": {"deadband": 1.0},
            "event_id": "content_hash",
        }
        flow.release.set()
        bridges = await _bridges(flow)
        payloads = [json.dumps({"t": v, "seq": i}).encode() for i, v in enumerate(values)]
        await asyncio.to_thread(publish_plain, topic, payloads)
        await _until(lambda: len(flow.taken) >= 4)
        await asyncio.sleep(0.5)
        await bridges.close()
        return flow

    flow = asyncio.run(go())
    assert [e["data"]["value"] for e in flow.taken] == [20.0, 21.5, 19.9, 30.0]
    assert json.loads(flow.positions[-1] or "{}")["v"] == [30.0]
    assert _nothing_left(topic, sid)


def test_a_bridge_that_cannot_start_is_listed_and_others_go_on() -> None:
    async def connector(_sid: str, _epoch: int) -> dict[str, Any]:
        raise ActionFailure("auth", "redemption refused")

    flow = HoldingFlow("s-1")
    flow.config = {"topic": "a"}
    bridges = mqtt.MqttBridges(flow, connector)  # type: ignore[arg-type]
    asyncio.run(bridges.refresh())
    assert bridges.bridges == {}
    assert "redemption refused" in bridges.errors["s-1"]


def test_subscription_outside_the_allowed_topics_is_refused() -> None:
    async def connector(_sid: str, _epoch: int) -> dict[str, Any]:
        config = {"host": "b", "subscribe_topics": ["plant/#"]}
        return {"name": "c", "config": config, "secrets": {}}

    flow = HoldingFlow("s-1")
    flow.config = {"topic": "office/#"}
    bridges = mqtt.MqttBridges(flow, connector)  # type: ignore[arg-type]
    asyncio.run(bridges.refresh())
    assert "does not allow" in bridges.errors["s-1"]
