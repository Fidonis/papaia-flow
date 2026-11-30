"""Time limit and abort measurements (P-42 50 ms, abort <= 100 ms, T-33).

Usage: uv run --locked --group unverified python run_timing.py [--repeat N] [--out DIR]
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
from pathlib import Path
from typing import Any

from celspike import candidates
from celspike.expressions import ALL_EXPRESSIONS
from celspike.fixtures import NOW, default_activation
from celspike.sandbox import Evaluator

HERE = Path(__file__).resolve().parent
LIMIT_MS = 50.0


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(p / 100 * len(ordered) + 0.5) - 1))
    return round(ordered[k], 3)


def stats(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "p50": pct(values, 50),
        "p95": pct(values, 95),
        "max": round(max(values), 3),
        "mean": round(statistics.fmean(values), 3),
    }


def activation(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    data = default_activation()
    data["now"] = NOW.isoformat()
    if extra:
        data["input"] = {**data["input"], **extra}
    return data


def run(name: str, repeat: int) -> dict[str, Any]:
    ev = Evaluator(name, LIMIT_MS)
    result: dict[str, Any] = {"spawn_ms": round(ev.spawn_ms, 1)}
    # 1. Ordinary expressions of R1 and X1 through the helper.
    lat = []
    errors: dict[str, str] = {}
    for _ in range(repeat):
        for expr in ALL_EXPRESSIONS:
            out = ev.evaluate(expr, activation())
            lat.append(out.elapsed_ms)
            if out.status != "ok":
                errors[expr] = out.status + ": " + out.message[:120]
    result["r1_x1_latency_ms"] = stats(lat)
    result["r1_x1_errors"] = errors
    # 2. Regex bomb (T-33): catastrophic for a backtracking engine.
    bombs = {}
    for n in (30, 10_000, 1_000_000):
        outs = [
            ev.evaluate("input.s.matches('(a+)+$')", activation({"s": "a" * n + "!"}))
            for _ in range(5)
        ]
        bombs[str(n)] = {
            "status": [o.status for o in outs],
            "elapsed_ms": [round(o.elapsed_ms, 2) for o in outs],
        }
    result["regex_bomb"] = bombs
    # 3. CPU-bound expression far beyond the limit: must be killed from outside.
    # Nested comprehensions hit the built-in iteration budget of cel-expr-python
    # within 1 ms, so the long-running case scans a 4 MB string 5000 times.
    heavy = "input.l.all(a, !input.s.contains('zz'))"
    data = activation({"l": list(range(5000)), "s": "a" * 4_000_000})
    outs = [ev.evaluate(heavy, data) for _ in range(repeat)]
    result["heavy"] = {
        "status": sorted({o.status for o in outs}),
        "abort_total_ms": stats([o.elapsed_ms for o in outs if o.status == "timeout"] or [0.0]),
        "kill_to_dead_ms": stats(
            [o.extra.get("kill_to_dead_ms", 0.0) for o in outs if o.status == "timeout"] or [0.0]
        ),
        "respawn_ms": stats([o.respawn_ms for o in outs if o.status == "timeout"] or [0.0]),
        "non_timeout_elapsed_ms": [round(o.elapsed_ms, 1) for o in outs if o.status != "timeout"],
    }
    # 4. Built-in iteration budget (finding for cel-expr-python): nested loops.
    nested = ev.evaluate(
        "input.l.all(a, input.l.all(b, a + b >= 0))", activation({"l": list(range(100))})
    )
    result["nested_100x100"] = {
        "status": nested.status,
        "elapsed_ms": round(nested.elapsed_ms, 2),
        "message": nested.message[:160],
    }
    ev.close()
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--out", type=Path, default=HERE.parent.parent / "docs/m0/raw/c")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    report = {
        "platform": platform.platform(),
        "limit_ms": LIMIT_MS,
        "candidates": {n: run(n, args.repeat) for n in candidates.available()},
    }
    text = json.dumps(report, indent=1)
    print(text)
    (args.out / f"timing-{platform.system().lower()}-{platform.machine()}.json").write_text(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
