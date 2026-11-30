"""Buffer of events Flow has not confirmed yet (GW-56, AR-55, AR-64).

The contract obliges a provider to hold events while Flow answers ``429`` or
is not reachable, and to stop taking events from its source when the buffer
is full. GW-56 sets the size:

* :class:`Buffer`: in memory, 1,000 events or 10 minutes;
* :class:`DiskBuffer`: for providers at the network edge, 100,000 events or
  24 hours on disk. It survives a hard abort of the process: an event is
  written and synced before :meth:`DiskBuffer.add` returns, so the provider
  acknowledges its source only for events that are on disk. An event ``id``
  assigned on first receipt (AR-64, strategy ``assigned``) is stored with the
  event and every repeat reads it from the buffer.

Both keep the order of arrival. ``peek`` gives the oldest events,
``confirm(n)`` drops the oldest ``n`` once Flow confirmed them.
"""

from __future__ import annotations

import collections
import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from papaia_flow_sdk.telemetry import TELEMETRY, ProviderTelemetry

# GW-56: obligation of every provider, and of providers at the network edge.
MEMORY_MAX_EVENTS = 1000
MEMORY_MAX_AGE_S = 600.0
EDGE_MAX_EVENTS = 100_000
EDGE_MAX_AGE_S = 24 * 3600.0


class BufferFullError(Exception):
    """GW-56 reached: the provider stops taking events from its source."""


@dataclass
class Buffer:
    """Events not yet confirmed by Flow, in memory (GW-56: 1,000 events or 10 minutes)."""

    max_events: int = MEMORY_MAX_EVENTS
    max_age_s: float = MEMORY_MAX_AGE_S
    clock: Callable[[], float] = time.monotonic
    telemetry: ProviderTelemetry | None = None
    _items: collections.deque[tuple[float, dict[str, Any]]] = field(
        default_factory=collections.deque, init=False
    )

    def __len__(self) -> int:
        return len(self._items)

    def add(self, event: dict[str, Any]) -> None:
        if self.full():
            (self.telemetry or TELEMETRY).event("buffer_full")
            raise BufferFullError(f"{len(self._items)} events buffered")
        self._items.append((self.clock(), event))

    def full(self) -> bool:
        if len(self._items) >= self.max_events:
            return True
        return bool(self._items) and self.clock() - self._items[0][0] >= self.max_age_s

    def peek(self, n: int) -> list[dict[str, Any]]:
        return [e for _, e in list(self._items)[:n]]

    def confirm(self, n: int) -> None:
        for _ in range(min(n, len(self._items))):
            self._items.popleft()


class DiskBuffer:
    """Events not yet confirmed by Flow, on disk (GW-56 at the network edge:
    100,000 events or 24 hours).

    One file per subscription. SQLite of the standard library in WAL mode
    with full sync; every ``add`` is one transaction. The clock is wall time
    because the age must hold across restarts.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_events: int = EDGE_MAX_EVENTS,
        max_age_s: float = EDGE_MAX_AGE_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = path
        self.max_events = max_events
        self.max_age_s = max_age_s
        self.clock = clock
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS events ("
            " seq INTEGER PRIMARY KEY AUTOINCREMENT,"
            " added REAL NOT NULL,"
            " event TEXT NOT NULL)"
        )

    def close(self) -> None:
        self._db.close()

    def __len__(self) -> int:
        row = self._db.execute("SELECT count(*) FROM events").fetchone()
        return int(row[0])

    def full(self) -> bool:
        count, oldest = self._db.execute("SELECT count(*), min(added) FROM events").fetchone()
        if count >= self.max_events:
            return True
        return oldest is not None and self.clock() - float(oldest) >= self.max_age_s

    def add(self, event: dict[str, Any]) -> None:
        """Store the event; returns only when it is on disk."""
        if self.full():
            raise BufferFullError(f"{len(self)} events buffered")
        text = json.dumps(event, separators=(",", ":"), sort_keys=True)
        self._db.execute("INSERT INTO events (added, event) VALUES (?, ?)", (self.clock(), text))

    def peek(self, n: int) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT event FROM events ORDER BY seq LIMIT ?", (n,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def confirm(self, n: int) -> None:
        self._db.execute(
            "DELETE FROM events WHERE seq IN (SELECT seq FROM events ORDER BY seq LIMIT ?)", (n,)
        )
