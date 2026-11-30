"""Modbus TCP demonstration device of the dev profile ``flow-modbus``.

Not part of the product. Holding registers 0-1 carry a temperature as
float32 that drifts every second; holding register 10 is a set point the
provider may write. Listens on port 5020 of its own network only.
"""

from __future__ import annotations

import asyncio
import math
import struct
import time

from pymodbus.datastore import (
    ModbusDeviceContext,
    ModbusSequentialDataBlock,
    ModbusServerContext,
)
from pymodbus.server import ModbusTcpServer


def _float_words(value: float) -> list[int]:
    raw = struct.pack(">f", value)
    return [struct.unpack(">H", raw[i : i + 2])[0] for i in (0, 2)]


async def main() -> None:
    holding = ModbusSequentialDataBlock(1, [0] * 100)  # type: ignore[no-untyped-call]
    device = ModbusDeviceContext(hr=holding)
    server = ModbusTcpServer(
        ModbusServerContext(devices=device, single=True),
        address=("0.0.0.0", 5020),  # noqa: S104 - own demonstration network only
    )
    serving = asyncio.create_task(server.serve_forever())
    start = time.monotonic()
    writer = None
    while not serving.done():
        temperature = 20.0 + 5.0 * math.sin((time.monotonic() - start) / 60.0)
        if writer is None:
            from pymodbus.client import AsyncModbusTcpClient  # noqa: PLC0415

            writer = AsyncModbusTcpClient("127.0.0.1", port=5020, timeout=2)
            await writer.connect()
        await writer.write_registers(0, _float_words(round(temperature, 2)))
        await asyncio.sleep(1.0)


if __name__ == "__main__":
    asyncio.run(main())
