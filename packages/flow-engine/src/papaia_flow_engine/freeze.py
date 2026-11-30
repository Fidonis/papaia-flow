"""Detection of a freeze of ``flow-control`` (OP-92).

When the process was paused (for example by a backup with ``docker pause``),
its loop sees a gap between two ticks. The gap is added to every running lease
before the reaper runs, so that workers are not fenced because ``flow-control``
itself stood still.
"""

from __future__ import annotations

import time
from collections.abc import Callable


class GapDetector:
    def __init__(self, tick_interval_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        if tick_interval_s <= 0:
            raise ValueError("tick_interval_s must be positive")
        self._interval = tick_interval_s
        self._clock = clock
        self._last: float | None = None

    def tick(self) -> float:
        """Return the time the loop stood still beyond its interval (0 if none)."""
        now = self._clock()
        last, self._last = self._last, now
        if last is None:
            return 0.0
        # Twice the interval tolerates scheduling jitter of a busy event loop.
        gap = now - last - self._interval
        return gap if gap > self._interval else 0.0
