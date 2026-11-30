"""Helper process: evaluates CEL expressions, nothing else (SE-30).

Started by sandbox.Evaluator with an empty environment (no tokens, no
credentials, no proxy settings). Protocol: one JSON object per line on stdin
({"expr": ..., "data": ...}), one JSON object per line on stdout. The parent
enforces the time limit by killing this process from outside.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from typing import Any

from celspike import candidates


def _decode(data: dict[str, Any]) -> dict[str, Any]:
    if isinstance(data.get("now"), str):
        data["now"] = dt.datetime.fromisoformat(data["now"].replace("Z", "+00:00"))
    return data


def main() -> int:
    cand = candidates.load(sys.argv[1])
    cache: dict[str, Any] = {}
    out = sys.stdout
    out.write(json.dumps({"ready": True}) + "\n")
    out.flush()
    for line in sys.stdin:
        req = json.loads(line)
        try:
            handle = cache.get(req["expr"])
            if handle is None:
                handle = cand.compile(req["expr"])
                cache[req["expr"]] = handle
            value = cand.evaluate(handle, _decode(req.get("data") or {}))
            resp: dict[str, Any] = {"ok": True, "value": value}
        except candidates.CompileError as exc:
            resp = {"ok": False, "phase": "compile", "message": str(exc)[:500]}
        except candidates.EvalError as exc:
            resp = {"ok": False, "phase": "eval", "message": str(exc)[:500]}
        out.write(json.dumps(resp, default=str) + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
