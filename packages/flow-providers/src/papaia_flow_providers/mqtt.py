"""Shipped provider ``mqtt``: stream bridge from MQTT topics and the action
``publish`` (AR-51, AR-53, AR-63, AR-64, FA-36; R4; ADR 0090).

Trigger ``message`` (delivery ``stream``, replay by the broker). Every
leased subscription is one MQTT connection:

* at every connection setup the bridge redeems its lease for the
  connection's settings and secrets (ADR 0089); a lost lease ends it;
* client id ``flow-<subscription>``, persistent session
  (``clean_session=False``), QoS 1 by default and manual acknowledgement:
  a message is acknowledged to the broker only after flow-ingress answered
  ``accepted``, ``duplicate`` or ``rejected`` (AR-53). Packet ids belong to
  one MQTT connection, so a message is acknowledged only on the connection it
  came on; after a reconnect the broker sends it again (ADR 0009). On
  ``stale_lease`` nothing is acknowledged: the new holder gets the rest;
* the filter of the subscription (``value_path``, ``change_only``,
  ``deadband``, ``threshold``, ``min_interval``) thins out the stream at the
  source (GW-53); its state travels in the position marker, so the instance
  that takes over continues with it. A message the filter drops is
  acknowledged without an event;
* event ids (AR-64, rank 3): ``assigned`` (given at receipt and kept with the
  buffered message; a redelivery after a lost session gets a new id),
  ``payload_field`` (``<topic>:<field>``) or ``content_hash`` (topic and
  payload).

Action ``publish`` (``send``, ``at_most_once``): only to topics the approved
connection lists in ``publish_topics`` (MQTT wildcards ``+`` and ``#``); a
connection without it cannot publish.

The broker is reached only through a target-bound forward of flow-egress
(``via``); TLS verifies the certificate against ``host``, not the forward.
Plain MQTT only with ``FLOW_MQTT_ALLOW_PLAINTEXT=1`` (development).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import json
import os
import socket
import ssl
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import paho.mqtt.client as paho
from paho.mqtt.enums import CallbackAPIVersion
from starlette.applications import Starlette

from papaia_flow_providers.form_texts import with_texts
from papaia_flow_providers.modbus import Filter
from papaia_flow_sdk import (
    ActionFailure,
    FlowClient,
    SecretRedeemer,
    StaleLeaseError,
    provider_app,
)

EVENT_TYPE = "papaia.flow.mqtt.message.v1"
TIMEOUT_S = 10.0
KEEPALIVE_S = 30
BUFFER_MAX = 1000  # GW-56
PAYLOAD_INLINE_MAX = 48 * 1024  # inside the envelope of GW-51
_ERRORS = ["invalid_input", "forbidden", "retryable", "permanent", "auth", "unknown_outcome"]

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "mqtt",
        "vendor": "fidonis",
        "version": "0.1.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1", "auth": ["mtls"]},
        "connection": {
            "schema": {
                "type": "object",
                "required": ["host"],
                "properties": {
                    "host": {"type": "string"},
                    "port": {"type": "integer"},
                    "via": {"type": "string"},
                    "security": {"enum": ["tls", "none"]},
                    "tls_ca": {"type": "string", "description": "PEM of a private CA."},
                    "publish_topics": {"type": "array", "items": {"type": "string"}},
                    "subscribe_topics": {"type": "array", "items": {"type": "string"}},
                },
            },
            "secrets": ["username", "password"],
        },
        "triggers": [
            {
                "name": "message",
                "version": 1,
                "title": {"en": "MQTT message received", "de": "MQTT-Nachricht empfangen"},
                "delivery": "stream",
                "guarantee": "at_least_once",
                "replay": "broker",
                "ordering": "per_subject",
                "instances": "multiple",
                "config_schema": {
                    "type": "object",
                    "required": ["topic"],
                    "properties": {
                        "topic": {"type": "string"},
                        "qos": {"enum": [0, 1, 2]},
                        "value_path": {"type": "string"},
                        "filter": {
                            "type": "object",
                            "properties": {
                                "change_only": {"type": "boolean"},
                                "deadband": {"type": "number", "minimum": 0},
                                "threshold": {
                                    "type": "object",
                                    "properties": {
                                        "op": {"enum": ["gt", "ge", "lt", "le"]},
                                        "value": {"type": "number"},
                                    },
                                },
                                "min_interval": {"type": "string"},
                            },
                        },
                        "event_id": {"enum": ["assigned", "content_hash", "payload_field"]},
                        "event_id_field": {"type": "string"},
                    },
                },
                "events": [
                    {
                        "type": EVENT_TYPE,
                        "data_schema": {
                            "type": "object",
                            "required": ["topic", "payload"],
                            "properties": {
                                "topic": {"type": "string"},
                                "payload": {},
                                "retained": {"type": "boolean"},
                                "value": {},
                            },
                        },
                    }
                ],
                "trust": "untrusted",
                "data_class_hint": "internal",
            }
        ],
        "actions": [
            {
                "name": "publish",
                "version": 1,
                "title": {"en": "Publish MQTT message", "de": "MQTT-Nachricht senden"},
                "effect": "send",
                "retry": "at_most_once",
                "input_schema": {
                    "type": "object",
                    "required": ["topic", "payload"],
                    "properties": {
                        "topic": {"type": "string"},
                        "payload": {},
                        "qos": {"enum": [0, 1, 2]},
                        "retain": {"type": "boolean"},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"topic": {"type": "string"}, "qos": {"type": "integer"}},
                },
                "errors": _ERRORS,
            }
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


# -- connection ----------------------------------------------------------------------


@dataclass(frozen=True)
class Broker:
    host: str
    port: int
    dial: tuple[str, int]
    tls: ssl.SSLContext | None
    username: str = ""
    password: str = ""


def broker(config: dict[str, Any], secrets: dict[str, str] | None = None) -> Broker:
    host = config.get("host")
    if not isinstance(host, str) or not host:
        raise ActionFailure("invalid_input", "the connection names no host")
    security = config.get("security", "tls")
    if security not in ("tls", "none"):
        raise ActionFailure("invalid_input", "security is tls or none")
    if security == "none" and os.environ.get("FLOW_MQTT_ALLOW_PLAINTEXT") != "1":
        raise ActionFailure("forbidden", "plain MQTT only in development")
    port = config.get("port", 8883 if security == "tls" else 1883)
    if not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536:  # noqa: PLR2004
        raise ActionFailure("invalid_input", "port is 1 to 65535")
    dial = (host, port)
    if config.get("via") is not None:
        address, _, via_port = str(config["via"]).rpartition(":")
        if not address or not via_port.isdigit():
            raise ActionFailure("invalid_input", "via is address:port")
        dial = (address, int(via_port))
    context = None
    if security == "tls":
        context = ssl.create_default_context()
        if config.get("tls_ca"):
            try:
                context.load_verify_locations(cadata=str(config["tls_ca"]))
            except ssl.SSLError as exc:
                raise ActionFailure("invalid_input", "tls_ca is no PEM certificate") from exc
    secrets = secrets or {}
    return Broker(
        host, port, dial, context, secrets.get("username", ""), secrets.get("password", "")
    )


def topic_matches(pattern: str, topic: str) -> bool:
    """MQTT topic filter match (``+`` one level, ``#`` the rest)."""
    parts, levels = pattern.split("/"), topic.split("/")
    for i, part in enumerate(parts):
        if part == "#":
            return i == len(parts) - 1
        if i >= len(levels) or (part != "+" and part != levels[i]):
            return False
    return len(parts) == len(levels)


def _valid_topic(topic: Any, wildcards: bool) -> str:
    if not isinstance(topic, str) or not topic or len(topic.encode()) > 65535:  # noqa: PLR2004
        raise ActionFailure("invalid_input", "topic is a non-empty string")
    if "\x00" in topic or (not wildcards and ("+" in topic or "#" in topic)):
        raise ActionFailure("invalid_input", "topic contains a wildcard or NUL")
    return topic


class Client(paho.Client):
    """paho client that dials the forward of flow-egress but connects to,
    and verifies TLS for, the broker's own name."""

    dial: tuple[str, int] | None = None

    def _create_socket_connection(self) -> socket.socket:
        if self.dial is None:
            return super()._create_socket_connection()
        return socket.create_connection(self.dial, timeout=self._connect_timeout)

    def _ssl_wrap_socket(self, tcp_sock: socket.socket) -> ssl.SSLSocket:
        # Verification is the context's own (check_hostname against the
        # broker's name); a failed handshake closes the socket.
        context = self._ssl_context
        if context is None or not context.check_hostname:
            raise ActionFailure("permanent", "TLS without verification of the broker name")
        sock = context.wrap_socket(
            tcp_sock, server_hostname=self._host, do_handshake_on_connect=False
        )
        try:
            sock.settimeout(self._keepalive)
            sock.do_handshake()
        except BaseException:
            sock.close()
            raise
        return sock


def new_client(where: Broker, client_id: str, persistent: bool) -> Client:
    client = Client(
        CallbackAPIVersion.VERSION2,
        client_id=client_id,
        clean_session=not persistent,
        manual_ack=persistent,
        reconnect_on_failure=persistent,
    )
    client.dial = where.dial
    if where.tls is not None:
        client.tls_set_context(where.tls)
    if where.username:
        client.username_pw_set(where.username, where.password or None)
    client.connect_timeout = TIMEOUT_S
    return client


# -- action publish ------------------------------------------------------------------

Publisher = Callable[[Broker, str, bytes, int, bool], Awaitable[None]]


def _connect_error(rc: Any) -> ActionFailure:
    text = str(rc)
    if any(w in text.lower() for w in ("authori", "password", "user name")):
        return ActionFailure("auth", "broker refused the credentials")
    return ActionFailure("retryable", "broker refused the connection: " + text[:80])


def _publish_blocking(where: Broker, topic: str, payload: bytes, qos: int, retain: bool) -> None:
    client = new_client(where, "flow-publish-" + uuid.uuid4().hex[:12], persistent=False)
    try:
        try:
            client.connect(where.host, where.port, keepalive=KEEPALIVE_S)
        except ssl.SSLCertVerificationError as exc:
            raise ActionFailure("permanent", "broker certificate does not verify") from exc
        except OSError as exc:
            raise ActionFailure("retryable", type(exc).__name__) from exc
        answered: list[Any] = []
        client.on_connect = lambda _c, _u, _f, rc, _p: answered.append(rc)
        client.loop_start()
        deadline = time.monotonic() + TIMEOUT_S
        while not answered and time.monotonic() < deadline:
            time.sleep(0.02)
        if not answered or getattr(answered[0], "is_failure", False):
            raise _connect_error(answered[0] if answered else "timeout")
        info = client.publish(topic, payload, qos=qos, retain=retain)
        try:
            info.wait_for_publish(timeout=TIMEOUT_S)
        except RuntimeError as exc:
            raise ActionFailure("unknown_outcome", "connection lost while publishing") from exc
        if qos and not info.is_published():
            # Sent, but the broker's confirmation did not come (at_most_once).
            raise ActionFailure("unknown_outcome", "no confirmation from the broker")
    finally:
        _close(client)


async def _publish(where: Broker, topic: str, payload: bytes, qos: int, retain: bool) -> None:
    await asyncio.to_thread(_publish_blocking, where, topic, payload, qos, retain)


def _payload(value: Any) -> bytes:
    if isinstance(value, str):
        return value.encode()
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()


async def publish_action(publisher: Publisher, data: Any, call: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input is an object")
    connection = call.get("connection") or {}
    config = connection.get("config") or {}
    topic = _valid_topic(data.get("topic"), wildcards=False)
    allowed = config.get("publish_topics") or []
    if not any(topic_matches(str(p), topic) for p in allowed):
        raise ActionFailure("forbidden", "the connection does not allow this topic")
    qos = data.get("qos", 1)
    if qos not in (0, 1, 2):
        raise ActionFailure("invalid_input", "qos is 0, 1 or 2")
    retain = data.get("retain", False)
    if not isinstance(retain, bool):
        raise ActionFailure("invalid_input", "retain is a boolean")
    where = broker(config, connection.get("secrets"))
    await publisher(where, topic, _payload(data.get("payload")), int(qos), retain)
    return {"topic": topic, "qos": qos}


def _check_connection(config: dict[str, Any]) -> None:
    broker(config)
    for key in ("publish_topics", "subscribe_topics"):
        for pattern in config.get(key) or []:
            _valid_topic(pattern, wildcards=True)


def create_app(
    publisher: Publisher | None = None,
    redeem: Callable[[str], Awaitable[dict[str, str]]] | None = None,
) -> Starlette:
    """Provider side for Flow: the action ``publish`` (the trigger runs in
    :class:`MqttBridges` over the stream bridge); ``redeem``: the way to
    flow-ingress for the secrets of a call (ADR 0053)."""
    send = publisher or _publish

    async def publish(data: Any, call: dict[str, Any]) -> Any:
        return await publish_action(send, data, call)

    async def check(connection: dict[str, Any]) -> None:
        _check_connection(connection.get("config") or {})

    return provider_app(MANIFEST, actions={"publish": publish}, check=check, redeem=redeem)


# -- trigger message (stream bridge) -------------------------------------------------


@dataclass(frozen=True)
class Rules:
    topic: str
    qos: int
    value_path: tuple[str, ...]
    filter: Filter | None
    event_id: str
    event_id_field: str

    @classmethod
    def parse(cls, config: dict[str, Any]) -> Rules:
        topic = _valid_topic(config.get("topic"), wildcards=True)
        qos = config.get("qos", 1)
        if qos not in (0, 1, 2):
            raise ActionFailure("invalid_input", "qos is 0, 1 or 2")
        path = str(config.get("value_path") or "")
        raw_filter = config.get("filter")
        if raw_filter is not None and not path:
            raise ActionFailure("invalid_input", "a filter needs value_path")
        strategy = config.get("event_id", "assigned")
        if strategy not in ("assigned", "content_hash", "payload_field"):
            raise ActionFailure(
                "invalid_input", "event_id is assigned, content_hash or payload_field"
            )
        id_field = str(config.get("event_id_field") or "")
        if strategy == "payload_field" and not id_field:
            raise ActionFailure("invalid_input", "payload_field needs event_id_field")
        return cls(
            topic,
            int(qos),
            tuple(p for p in path.split(".") if p),
            Filter.parse(raw_filter) if raw_filter is not None else None,
            str(strategy),
            id_field,
        )


def _decode(payload: bytes) -> Any:
    try:
        return json.loads(payload)
    except (ValueError, UnicodeDecodeError):
        try:
            return payload.decode("utf-8")
        except UnicodeDecodeError:
            return {"base64": base64.b64encode(payload).decode()}


def _at(value: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


@dataclass
class Message:
    topic: str
    payload: bytes
    retained: bool
    mid: int
    qos: int
    generation: int
    event_id: str = ""


class Thinning:
    """Filter of one subscription; state in the position marker."""

    def __init__(self, rules: Rules, position: str | None, clock: Callable[[], float]) -> None:
        self.rules = rules
        self.clock = clock
        self.state: dict[str, Any] | None = None
        if position:
            with contextlib.suppress(ValueError):
                loaded = json.loads(position)
                if isinstance(loaded, dict) and isinstance(loaded.get("v"), list):
                    self.state = loaded

    def marker(self) -> str | None:
        return json.dumps(self.state, separators=(",", ":")) if self.state else None

    def passes(self, value: Any) -> bool:
        rule = self.rules.filter
        if rule is None:
            return True
        if not isinstance(value, int | float) or isinstance(value, bool):
            return False
        values, before, now = [value], self.state, self.clock()
        holds = rule.holds(values)
        due = before is None or now - float(before.get("t", 0)) >= rule.min_interval_s
        if before is None:
            report = holds is not False
        elif holds is not None:
            report = holds and not before.get("c", False)
        else:
            report = rule.changed(before["v"], values) or not rule.change_only
        report = report and due
        state: dict[str, Any] = {
            "v": values if report or before is None else before["v"],
            "t": int(now) if report else int((before or {}).get("t", 0)),
        }
        if holds is not None:
            state["c"] = holds
        self.state = state
        return report


def event_id(rules: Rules, msg: Message, payload: Any) -> str:
    if rules.event_id == "payload_field":
        key = _at(payload, tuple(rules.event_id_field.split(".")))
        if key is None:
            raise ValueError("event_id_field missing in the payload")
        return f"{msg.topic}:{key}"[:500]
    if rules.event_id == "content_hash":
        return "sha256:" + hashlib.sha256(msg.topic.encode() + b"\x00" + msg.payload).hexdigest()
    if not msg.event_id:
        msg.event_id = "mqtt/" + uuid.uuid4().hex
    return msg.event_id


Connector = Callable[[str, int], Awaitable[dict[str, Any]]]


@dataclass
class Bridge:
    """One leased subscription: one MQTT connection and its pump."""

    sub: dict[str, Any]
    flow: FlowClient
    connector: Connector
    clock: Callable[[], float] = time.time
    generation: int = 0
    client: Client | None = None
    queue: asyncio.Queue[Message] = field(default_factory=lambda: asyncio.Queue(BUFFER_MAX))
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    stopped: asyncio.Event = field(default_factory=asyncio.Event)
    acked: list[str] = field(default_factory=list)
    error: str = ""
    # Generation whose subscription the broker confirmed.
    subscribed: int = 0

    @property
    def sid(self) -> str:
        return str(self.sub["id"])

    @property
    def epoch(self) -> int:
        return int(self.sub["epoch"])

    async def start(self) -> None:
        self.rules = Rules.parse(self.sub.get("config") or {})
        self.thinning = Thinning(self.rules, self.sub.get("position"), self.clock)
        got = await self.connector(self.sid, self.epoch)
        config = got.get("config") or {}
        allowed = config.get("subscribe_topics")
        if allowed and not any(topic_matches(str(p), self.rules.topic) for p in allowed):
            # A filter of the trigger must lie inside one the connection allows.
            raise ActionFailure("forbidden", "the connection does not allow this topic")
        where = broker(config, got.get("secrets"))
        loop = asyncio.get_running_loop()
        client = new_client(where, f"flow-{self.sid}"[:128], persistent=True)
        rules = self.rules

        def on_connect(c: paho.Client, _u: Any, _f: Any, rc: Any, _p: Any) -> None:
            if getattr(rc, "is_failure", False):
                return
            self.generation += 1
            c.subscribe(rules.topic, qos=rules.qos)

        def on_message(_c: paho.Client, _u: Any, m: paho.MQTTMessage) -> None:
            msg = Message(m.topic, bytes(m.payload), bool(m.retain), m.mid, m.qos, self.generation)
            # Blocks the network thread while the buffer is full (GW-56): the
            # broker keeps the rest, nothing is dropped.
            future = asyncio.run_coroutine_threadsafe(self.queue.put(msg), loop)
            with contextlib.suppress(Exception):
                future.result()

        client.on_connect = on_connect

        def on_subscribe(_c: paho.Client, _u: Any, _mid: Any, _rc: Any, _p: Any) -> None:
            self.subscribed = self.generation

        client.on_message = on_message
        client.on_subscribe = on_subscribe
        client.reconnect_delay_set(1, 30)
        client.connect_async(where.host, where.port, keepalive=KEEPALIVE_S)
        client.loop_start()
        self.client = client
        self.tasks.append(asyncio.create_task(self._pump()))

    async def stop(self) -> None:
        self.stopped.set()
        for task in self.tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if self.client is not None:
            client = self.client
            self.client = None
            await asyncio.to_thread(_close, client)

    def _ack(self, msg: Message) -> None:
        # Packet ids belong to one connection (ADR 0009): an older message is
        # left to the broker, which sends it again on the new connection.
        if self.client is not None and msg.qos and msg.generation == self.generation:
            self.client.ack(msg.mid, msg.qos)

    def _event(self, msg: Message, payload: Any, value: Any) -> dict[str, Any]:
        data: dict[str, Any] = {"topic": msg.topic, "payload": payload, "retained": msg.retained}
        if self.rules.value_path:
            data["value"] = value
        if len(msg.payload) > PAYLOAD_INLINE_MAX:
            raise ValueError("payload above the envelope")
        stamp = dt.datetime.fromtimestamp(self.clock(), dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "specversion": "1.0",
            "id": event_id(self.rules, msg, payload),
            "source": str(self.sub.get("source", "")),
            "type": EVENT_TYPE,
            "subject": msg.topic[:1024],
            "time": stamp,
            "datacontenttype": "application/json",
            "data": data,
        }

    async def _pump(self) -> None:
        while not self.stopped.is_set():
            msg = await self.queue.get()
            if msg.generation != self.generation:
                continue
            payload = _decode(msg.payload)
            value = _at(payload, self.rules.value_path) if self.rules.value_path else None
            if not self.thinning.passes(value):
                self._ack(msg)
                continue
            try:
                event = self._event(msg, payload, value)
            except ValueError as exc:
                # Cannot become a valid event; acknowledged so it does not block.
                self.error = str(exc)
                self._ack(msg)
                continue
            if not await self._deliver(event):
                return
            self._ack(msg)
            self.acked.append(event["id"])
            del self.acked[:-100]

    async def _deliver(self, event: dict[str, Any]) -> bool:
        """Deliver until flow-ingress answers; False once the lease is gone."""
        backoff = 0.5
        while not self.stopped.is_set():
            try:
                await self.flow.deliver(self.sid, self.epoch, [event], self.thinning.marker())
                return True
            except StaleLeaseError:
                self.stopped.set()
                return False
            except (httpx.HTTPError, OSError, TimeoutError) as exc:
                self.error = type(exc).__name__
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
        return False


def _close(client: Client) -> None:
    client.disconnect()
    client.loop_stop()
    # A connection the broker refused is not closed by paho itself.
    sock = client.socket()
    if sock is not None:
        with contextlib.suppress(OSError):
            sock.close()


def lease_connector(redeemer: SecretRedeemer) -> Connector:
    """Settings and secrets by lease redemption at every setup (ADR 0089)."""

    async def connect(sid: str, epoch: int) -> dict[str, Any]:
        return await redeemer.connection(sid, epoch)

    return connect


class MqttBridges:
    """Keeps one bridge per leased subscription, following the leases."""

    def __init__(
        self, flow: FlowClient, connector: Connector, clock: Callable[[], float] = time.time
    ) -> None:
        self.flow = flow
        self.connector = connector
        self.clock = clock
        self.bridges: dict[str, Bridge] = {}
        self.errors: dict[str, str] = {}
        self.revision: str | None = None

    async def refresh(self, wait_s: float = 0.0) -> None:
        listing = await self.flow.subscriptions(wait_s=wait_s, revision=self.revision)
        self.revision = listing["revision"]
        wanted = {str(s["id"]): s for s in listing["subscriptions"]}
        for sid, bridge in list(self.bridges.items()):
            sub = wanted.get(sid)
            if bridge.stopped.is_set() or sub is None or int(sub["epoch"]) != bridge.epoch:
                await bridge.stop()
                del self.bridges[sid]
        for sid, sub in wanted.items():
            if sid in self.bridges:
                continue
            bridge = Bridge(sub, self.flow, self.connector, self.clock)
            try:
                await bridge.start()
            except Exception as exc:  # noqa: BLE001 - one subscription must not stop the rest
                self.errors[sid] = type(exc).__name__ + ": " + str(exc)[:200]
                await bridge.stop()
                continue
            self.errors.pop(sid, None)
            self.bridges[sid] = bridge

    async def close(self) -> None:
        for bridge in self.bridges.values():
            await bridge.stop()
        self.bridges.clear()

    async def run(self, stop: asyncio.Event, wait_s: float = 12.0) -> None:  # pragma: no cover
        await self.flow.open()
        try:
            while not stop.is_set():
                await self.refresh(wait_s=wait_s)
        finally:
            await self.close()
