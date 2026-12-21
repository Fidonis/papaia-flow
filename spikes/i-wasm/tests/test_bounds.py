"""Probes of ADR 0195 against the real runtime: time by fuel and by epoch,
memory by the store limit, no imports, I/O only through the memory, one
process per call without the environment of the host."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

from sandbox import Bounds, call  # noqa: E402

# Reverses the input bytes in place: a pure function over the memory.
REVERSE = """
(module
  (memory (export "memory") 1)
  (func (export "run") (param $n i32) (result i32)
    (local $i i32) (local $j i32) (local $t i32)
    (local.set $j (i32.sub (local.get $n) (i32.const 1)))
    (block $done
      (loop $next
        (br_if $done (i32.ge_s (local.get $i) (local.get $j)))
        (local.set $t (i32.load8_u (local.get $i)))
        (i32.store8 (local.get $i) (i32.load8_u (local.get $j)))
        (i32.store8 (local.get $j) (local.get $t))
        (local.set $i (i32.add (local.get $i) (i32.const 1)))
        (local.set $j (i32.sub (local.get $j) (i32.const 1)))
        (br $next)))
    (local.get $n)))
"""
LOOP = """
(module
  (memory (export "memory") 1)
  (func (export "run") (param i32) (result i32)
    (loop $forever (br $forever))
    (i32.const 0)))
"""
# Grows the memory page by page until the grow fails, then traps.
GROW = """
(module
  (memory (export "memory") 1)
  (func (export "run") (param i32) (result i32)
    (block $refused
      (loop $more
        (br_if $refused (i32.eq (memory.grow (i32.const 16)) (i32.const -1)))
        (br $more)))
    unreachable))
"""
IMPORTS = {
    "network": '(import "env" "fetch" (func (param i32) (result i32)))',
    "files": '(import "wasi_snapshot_preview1" "path_open" (func (param i32 i32 i32 i32 i32 i64 i64 i32 i32) (result i32)))',
    "clock": '(import "wasi_snapshot_preview1" "clock_time_get" (func (param i32 i64 i32) (result i32)))',
    "random": '(import "wasi_snapshot_preview1" "random_get" (func (param i32 i32) (result i32)))',
}


def test_a_pure_function_reads_and_writes_only_its_memory() -> None:
    got = call(REVERSE, b'{"a": 1}')
    assert got.ok, got.error
    assert got.output == b'}1 :"a"{'


def test_fuel_ends_an_endless_loop() -> None:
    got = call(LOOP, b"", Bounds(fuel=1_000_000, seconds=30))
    assert not got.ok
    assert "fuel" in got.error.lower()
    assert got.elapsed_ms < 2000  # noqa: PLR2004


def test_the_epoch_deadline_ends_an_endless_loop_with_fuel_to_spare() -> None:
    started = time.perf_counter()
    got = call(LOOP, b"", Bounds(fuel=2**62, seconds=0.5))
    elapsed = time.perf_counter() - started
    assert not got.ok
    assert "interrupt" in got.error.lower() or "epoch" in got.error.lower(), got.error
    assert 0.4 < elapsed < 2.0  # noqa: PLR2004


@pytest.mark.parametrize("limit_mib", [1, 64, 256])
def test_the_memory_limit_holds(limit_mib: int) -> None:
    got = call(GROW, b"", Bounds(memory_bytes=limit_mib * 1024 * 1024))
    assert not got.ok
    assert "unreachable" in got.error.lower(), got.error


@pytest.mark.parametrize("kind", sorted(IMPORTS))
def test_a_module_with_any_import_never_runs(kind: str) -> None:
    wat = f'(module {IMPORTS[kind]} (memory (export "memory") 1) (func (export "run") (param i32) (result i32) (local.get 0)))'
    got = call(wat, b"x")
    assert not got.ok
    assert "unknown import" in got.error.lower(), got.error


def test_input_beyond_the_bound_is_refused_before_any_run() -> None:
    assert call(REVERSE, b"x" * (1024 * 1024 + 1)).error == "input too large"


def test_one_process_per_call_without_the_environment(tmp_path: Path) -> None:
    module = tmp_path / "reverse.wat"
    module.write_text(REVERSE)
    env = {"PATH": os.environ.get("PATH", "")}  # no credentials, no tokens
    started = time.perf_counter()
    done = subprocess.run(  # noqa: S603
        [sys.executable, str(HERE / "sandbox.py"), str(module)],
        input=b"abc",
        capture_output=True,
        env=env,
        timeout=20,
        check=True,
    )
    wall_ms = (time.perf_counter() - started) * 1000
    result = json.loads(done.stdout)
    assert result["ok"] and result["output"] == "cba"
    print(f"process start and call: {wall_ms:.0f} ms, call alone: {result['elapsed_ms']} ms")
