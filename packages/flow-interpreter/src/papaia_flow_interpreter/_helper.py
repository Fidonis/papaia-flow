"""Helper process: evaluates CEL expressions, nothing else (AR-07, SE-30).

Started by :class:`papaia_flow_interpreter.evaluator.Evaluator` with an empty
environment: no tokens, no credentials, no proxy settings (AR-09). Protocol:
one JSON object per line on stdin, one per line on stdout. The parent enforces
the time limit by killing this process from outside (P-42).

Memory (FLO-54): the only argument is the limit in bytes. On Linux the helper
caps its address space at its size after warming up plus the limit, so the
kernel refuses what an evaluation asks for beyond it; the failed allocation is
answered with ``memory`` and the parent replaces this process. An answer
larger than the limit is refused the same way. The helper compiles no
expression longer than the limit of the check.
"""

from __future__ import annotations

import datetime as dt
import gc
import json
import os
import platform
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cel_expr_python import cel

from papaia_flow_definition import functions
from papaia_flow_definition.expressions import MAX_LENGTH, ROOTS

CACHE_ENTRIES = 64  # compiled expressions kept; they count against the limit
_MEMORY = {"ok": False, "memory": True, "message": "memory limit"}


def _plain(value: Any) -> Any:  # noqa: PLR0911 - one rule per type
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, bytes | bytearray):
        raise TypeError("bytes are not a value of a run")
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, Mapping):
        return {str(_plain(k)): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    raise TypeError(f"unsupported value {type(value).__name__}")


def _answer(request: dict[str, Any], env: Any, cache: dict[str, Any]) -> dict[str, Any]:
    if request.get("op") == "environment":
        return {"ok": True, "value": sorted(os.environ)}
    expr = request["expr"]
    if len(expr) > MAX_LENGTH:
        return {"ok": False, "message": f"FLOW-EXPR-TOO-LONG: more than {MAX_LENGTH} characters"}
    handle = cache.get(expr)
    if handle is None:
        handle = env.compile(expr)
        if len(cache) >= CACHE_ENTRIES:
            cache.clear()
        cache[expr] = handle
    data = dict(request["data"])
    data["now"] = dt.datetime.fromisoformat(data["now"])
    result = handle.eval(data=data)
    if result.type() == cel.Type.ERROR:
        return {"ok": False, "message": str(result.value())[:500]}
    return {"ok": True, "value": _plain(result.plain_value())}


def _limit_memory(limit: int) -> bool:
    """Cap the address space at the present size plus ``limit`` (Linux)."""
    if platform.system() != "Linux":
        return False
    import resource  # noqa: PLC0415 - not on every platform

    pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[0])
    wanted = pages * resource.getpagesize() + limit
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY:
        wanted = min(wanted, hard)
    resource.setrlimit(resource.RLIMIT_AS, (wanted, hard))
    return True


def main(argv: list[str]) -> int:
    limit = int(argv[0])
    types = {name: cel.Type.DYN for name in ROOTS} | {"now": cel.Type.TIMESTAMP}
    env = cel.NewEnv(variables=types, functions=list(functions.declarations()))
    cache: dict[str, Any] = {}
    # Warm up before the cap, so what the first evaluation loads is not counted.
    warm: dict[str, Any] = {name: {} for name in ROOTS} | {"now": "2026-01-01T00:00:00+00:00"}
    _answer({"expr": "size(string(trigger)) + 1", "data": warm}, env, cache)
    cache.clear()
    gc.collect()
    enforced = _limit_memory(limit)
    out = sys.stdout
    out.write(json.dumps({"ready": True, "memory_limit": enforced}) + "\n")
    out.flush()
    while True:
        line = ""
        try:
            line = sys.stdin.readline()
            if not line:
                return 0
            try:
                response = _answer(json.loads(line), env, cache)
            except MemoryError:
                raise
            except Exception as exc:  # noqa: BLE001 - every failure is an answer
                response = {"ok": False, "message": str(exc)[:500]}
            text = json.dumps(response)
            if len(text) > limit:
                text = json.dumps(_MEMORY)
        except MemoryError:
            line = ""  # let go of the request before answering
            cache.clear()
            gc.collect()
            text = json.dumps(_MEMORY)
        out.write(text + "\n")
        out.flush()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
