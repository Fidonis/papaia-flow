"""Shipped provider ``modbus``: registers of Modbus TCP devices (AR-51, FA-36,
OP-109; R2).

Modbus knows no events: the trigger ``registers`` is polled by Flow (delivery
mode ``pull``) and reports changes with a position marker; the actions
``read`` and ``write`` read and write registers through an approved
connection.

Connection ``config`` (the approved object, ADR 0052):

* ``host``, ``port`` (502): the device; ``host`` is what the egress approval
  names;
* ``via``: ``address:port`` of the target-bound forward of flow-egress the
  provider connects to (the provider network has no other way out);
  without ``via`` the provider connects to ``host`` directly;
* ``unit``: the device id on the bus (default 1);
* ``readable`` (optional): ranges a read may touch; without it every
  address may be read;
* ``writable``: ranges a write may touch, each with a table (``holding`` or
  ``coil``), the first address, the number of registers or coils and, for
  registers, the value type with ``min`` and ``max``. A write outside these
  ranges or values is refused with ``forbidden`` before anything is sent;
  without ``writable`` the connection is read only (OT safety: a workflow
  can never choose what it may write, only the approved connection can).

Addresses are the zero-based protocol addresses. Values of more than one
register (``int32``, ``uint32``, ``float32``) are big-endian per register;
the word order is ``big`` unless the range or the input says ``little``.

The trigger keeps no state: the marker carries the last reported values,
the time of the last event and the state of the threshold. The filter of
the subscription (``change_only``, ``deadband``, ``threshold``,
``min_interval``) decides which polls become events (GW-53: thin out at the
source). The event ``id`` is derived from the marker and the values, so a
poll repeated from the same marker gives the same ``id`` (AR-64 rank 2).
Modbus cannot deliver the past: the trigger declares ``replay: none``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import re
import struct
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import uvicorn
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.exceptions import ModbusException
from starlette.applications import Starlette

from papaia_flow_contract import limits
from papaia_flow_providers.form_texts import with_texts
from papaia_flow_sdk import ActionFailure, provider_app
from papaia_flow_sdk.serving import KEEP_ALIVE_SECONDS

EVENT_TYPE = "papaia.flow.modbus.changed.v1"
REGISTERS_MAX = 125  # one read request (Modbus application protocol 1.1b3, 6.3)
COILS_MAX = 2000
WRITE_REGISTERS_MAX = 123
WRITE_COILS_MAX = 1968
TRIGGER_VALUES_MAX = 64  # keeps the marker below GW-57
TIMEOUT_S = 5.0
TABLES = ("holding", "input", "coil", "discrete")
WRITE_TABLES = ("holding", "coil")
# Width in registers and struct code (big-endian per register).
TYPES: dict[str, tuple[int, str]] = {
    "uint16": (1, ">H"),
    "int16": (1, ">h"),
    "uint32": (2, ">I"),
    "int32": (2, ">i"),
    "float32": (2, ">f"),
}
_DURATION = re.compile(r"^(\d{1,6})(ms|s|m|h)$")
_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}
_ERRORS = ["invalid_input", "forbidden", "retryable", "permanent", "unknown_outcome"]

_RANGE = {
    "type": "object",
    "required": ["table", "start", "count"],
    "properties": {
        "table": {"enum": list(TABLES)},
        "start": {"type": "integer", "minimum": 0, "maximum": 65535},
        "count": {"type": "integer", "minimum": 1, "maximum": 65536},
        "type": {"enum": list(TYPES)},
        "word_order": {"enum": ["big", "little"]},
        "min": {"type": "number"},
        "max": {"type": "number"},
    },
}
_ADDRESS = {"type": "integer", "minimum": 0, "maximum": 65535}

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "modbus",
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
                    "unit": {"type": "integer", "minimum": 0, "maximum": 247},
                    "readable": {"type": "array", "items": _RANGE},
                    "writable": {"type": "array", "items": _RANGE},
                },
            }
        },
        "triggers": [
            {
                "name": "registers",
                "version": 1,
                "title": {"en": "Registers changed", "de": "Register geändert"},
                "delivery": "pull",
                "guarantee": "at_least_once",
                "replay": "none",
                "ordering": "none",
                "instances": "single",
                "config_schema": {
                    "type": "object",
                    "required": ["table", "address"],
                    "properties": {
                        "table": {"enum": list(TABLES)},
                        "address": _ADDRESS,
                        "count": {"type": "integer", "minimum": 1, "maximum": 64},
                        "type": {"enum": list(TYPES)},
                        "word_order": {"enum": ["big", "little"]},
                        "filter": {
                            "type": "object",
                            "properties": {
                                "change_only": {"type": "boolean"},
                                "deadband": {"type": "number", "minimum": 0},
                                "threshold": {
                                    "type": "object",
                                    "required": ["op", "value"],
                                    "properties": {
                                        "op": {"enum": ["gt", "ge", "lt", "le"]},
                                        "value": {"type": "number"},
                                        "index": {"type": "integer", "minimum": 0},
                                    },
                                },
                                "min_interval": {"type": "string"},
                            },
                        },
                    },
                },
                "events": [
                    {
                        "type": EVENT_TYPE,
                        "envelope": ["time", "datacontenttype"],
                        "data_schema": {
                            "type": "object",
                            "required": ["table", "address", "values"],
                            "properties": {
                                "table": {"type": "string"},
                                "address": {"type": "integer"},
                                "values": {"type": "array"},
                                "previous": {"type": ["array", "null"]},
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
                "name": "read",
                "version": 1,
                "title": {"en": "Read registers", "de": "Register lesen"},
                "effect": "read",
                "retry": "safe",
                "timeout": "15s",
                "input_schema": {
                    "type": "object",
                    "required": ["table", "address"],
                    "properties": {
                        "table": {"enum": list(TABLES)},
                        "address": _ADDRESS,
                        "count": {"type": "integer", "minimum": 1, "maximum": COILS_MAX},
                        "type": {"enum": list(TYPES)},
                        "word_order": {"enum": ["big", "little"]},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"values": {"type": "array"}},
                },
                "errors": _ERRORS,
            },
            {
                "name": "write",
                "version": 1,
                "title": {"en": "Write registers", "de": "Register schreiben"},
                "effect": "write",
                "retry": "idempotent",
                "timeout": "15s",
                "input_schema": {
                    "type": "object",
                    "required": ["table", "address", "values"],
                    "properties": {
                        "table": {"enum": list(WRITE_TABLES)},
                        "address": _ADDRESS,
                        "values": {"type": "array", "minItems": 1},
                        "type": {"enum": list(TYPES)},
                        "word_order": {"enum": ["big", "little"]},
                    },
                },
                "output_schema": {
                    "type": "object",
                    "properties": {"written": {"type": "integer"}},
                },
                "errors": _ERRORS,
            },
        ],
    },
}
MANIFEST = with_texts(MANIFEST)


# -- configuration ---------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    address: str
    port: int
    unit: int


def target(config: dict[str, Any]) -> Target:
    host = config.get("host")
    if not isinstance(host, str) or not host:
        raise ActionFailure("invalid_input", "the connection names no host")
    unit = config.get("unit", 1)
    if not isinstance(unit, int) or isinstance(unit, bool) or not 0 <= unit <= 247:  # noqa: PLR2004
        raise ActionFailure("invalid_input", "unit is 0 to 247")
    port = config.get("port", 502)
    if not isinstance(port, int) or not 0 < port < 65536:  # noqa: PLR2004
        raise ActionFailure("invalid_input", "port is 1 to 65535")
    via = config.get("via")
    if via is None:
        return Target(host, port, unit)
    address, _, via_port = str(via).rpartition(":")
    if not address or not via_port.isdigit():
        raise ActionFailure("invalid_input", "via is address:port")
    return Target(address, int(via_port), unit)


@dataclass(frozen=True)
class Range:
    table: str
    start: int
    count: int
    type: str = "uint16"
    word_order: str = "big"
    low: float | None = None
    high: float | None = None

    def covers(self, table: str, first: int, n: int) -> bool:
        return table == self.table and self.start <= first and first + n <= self.start + self.count


def _int(value: Any, field: str, low: int, high: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high:
        raise ActionFailure("invalid_input", f"{field} is an integer from {low} to {high}")
    return value


def ranges(config: dict[str, Any], key: str) -> list[Range] | None:
    """The approved ranges under ``key``; None when the connection has none."""
    raw = config.get(key)
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ActionFailure("invalid_input", f"{key} is a list of ranges")
    out = []
    for item in raw:
        if not isinstance(item, dict) or item.get("table") not in TABLES:
            raise ActionFailure("invalid_input", f"{key}: a range names its table")
        kind = str(item.get("type", "uint16"))
        order = str(item.get("word_order", "big"))
        if kind not in TYPES or order not in ("big", "little"):
            raise ActionFailure("invalid_input", f"{key}: unknown type or word order")
        low, high = item.get("min"), item.get("max")
        for bound in (low, high):
            if bound is not None and (
                not isinstance(bound, (int, float)) or isinstance(bound, bool)
            ):
                raise ActionFailure("invalid_input", f"{key}: min and max are numbers")
        out.append(
            Range(
                str(item["table"]),
                _int(item.get("start"), f"{key} start", 0, 65535),
                _int(item.get("count"), f"{key} count", 1, 65536),
                kind,
                order,
                None if low is None else float(low),
                None if high is None else float(high),
            )
        )
    return out


def _check_connection(config: dict[str, Any]) -> None:
    target(config)
    ranges(config, "readable")
    for r in ranges(config, "writable") or []:
        if r.table not in WRITE_TABLES:
            raise ActionFailure("invalid_input", "writable: only holding registers and coils")
        if r.table == "holding" and (r.low is None or r.high is None):
            # OT safety: a writable register range always has a value range.
            raise ActionFailure("invalid_input", "writable: registers need min and max")


# -- values ----------------------------------------------------------------------------


def _width(kind: str) -> int:
    if kind not in TYPES:
        raise ActionFailure("invalid_input", f"type is one of {sorted(TYPES)}")
    return TYPES[kind][0]


def decode(registers: list[int], kind: str, order: str) -> list[int | float]:
    width, code = TYPES[kind]
    out: list[int | float] = []
    for i in range(0, len(registers) - width + 1, width):
        words = registers[i : i + width]
        if order == "little":
            words = list(reversed(words))
        raw = b"".join(struct.pack(">H", w) for w in words)
        value = struct.unpack(code, raw)[0]
        out.append(round(value, 6) if isinstance(value, float) else int(value))
    return out


def encode(values: list[Any], kind: str, order: str) -> list[int]:
    width, code = TYPES[kind]
    words: list[int] = []
    for value in values:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ActionFailure("invalid_input", "register values are numbers")
        if kind != "float32" and (not float(value).is_integer()):
            raise ActionFailure("invalid_input", f"{kind} values are whole numbers")
        if not math.isfinite(float(value)):
            raise ActionFailure("invalid_input", "values are finite")
        try:
            raw = struct.pack(code, value if kind == "float32" else int(value))
        except struct.error as exc:
            raise ActionFailure("invalid_input", f"{value} does not fit {kind}") from exc
        part = [struct.unpack(">H", raw[j : j + 2])[0] for j in range(0, 2 * width, 2)]
        words += list(reversed(part)) if order == "little" else part
    return words


# -- device access -----------------------------------------------------------------------

Connect = Callable[[Target, float], Awaitable[Any]]


async def _connect(where: Target, timeout_s: float) -> Any:
    client = AsyncModbusTcpClient(
        where.address, port=where.port, timeout=timeout_s, retries=0, reconnect_delay=0
    )
    if not await client.connect():
        client.close()
        raise ActionFailure("retryable", "device not reachable")
    return client


_EXCEPTION_CLASSES = {1: "invalid_input", 2: "invalid_input", 3: "invalid_input", 6: "retryable"}


def _answer(response: Any, written: bool) -> Any:
    if response.isError():
        code = int(getattr(response, "exception_code", 0) or 0)
        error = _EXCEPTION_CLASSES.get(code, "permanent")
        raise ActionFailure(error, f"the device answered with exception {code}")
    return response


class Device:
    """One request at a time over a fresh TCP connection to the device."""

    def __init__(self, connect: Connect = _connect) -> None:
        self.connect = connect

    async def read(self, config: dict[str, Any], table: str, address: int, count: int) -> list[Any]:
        where = target(config)
        client = await self.connect(where, TIMEOUT_S)
        try:
            calls = {
                "holding": client.read_holding_registers,
                "input": client.read_input_registers,
                "coil": client.read_coils,
                "discrete": client.read_discrete_inputs,
            }
            try:
                response = _answer(
                    await calls[table](address, count=count, device_id=where.unit), False
                )
            except ModbusException as exc:
                raise ActionFailure("retryable", f"no answer: {type(exc).__name__}") from exc
            if table in ("coil", "discrete"):
                return [bool(b) for b in response.bits[:count]]
            return [int(r) for r in response.registers]
        finally:
            client.close()

    async def write(
        self, config: dict[str, Any], table: str, address: int, words: list[Any]
    ) -> None:
        where = target(config)
        client = await self.connect(where, TIMEOUT_S)
        try:
            call = client.write_coils if table == "coil" else client.write_registers
            try:
                _answer(await call(address, words, device_id=where.unit), True)
            except ModbusException as exc:
                # The request may have reached the device; writing the same
                # values again is harmless (retry ``idempotent``).
                raise ActionFailure("unknown_outcome", f"no answer: {type(exc).__name__}") from exc
        finally:
            client.close()


# -- actions ---------------------------------------------------------------------------


def _request(data: Any) -> tuple[str, int, str, str]:
    if not isinstance(data, dict):
        raise ActionFailure("invalid_input", "input must be an object")
    table = data.get("table")
    if table not in TABLES:
        raise ActionFailure("invalid_input", f"table is one of {list(TABLES)}")
    address = _int(data.get("address"), "address", 0, 65535)
    kind = str(data.get("type", "uint16"))
    order = str(data.get("word_order", "big"))
    _width(kind)
    if order not in ("big", "little"):
        raise ActionFailure("invalid_input", "word_order is big or little")
    return str(table), address, kind, order


def _allowed(found: list[Range] | None, table: str, address: int, n: int, what: str) -> None:
    if found is None:
        return
    if not any(r.covers(table, address, n) for r in found):
        raise ActionFailure("forbidden", f"{table} {address}+{n} is outside the {what} ranges")


async def read_action(device: Device, data: Any, call: dict[str, Any]) -> dict[str, Any]:
    config = ((call.get("connection") or {}).get("config")) or {}
    table, address, kind, order = _request(data)
    count = _int(data.get("count", 1), "count", 1, COILS_MAX)
    bits = table in ("coil", "discrete")
    n = count if bits else count * _width(kind)
    if not bits and n > REGISTERS_MAX:
        raise ActionFailure("invalid_input", f"at most {REGISTERS_MAX} registers per read")
    if address + n > 65536:  # noqa: PLR2004
        raise ActionFailure("invalid_input", "the range ends beyond address 65535")
    _allowed(ranges(config, "readable"), table, address, n, "readable")
    raw = await device.read(config, table, address, n)
    values: list[Any] = raw if bits else decode(raw, kind, order)
    return {"values": values}


def _write_range(config: dict[str, Any], table: str, address: int, n: int) -> Range:
    allowed = ranges(config, "writable")
    if not allowed:
        raise ActionFailure("forbidden", "the connection allows no writes")
    for r in allowed:
        if r.covers(table, address, n):
            return r
    raise ActionFailure("forbidden", f"{table} {address}+{n} is outside the writable ranges")


async def write_action(device: Device, data: Any, call: dict[str, Any]) -> dict[str, Any]:
    config = ((call.get("connection") or {}).get("config")) or {}
    table, address, kind, order = _request(data)
    if table not in WRITE_TABLES:
        raise ActionFailure("invalid_input", "write: table is holding or coil")
    values = data.get("values")
    if not isinstance(values, list) or not values:
        raise ActionFailure("invalid_input", "values is a non-empty list")
    if table == "coil":
        if not all(isinstance(v, bool) for v in values) or len(values) > WRITE_COILS_MAX:
            raise ActionFailure("invalid_input", f"coil values: up to {WRITE_COILS_MAX} booleans")
        _write_range(config, table, address, len(values))
        await device.write(config, table, address, list(values))
        return {"written": len(values)}
    n = len(values) * _width(kind)
    if n > WRITE_REGISTERS_MAX:
        raise ActionFailure("invalid_input", f"at most {WRITE_REGISTERS_MAX} registers per write")
    words = encode(values, kind, order)
    approved = _write_range(config, table, address, n)
    if (kind, order) != (approved.type, approved.word_order):
        raise ActionFailure("forbidden", f"the range is approved as {approved.type} only")
    outside = [
        v
        for v in values
        if (approved.low is not None and v < approved.low)
        or (approved.high is not None and v > approved.high)
    ]
    if outside:
        raise ActionFailure(
            "forbidden", f"values outside {approved.low} to {approved.high}: {outside[:5]}"
        )
    await device.write(config, table, address, words)
    return {"written": len(values)}


# -- trigger ---------------------------------------------------------------------------


def _seconds(text: Any) -> float:
    if text is None:
        return 0.0
    match = _DURATION.match(str(text))
    if match is None:
        raise ActionFailure("invalid_input", "min_interval is a duration such as 30s or 5m")
    return int(match.group(1)) * _UNITS[match.group(2)]


_OPS: dict[str, Callable[[float, float], bool]] = {
    "gt": lambda a, b: a > b,
    "ge": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "le": lambda a, b: a <= b,
}


@dataclass(frozen=True)
class Filter:
    change_only: bool = True
    deadband: float = 0.0
    threshold: tuple[str, float, int] | None = None
    min_interval_s: float = 0.0

    @classmethod
    def parse(cls, raw: Any) -> Filter:
        if raw is None:
            return cls()
        if not isinstance(raw, dict):
            raise ActionFailure("invalid_input", "filter is an object")
        deadband = raw.get("deadband", 0)
        if not isinstance(deadband, (int, float)) or isinstance(deadband, bool) or deadband < 0:
            raise ActionFailure("invalid_input", "deadband is a number of at least 0")
        threshold = raw.get("threshold")
        parsed: tuple[str, float, int] | None = None
        if threshold is not None:
            if not isinstance(threshold, dict) or threshold.get("op") not in _OPS:
                raise ActionFailure("invalid_input", "threshold has op gt, ge, lt or le")
            value = threshold.get("value")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise ActionFailure("invalid_input", "threshold value is a number")
            index = _int(threshold.get("index", 0), "threshold index", 0, 63)
            parsed = (str(threshold["op"]), float(value), index)
        return cls(
            bool(raw.get("change_only", True)),
            float(deadband),
            parsed,
            _seconds(raw.get("min_interval")),
        )

    def holds(self, values: list[Any]) -> bool | None:
        if self.threshold is None:
            return None
        op, limit, index = self.threshold
        if index >= len(values):
            raise ActionFailure("invalid_input", "threshold index beyond the values")
        return _OPS[op](float(values[index]), limit)

    def changed(self, before: list[Any], now: list[Any]) -> bool:
        if len(before) != len(now):
            return True
        return any(
            abs(float(a) - float(b)) > self.deadband if self.deadband else a != b
            for a, b in zip(before, now, strict=True)
        )


def _marker(text: Any) -> dict[str, Any] | None:
    if text is None:
        return None
    try:
        marker = json.loads(str(text))
    except ValueError:
        return None
    return marker if isinstance(marker, dict) and isinstance(marker.get("v"), list) else None


def _event_id(position: Any, values: list[Any]) -> str:
    seed = json.dumps([position, values], separators=(",", ":"), sort_keys=True)
    return "modbus/" + hashlib.sha256(seed.encode()).hexdigest()[:40]


class RegisterTrigger:
    def __init__(self, device: Device, clock: Callable[[], float] = time.time) -> None:
        self.device = device
        self.clock = clock

    async def poll(self, body: dict[str, Any]) -> dict[str, Any]:
        config = body.get("config") or {}
        connection = ((body.get("connection") or {}).get("config")) or {}
        table, address, kind, order = _request(config)
        count = _int(config.get("count", 1), "count", 1, TRIGGER_VALUES_MAX)
        rules = Filter.parse(config.get("filter"))
        bits = table in ("coil", "discrete")
        n = count if bits else count * _width(kind)
        _allowed(ranges(connection, "readable"), table, address, n, "readable")
        raw = await self.device.read(connection, table, address, n)
        values: list[Any] = raw if bits else decode(raw, kind, order)
        position = body.get("position")
        before = _marker(position)
        now = self.clock()
        holds = rules.holds(values)
        due = before is None or now - float(before.get("t", 0)) >= rules.min_interval_s
        if before is None:
            report = holds is not False
        elif holds is not None:
            # Threshold: an event when the condition starts to hold.
            report = holds and not before.get("c", False)
        else:
            report = rules.changed(before["v"], values) or not rules.change_only
        report = report and due
        state: dict[str, Any] = {
            "v": values if report or before is None else before["v"],
            "t": int(now) if report else int((before or {}).get("t", 0)),
        }
        if holds is not None:
            state["c"] = holds
        marker = json.dumps(state, separators=(",", ":"))
        if len(marker.encode()) > limits.POSITION_MAX_BYTES:
            raise ActionFailure("invalid_input", "too many values for the marker")
        events = []
        if report and body.get("limit", 1) >= 1:
            stamp = dt.datetime.fromtimestamp(now, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            events.append(
                {
                    "specversion": "1.0",
                    "id": _event_id(position, values),
                    "source": str(body.get("source", "")),
                    "type": EVENT_TYPE,
                    "time": stamp,
                    "datacontenttype": "application/json",
                    "data": {
                        "table": table,
                        "address": address,
                        "values": values,
                        "previous": before["v"] if before else None,
                    },
                }
            )
        return {"events": events, "position": marker, "more": False}


def create_app(connect: Connect | None = None, clock: Callable[[], float] = time.time) -> Starlette:
    device = Device(connect or _connect)
    trigger = RegisterTrigger(device, clock)

    async def read(data: Any, call: dict[str, Any]) -> Any:
        return await read_action(device, data, call)

    async def write(data: Any, call: dict[str, Any]) -> Any:
        return await write_action(device, data, call)

    async def check(connection: dict[str, Any]) -> None:
        _check_connection(connection.get("config") or {})

    return provider_app(
        MANIFEST,
        actions={"read": read, "write": write},
        polls={"registers": trigger.poll},
        check=check,
    )


def main() -> None:  # pragma: no cover - process entry point
    port = int(os.environ.get("FLOW_MODBUS_PORT", "8080"))
    uvicorn.run(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_keep_alive=KEEP_ALIVE_SECONDS,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
