"""Evaluation with a hard time limit enforced from outside (P-42, SE-30, T-33).

The evaluator keeps one warm helper process per candidate. A request that has
not answered when the limit expires gets SIGKILL; the evaluator waits until the
process is gone, reports the time from submission to confirmed termination and
starts a fresh helper for the next request (start time reported separately).
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent.parent


@dataclass
class Outcome:
    status: str  # "ok", "error", "timeout"
    elapsed_ms: float  # submission -> answer, or submission -> helper confirmed dead
    value: Any = None
    message: str = ""
    respawn_ms: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)


class Evaluator:
    def __init__(self, candidate: str, limit_ms: float = 50.0) -> None:
        self.candidate = candidate
        self.limit_ms = limit_ms
        self.proc: subprocess.Popen[bytes] | None = None
        self.spawn_ms = self._spawn()

    def _spawn(self) -> float:
        start = time.perf_counter()
        # Empty environment on purpose: the helper never sees tokens or secrets.
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(HERE)}
        self.proc = subprocess.Popen(  # noqa: S603 - fixed argv
            [sys.executable, "-m", "celspike.worker", self.candidate],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=str(HERE),
        )
        assert self.proc.stdout is not None  # noqa: S101
        line = self.proc.stdout.readline()
        if not line or not json.loads(line).get("ready"):
            raise RuntimeError("helper did not start")
        return (time.perf_counter() - start) * 1000

    def evaluate(self, expr: str, data: dict[str, Any]) -> Outcome:
        proc = self.proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None  # noqa: S101
        payload = (json.dumps({"expr": expr, "data": data}, default=str) + "\n").encode()
        start = time.perf_counter()
        proc.stdin.write(payload)
        proc.stdin.flush()
        deadline = start + self.limit_ms / 1000
        fd = proc.stdout.fileno()
        remaining = deadline - time.perf_counter()
        ready, _, _ = select.select([fd], [], [], max(remaining, 0))
        if ready:
            line = proc.stdout.readline()
            elapsed = (time.perf_counter() - start) * 1000
            resp = json.loads(line)
            if resp["ok"]:
                return Outcome("ok", elapsed, value=resp["value"])
            return Outcome(
                "error", elapsed, message=resp["message"], extra={"phase": resp["phase"]}
            )
        # Time limit reached: kill from outside and confirm termination.
        kill_at = time.perf_counter()
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait()
        dead_at = time.perf_counter()
        respawn = self._spawn()
        return Outcome(
            "timeout",
            (dead_at - start) * 1000,
            respawn_ms=respawn,
            extra={
                "kill_after_ms": (kill_at - start) * 1000,
                "kill_to_dead_ms": (dead_at - kill_at) * 1000,
            },
        )

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
