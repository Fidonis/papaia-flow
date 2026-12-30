"""Expression evaluation in its own process with hard limits (AR-07, FLO-54).

The evaluator keeps one warm helper process. A request that has not answered
when the limit of P-42 expires gets SIGKILL; the evaluator waits until the
helper is gone and starts a fresh one. The helper runs with an empty
environment and has no function that reaches files, the network or the
environment (AR-09); every expression is checked against the subset and the
bounds of ``docs/cel-subset.md`` before it is sent.

The limit is wall-clock time, so a helper the host did not schedule exceeds it
without having done any work. A request that ran out of time is therefore sent
once more, to the fresh helper and with the same limit; the second time is
final (addendum to ADR 0135).

Memory (FLO-54): a request larger than :data:`MEMORY_LIMIT_BYTES` is refused
before it is sent. On Linux, where the product runs, the helper caps its own
address space at its warm size plus the limit; an evaluation that needs more
ends with :class:`ExpressionMemoryError`. A helper that reports the limit, or
that ended, is replaced; the request is tried once more in the fresh helper
unless a helper without earlier requests reported the limit, so memory the
helper kept from earlier requests never fails an expression that fits.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import select
import signal
import subprocess
import sys
import threading
import time
from typing import Any

from papaia_flow_definition.expressions import ExpressionError, check

log = logging.getLogger("papaia.flow.evaluator")

LIMIT_MS = 50.0  # P-42; stricter than the 100 ms of FLO-54
ABORT_LIMIT_MS = 100.0  # submission to confirmed termination (spike c threshold)
MEMORY_LIMIT_BYTES = 16 * 1024 * 1024  # FLO-54


class ExpressionFailedError(Exception):
    """The expression is outside the subset or failed to evaluate. ``code``
    is the reason in the error catalogue; it never holds data of the run."""

    code = "FLOW-EXPR-FAILED"


class ExpressionTimeoutError(ExpressionFailedError):
    code = "FLOW-EXPR-TIMEOUT"

    def __init__(self, elapsed_ms: float) -> None:
        super().__init__(
            f"{self.code}: expression exceeded {LIMIT_MS:g} ms; aborted after {elapsed_ms:.1f} ms"
        )
        self.elapsed_ms = elapsed_ms


class ExpressionMemoryError(ExpressionFailedError):
    code = "FLOW-EXPR-MEMORY"

    def __init__(self) -> None:
        mebibytes = MEMORY_LIMIT_BYTES // (1024 * 1024)
        super().__init__(
            f"{self.code}: the expression and its run data need more than {mebibytes} MiB"
        )


def _encode(value: Any) -> Any:
    if isinstance(value, dt.datetime):
        return value.astimezone(dt.UTC).isoformat()
    raise TypeError(f"unsupported value {type(value).__name__}")


class Evaluator:
    def __init__(self, limit_ms: float = LIMIT_MS) -> None:
        self.limit_ms = limit_ms
        self.memory_enforced = False
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._served = 0
        self._spawn()

    def _spawn(self) -> None:
        # Empty environment on purpose; only what the interpreter needs to start.
        env = {"PATH": os.defpath, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
        self._proc = subprocess.Popen(  # noqa: S603 - fixed argv
            [sys.executable, "-m", "papaia_flow_interpreter._helper", str(MEMORY_LIMIT_BYTES)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=True,
        )
        assert self._proc.stdout is not None  # noqa: S101
        line = self._proc.stdout.readline()
        ready = json.loads(line) if line else {}
        if not ready.get("ready"):
            raise RuntimeError("expression helper did not start")
        self.memory_enforced = bool(ready.get("memory_limit"))
        self._served = 0

    def _replace(self) -> None:
        proc = self._proc
        if proc is not None:
            if proc.poll() is None:
                os.kill(proc.pid, signal.SIGKILL)
            proc.wait()
            _close_streams(proc)
        self._spawn()

    def _exchange(self, payload: bytes, limit_ms: float | None) -> dict[str, Any] | None:
        """One request to the helper; ``None`` when the helper ended."""
        proc = self._proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None  # noqa: S101
        start = time.perf_counter()
        try:
            proc.stdin.write(payload)
            proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            return None
        timeout = (
            None if limit_ms is None else max(start + limit_ms / 1000 - time.perf_counter(), 0)
        )
        ready, _, _ = select.select([proc.stdout.fileno()], [], [], timeout)
        if not ready:
            os.kill(proc.pid, signal.SIGKILL)
            proc.wait()
            elapsed = (time.perf_counter() - start) * 1000
            _close_streams(proc)
            self._spawn()
            raise ExpressionTimeoutError(elapsed)
        try:
            response: dict[str, Any] = json.loads(proc.stdout.readline())
        except ValueError:  # nothing, or half a line of a helper that ended
            return None
        return response

    def _exchange_again(self, payload: bytes, limit_ms: float | None) -> dict[str, Any] | None:
        """:meth:`_exchange`, tried once more after the time limit."""
        try:
            return self._exchange(payload, limit_ms)
        except ExpressionTimeoutError as exc:
            log.warning("%s; evaluated once more in a fresh helper", exc)
            return self._exchange(payload, limit_ms)

    def _request(self, request: dict[str, Any], limit_ms: float | None) -> Any:
        payload = (json.dumps(request, default=_encode) + "\n").encode()
        if len(payload) > MEMORY_LIMIT_BYTES:
            raise ExpressionMemoryError
        with self._lock:
            response = self._exchange_again(payload, limit_ms)
            if response is None or response.get("memory"):
                # The helper is replaced in every case: after a failed
                # allocation its input may be half read. A helper that ended
                # may have been gone before the request; one that reports the
                # limit after earlier requests may hold their memory.
                retry = response is None or self._served > 0
                self._replace()
                if retry:
                    response = self._exchange(payload, limit_ms)
                    if response is None or response.get("memory"):
                        self._replace()
            self._served += 1
        if response is None:
            if self.memory_enforced:
                raise ExpressionMemoryError
            raise ExpressionFailedError("the expression helper ended during the evaluation")
        if response.get("memory"):
            raise ExpressionMemoryError
        if not response["ok"]:
            raise ExpressionFailedError(response["message"])
        return response["value"]

    def evaluate(self, expr: str, data: dict[str, Any], *, checked: bool = True) -> Any:
        """Value of ``expr`` over ``data`` (the roots of the expression language).

        ``checked=False`` skips the subset check; only for tests of the limit.
        """
        if checked:
            try:
                check(expr)
            except ExpressionError as exc:
                failed = ExpressionFailedError(f"{exc.code}: {exc}")
                failed.code = exc.code
                raise failed from exc
        return self._request({"expr": expr, "data": data}, self.limit_ms)

    def helper_environment(self) -> list[str]:
        """Names of the environment variables the helper sees (AR-09 test)."""
        value: list[str] = self._request({"op": "environment"}, None)
        return value

    def helper_pid(self) -> int:
        """Process id of the helper that answers the next request."""
        proc = self._proc
        if proc is None:
            raise RuntimeError("the evaluator is closed")
        return proc.pid

    def close(self) -> None:
        proc = self._proc
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            _close_streams(proc)
        self._proc = None


def _close_streams(proc: subprocess.Popen[bytes]) -> None:
    for stream in (proc.stdin, proc.stdout):
        if stream is not None:
            # Unsent bytes of a helper that ended.
            with contextlib.suppress(BrokenPipeError):
                stream.close()
