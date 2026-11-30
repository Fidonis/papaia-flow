"""Modbus TCP stand-in (holding registers 0..2 = 11, 22, 33)."""

from pymodbus.datastore import ModbusDeviceContext, ModbusSequentialDataBlock, ModbusServerContext
from pymodbus.server import StartTcpServer

store = ModbusDeviceContext(hr=ModbusSequentialDataBlock(1, [11, 22, 33] + [0] * 7))
StartTcpServer(context=ModbusServerContext(devices=store, single=True), address=("0.0.0.0", 5020))  # noqa: S104
