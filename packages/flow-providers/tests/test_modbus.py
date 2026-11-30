"""Shipped provider ``modbus`` (AR-51, FA-36, OP-109): read and write as
actions, the polled trigger with filters, OT safety of writes.

The device is the Modbus TCP server of pymodbus with a plain data store,
started on a loopback port per test: a simulator independent of the client
code under test."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import httpx
import pytest
from pymodbus.client import AsyncModbusTcpClient
from pymodbus.datastore import (
    ModbusDeviceContext,
    ModbusSequentialDataBlock,
    ModbusServerContext,
)
from pymodbus.server import ModbusTcpServer

from papaia_flow_providers import modbus
from papaia_flow_sdk import ActionFailure
from papaia_flow_sdk.conformance import Target, run_suite

WRITABLE = [
    {"table": "holding", "start": 100, "count": 10, "type": "uint16", "min": 0, "max": 500},
    {"table": "holding", "start": 200, "count": 4, "type": "float32", "min": -10, "max": 90},
    {"table": "coil", "start": 0, "count": 8},
]


class Simulator:
    """A device with 1000 registers and coils per table. Input register 7
    holds 42; everything else starts at zero. Tests change holding registers
    and coils over the protocol, like an operator panel would."""

    def __init__(self) -> None:
        inputs = [0] * 1000
        inputs[7] = 42
        device = ModbusDeviceContext(
            di=ModbusSequentialDataBlock(1, [0] * 1000),  # type: ignore[no-untyped-call]
            co=ModbusSequentialDataBlock(1, [0] * 1000),  # type: ignore[no-untyped-call]
            hr=ModbusSequentialDataBlock(1, [0] * 1000),  # type: ignore[no-untyped-call]
            ir=ModbusSequentialDataBlock(1, inputs),  # type: ignore[no-untyped-call]
        )
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = int(s.getsockname()[1])
        self.server = ModbusTcpServer(
            ModbusServerContext(devices=device, single=True),
            address=("127.0.0.1", self.port),
        )

    async def _panel(self) -> AsyncModbusTcpClient:
        client = AsyncModbusTcpClient("127.0.0.1", port=self.port, timeout=2)
        assert await client.connect()
        return client

    async def set(self, table: str, address: int, values: list[Any]) -> None:
        client = await self._panel()
        try:
            if table == "coil":
                await client.write_coils(address, [bool(v) for v in values])
            else:
                await client.write_registers(address, values)
        finally:
            client.close()

    async def get(self, table: str, address: int, count: int) -> list[int]:
        client = await self._panel()
        try:
            if table == "coil":
                bits = (await client.read_coils(address, count=count)).bits[:count]
                return [int(b) for b in bits]
            return list((await client.read_holding_registers(address, count=count)).registers)
        finally:
            client.close()

    def config(self, **extra: Any) -> dict[str, Any]:
        return {"host": "plc.example.internal", "via": f"127.0.0.1:{self.port}", **extra}


@contextlib.asynccontextmanager
async def simulator() -> AsyncIterator[Simulator]:
    sim = Simulator()
    task = asyncio.create_task(sim.server.serve_forever())
    for _ in range(100):
        with contextlib.suppress(OSError):
            _, writer = await asyncio.open_connection("127.0.0.1", sim.port)
            writer.close()
            break
        await asyncio.sleep(0.02)
    try:
        yield sim
    finally:
        await sim.server.shutdown()  # type: ignore[no-untyped-call]
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _call(config: dict[str, Any]) -> dict[str, Any]:
    return {"connection": {"config": config}}


def run(go: Callable[[Simulator], Awaitable[Any]]) -> Any:
    async def wrapped() -> Any:
        async with simulator() as sim:
            return await go(sim)

    return asyncio.run(wrapped())


# -- values ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "order", "values"),
    [
        ("uint16", "big", [0, 65535]),
        ("int16", "big", [-32768, 7]),
        ("uint32", "big", [70000]),
        ("int32", "little", [-70000]),
        ("float32", "big", [21.5, -3.25]),
        ("float32", "little", [1.5]),
    ],
)
def test_encode_and_decode_round_trip(kind: str, order: str, values: list[Any]) -> None:
    assert modbus.decode(modbus.encode(values, kind, order), kind, order) == values


def test_word_order_swaps_registers() -> None:
    assert modbus.encode([70000], "uint32", "big") == [1, 4464]
    assert modbus.encode([70000], "uint32", "little") == [4464, 1]


@pytest.mark.parametrize(("kind", "value"), [("uint16", -1), ("int16", 40000), ("uint16", 1.5)])
def test_values_that_do_not_fit_are_invalid(kind: str, value: Any) -> None:
    with pytest.raises(ActionFailure) as info:
        modbus.encode([value], kind, "big")
    assert info.value.error_class == "invalid_input"


# -- read ------------------------------------------------------------------------------


def test_read_holding_registers_as_float() -> None:
    async def go(sim: Simulator) -> dict[str, Any]:
        await sim.set("holding", 10, modbus.encode([21.5], "float32", "big"))
        return await modbus.read_action(
            modbus.Device(),
            {"table": "holding", "address": 10, "count": 1, "type": "float32"},
            _call(sim.config()),
        )

    assert run(go) == {"values": [21.5]}


def test_read_coils_and_input_registers() -> None:
    async def go(sim: Simulator) -> tuple[Any, Any]:
        await sim.set("coil", 3, [1, 0, 1])
        device = modbus.Device()
        coils = await modbus.read_action(
            device, {"table": "coil", "address": 3, "count": 3}, _call(sim.config())
        )
        regs = await modbus.read_action(
            device, {"table": "input", "address": 7}, _call(sim.config())
        )
        return coils, regs

    coils, regs = run(go)
    assert coils == {"values": [True, False, True]}
    assert regs == {"values": [42]}


def test_read_outside_readable_ranges_is_forbidden() -> None:
    config = {"host": "plc", "readable": [{"table": "input", "start": 0, "count": 10}]}
    with pytest.raises(ActionFailure) as info:
        asyncio.run(
            modbus.read_action(modbus.Device(), {"table": "holding", "address": 0}, _call(config))
        )
    assert info.value.error_class == "forbidden"


def test_unreachable_device_is_retryable() -> None:
    config = {"host": "plc", "via": "127.0.0.1:1"}
    with pytest.raises(ActionFailure) as info:
        asyncio.run(
            modbus.read_action(modbus.Device(), {"table": "holding", "address": 0}, _call(config))
        )
    assert info.value.error_class == "retryable"


# -- write (OT safety) -------------------------------------------------------------------


def test_write_inside_the_approved_range() -> None:
    async def go(sim: Simulator) -> tuple[Any, list[int], list[int]]:
        config = sim.config(writable=WRITABLE)
        device = modbus.Device()
        out = await modbus.write_action(
            device, {"table": "holding", "address": 101, "values": [250, 500]}, _call(config)
        )
        await modbus.write_action(
            device, {"table": "coil", "address": 2, "values": [True, True]}, _call(config)
        )
        return out, await sim.get("holding", 101, 2), await sim.get("coil", 2, 2)

    out, regs, coils = run(go)
    assert out == {"written": 2}
    assert regs == [250, 500]
    assert coils == [1, 1]


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        ({"table": "holding", "address": 109, "values": [1, 2]}, "outside the writable"),
        ({"table": "holding", "address": 100, "values": [501]}, "values outside"),
        ({"table": "holding", "address": 200, "values": [95.0], "type": "float32"}, "outside"),
        ({"table": "holding", "address": 100, "values": [1], "type": "int16"}, "approved as"),
        ({"table": "coil", "address": 8, "values": [True]}, "outside the writable"),
    ],
)
def test_write_outside_the_approval_is_refused_before_sending(
    data: dict[str, Any], reason: str
) -> None:
    async def go(sim: Simulator) -> list[int]:
        with pytest.raises(ActionFailure) as info:
            await modbus.write_action(modbus.Device(), data, _call(sim.config(writable=WRITABLE)))
        assert info.value.error_class == "forbidden"
        assert reason in info.value.message
        return await sim.get("holding", 100, 12) + await sim.get("coil", 0, 10)

    assert set(run(go)) == {0}


def test_connection_without_writable_ranges_is_read_only() -> None:
    sent: list[Any] = []

    async def connect(_t: modbus.Target, _s: float) -> Any:
        sent.append("connect")
        raise AssertionError("must not connect")

    with pytest.raises(ActionFailure) as info:
        asyncio.run(
            modbus.write_action(
                modbus.Device(connect),
                {"table": "holding", "address": 0, "values": [1]},
                _call({"host": "plc"}),
            )
        )
    assert info.value.error_class == "forbidden"
    assert sent == []


def test_input_registers_are_never_written() -> None:
    with pytest.raises(ActionFailure) as info:
        asyncio.run(
            modbus.write_action(
                modbus.Device(),
                {"table": "input", "address": 0, "values": [1]},
                _call({"host": "plc", "writable": WRITABLE}),
            )
        )
    assert info.value.error_class == "invalid_input"


@pytest.mark.parametrize(
    "writable",
    [
        [{"table": "holding", "start": 0, "count": 2}],  # registers without a value range
        [{"table": "input", "start": 0, "count": 2, "min": 0, "max": 1}],
    ],
)
def test_connection_check_refuses_unsafe_write_ranges(writable: list[Any]) -> None:
    with pytest.raises(ActionFailure):
        modbus._check_connection({"host": "plc", "writable": writable})


def test_device_exception_gives_invalid_input() -> None:
    async def go(sim: Simulator) -> None:
        with pytest.raises(ActionFailure) as info:
            await modbus.read_action(
                modbus.Device(),
                {"table": "holding", "address": 990, "count": 20},
                _call(sim.config()),
            )
        assert info.value.error_class == "invalid_input"

    run(go)


# -- trigger -----------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


async def _poll(
    trigger: modbus.RegisterTrigger, sim: Simulator, config: dict[str, Any], position: Any
) -> dict[str, Any]:
    body = {
        "subscription": "s",
        "source": "urn:test",
        "position": position,
        "limit": 100,
        "config": config,
        "connection": {"config": sim.config()},
    }
    return await trigger.poll(body)


def test_trigger_reports_changes_only() -> None:
    async def go(sim: Simulator) -> list[list[Any]]:
        trigger = modbus.RegisterTrigger(modbus.Device(), Clock())
        config = {"table": "holding", "address": 5, "count": 2}
        seen, position = [], None
        for values in ([1, 2], [1, 2], [1, 3], [1, 3]):
            await sim.set("holding", 5, values)
            page = await _poll(trigger, sim, config, position)
            seen.append([e["data"]["values"] for e in page["events"]])
            position = page["position"]
        return seen

    assert run(go) == [[[1, 2]], [], [[1, 3]], []]


def test_trigger_deadband_and_min_interval_thin_out_a_fast_stream() -> None:
    """FA-36: a stream of values above GW-53 with deadband and sampling
    rate gives only the expected events."""

    async def go(sim: Simulator) -> list[int]:
        clock = Clock()
        trigger = modbus.RegisterTrigger(modbus.Device(), clock)
        config = {
            "table": "holding",
            "address": 0,
            "filter": {"deadband": 5, "min_interval": "10s"},
        }
        reported, position = [], None
        # 240 polls 0.125 s apart (8 per second) for 30 s; the value ramps up,
        # but every fourth poll returns to the last value (below the deadband).
        for n in range(240):
            await sim.set("holding", 0, [n if n % 4 else max(0, n - 3)])
            page = await _poll(trigger, sim, config, position)
            reported += [e["data"]["values"][0] for e in page["events"]]
            position = page["position"]
            clock.now += 0.125
        return reported

    # The first value, then one event per 10 s window: 3 of 240 polls.
    assert run(go) == [0, 77, 157]


def test_trigger_deadband_without_interval() -> None:
    async def go(sim: Simulator) -> list[int]:
        trigger = modbus.RegisterTrigger(modbus.Device(), Clock())
        config = {"table": "holding", "address": 0, "filter": {"deadband": 5}}
        reported, position = [], None
        for value in (0, 3, 5, 6, 8, 12, 2):
            await sim.set("holding", 0, [value])
            page = await _poll(trigger, sim, config, position)
            reported += [e["data"]["values"][0] for e in page["events"]]
            position = page["position"]
        return reported

    assert run(go) == [0, 6, 12, 2]


def test_trigger_threshold_reports_the_crossing() -> None:
    async def go(sim: Simulator) -> list[int]:
        trigger = modbus.RegisterTrigger(modbus.Device(), Clock())
        config = {
            "table": "holding",
            "address": 0,
            "filter": {"threshold": {"op": "gt", "value": 80}},
        }
        reported, position = [], None
        for value in (10, 85, 90, 70, 95):
            await sim.set("holding", 0, [value])
            page = await _poll(trigger, sim, config, position)
            reported += [e["data"]["values"][0] for e in page["events"]]
            position = page["position"]
        return reported

    assert run(go) == [85, 95]


def test_trigger_restarts_from_the_marker_without_a_second_event() -> None:
    """Hard stop after the poll: the same marker gives the same event id, a
    new marker gives no event for unchanged values (AR-54, AR-64)."""

    async def go(sim: Simulator) -> tuple[Any, Any, Any]:
        config = {"table": "holding", "address": 0}
        await sim.set("holding", 0, [7])
        first = await _poll(modbus.RegisterTrigger(modbus.Device(), Clock()), sim, config, None)
        again = await _poll(modbus.RegisterTrigger(modbus.Device(), Clock()), sim, config, None)
        after = await _poll(
            modbus.RegisterTrigger(modbus.Device(), Clock()), sim, config, first["position"]
        )
        return first, again, after

    first, again, after = run(go)
    assert [e["id"] for e in first["events"]] == [e["id"] for e in again["events"]]
    assert after["events"] == []


def test_poll_of_an_unreachable_device_answers_without_a_page() -> None:
    async def go() -> httpx.Response:
        app = modbus.create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await http.post(
                "/v1/triggers/registers:poll",
                json={
                    "subscription": "s",
                    "source": "urn:t",
                    "position": None,
                    "limit": 10,
                    "config": {"table": "holding", "address": 0},
                    "connection": {"config": {"host": "plc", "via": "127.0.0.1:1"}},
                },
            )

    r = asyncio.run(go())
    assert r.status_code == 503
    assert r.json()["reason"] == "retryable"


# -- conformance ---------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["read", "write"])
def test_modbus_passes_core_and_pull(action: str) -> None:
    async def go(sim: Simulator) -> Any:
        await sim.set("holding", 100, [5])
        target = Target(
            action=action,
            input=(
                {"table": "holding", "address": 100}
                if action == "read"
                else {"table": "holding", "address": 100, "values": [7]}
            ),
            invalid_input={"table": "nowhere", "address": 0},
            trigger="registers",
            trigger_config={"table": "holding", "address": 100},
            connection=sim.config(writable=WRITABLE),
        )
        transport = httpx.ASGITransport(app=modbus.create_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, ["core", "pull"])

    report = run(go)
    assert report.passed, [r for r in report.results if not r.passed]
    assert {r.level for r in report.results} == {"core", "pull"}
