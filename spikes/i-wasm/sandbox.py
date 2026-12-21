"""One call of a module in a store with fuel, an epoch deadline and a
memory limit, and no imports. Input goes into the exported memory, output
comes back from it. Throw-away code (spikes/README.md)."""

from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import dataclass

import wasmtime

IO_MAX_BYTES = 1024 * 1024


@dataclass(frozen=True)
class Bounds:
    fuel: int = 50_000_000
    seconds: float = 1.0
    memory_bytes: int = 64 * 1024 * 1024


@dataclass(frozen=True)
class Result:
    ok: bool
    output: bytes = b""
    error: str = ""
    elapsed_ms: float = 0.0


def _engine() -> wasmtime.Engine:
    config = wasmtime.Config()
    config.consume_fuel = True
    config.epoch_interruption = True
    return wasmtime.Engine(config)


def call(wat: str, data: bytes, bounds: Bounds = Bounds()) -> Result:
    """Runs ``run(len) -> len`` of the module on ``data``."""
    if len(data) > IO_MAX_BYTES:
        return Result(False, error="input too large")
    started = time.perf_counter()
    engine = _engine()
    store = wasmtime.Store(engine)
    store.set_limits(memory_size=bounds.memory_bytes)
    store.set_fuel(bounds.fuel)
    store.set_epoch_deadline(1)
    timer = threading.Timer(bounds.seconds, engine.increment_epoch)
    timer.start()
    try:
        module = wasmtime.Module(engine, wat)
        # An empty linker: any import of the module fails here.
        instance = wasmtime.Linker(engine).instantiate(store, module)
        exports = instance.exports(store)
        memory = exports["memory"]
        run = exports["run"]
        assert isinstance(memory, wasmtime.Memory)
        assert isinstance(run, wasmtime.Func)
        if memory.data_len(store) < len(data):
            return Result(False, error="input does not fit the memory")
        memory.write(store, data, 0)
        size = run(store, len(data))
        if not isinstance(size, int) or not 0 <= size <= min(IO_MAX_BYTES, memory.data_len(store)):
            return Result(False, error="output size out of bounds")
        out = bytes(memory.read(store, 0, size))
        return Result(True, out, elapsed_ms=(time.perf_counter() - started) * 1000)
    except (wasmtime.WasmtimeError, wasmtime.Trap) as exc:
        code = getattr(exc, "trap_code", None)
        lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
        # The cause stands after the backtrace; the trap code names it.
        message = f"{code}: {lines[-1]}" if code is not None and lines else " ".join(lines[-2:])
        return Result(False, error=message, elapsed_ms=(time.perf_counter() - started) * 1000)
    finally:
        timer.cancel()


def main() -> None:
    """Process entry: the module text as argument, input on stdin, a JSON
    line with the result on stdout. One process per call (ADR 0195)."""
    wat = open(sys.argv[1], encoding="utf-8").read()  # noqa: SIM115, PTH123
    result = call(wat, sys.stdin.buffer.read(IO_MAX_BYTES + 1))
    print(
        json.dumps(
            {
                "ok": result.ok,
                "output": result.output.decode("utf-8", "replace"),
                "error": result.error,
                "elapsed_ms": round(result.elapsed_ms, 2),
            }
        )
    )


if __name__ == "__main__":
    main()
