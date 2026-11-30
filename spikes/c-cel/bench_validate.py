"""p95 of POST /v1/validate for a definition with 500 steps (GW-14; threshold
<= 150 ms, proposal M0). Server and client run on the same host.

Usage: uv run --locked python bench_validate.py [--requests N] [--port P] [--out DIR]
"""

from __future__ import annotations

import argparse
import json
import platform
import threading
import time
import urllib.request
from pathlib import Path

from celspike.server import serve

HERE = Path(__file__).resolve().parent


def definition(steps: int) -> str:
    lines = ["apiVersion: flow.papaia/v1beta1", "kind: Workflow", "spec:", "  steps:"]
    for i in range(steps):
        prev = f"s{i - 1}" if i else "start"
        lines += [
            f"    - id: s{i}",
            "      type: mcp@1",
            f'      when: "${{size(steps.{prev}.output.items) > 0 && trigger.data.n > {i}}}"',
            "      input:",
            f'        title: "Item ${{steps.{prev}.output.items[0].name}}'
            ' for ${trigger.data.from}"',
            f"        flag: \"${{steps.{prev}.output.ok ? 'yes' : 'no'}}\"",
        ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--port", type=int, default=56302)
    parser.add_argument("--out", type=Path, default=HERE.parent.parent / "docs/m0/raw/c")
    args = parser.parse_args()
    body = definition(500).encode()
    server = serve(args.port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{args.port}/v1/validate"
    times = []
    result = {}
    for i in range(args.requests + 5):
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",  # noqa: S310
            headers={"Content-Type": "application/yaml"},
        )
        start = time.perf_counter()
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
            result = json.load(resp)
        if i >= 5:  # first five are warm-up  # noqa: PLR2004
            times.append((time.perf_counter() - start) * 1000)
    server.shutdown()
    times.sort()
    report = {
        "platform": platform.platform(),
        "steps": 500,
        "expressions": len(result["expressions"]),
        "errors": len(result["errors"]),
        "requests": len(times),
        "p50_ms": round(times[len(times) // 2], 2),
        "p95_ms": round(times[int(len(times) * 0.95) - 1], 2),
        "max_ms": round(times[-1], 2),
        "raw_ms": [round(t, 2) for t in times],
    }
    print(json.dumps({k: v for k, v in report.items() if k != "raw_ms"}))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / f"validate-{platform.system().lower()}-{platform.machine()}.json").write_text(
        json.dumps(report, indent=1)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
