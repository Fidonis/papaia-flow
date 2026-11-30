"""Wake-up of the assignment loop (OP-09, GW-44).

``NOTIFY`` on a dedicated ``LISTEN`` connection is only a wake-up call; the
loop polls at least every ``poll_interval`` seconds (≤ 1 s) even when no
notification arrives or the listener connection is gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import time

import asyncpg

from papaia_flow_engine import pool
from papaia_flow_engine.interface import POLL_INTERVAL_MAX_S

CHANNEL = "flow_exec_ready"


class Waker:
    def __init__(self, dsn: str, poll_interval: float = POLL_INTERVAL_MAX_S) -> None:
        if not 0 < poll_interval <= POLL_INTERVAL_MAX_S:
            raise ValueError(f"poll_interval must be in (0, {POLL_INTERVAL_MAX_S}] (GW-44)")
        self._dsn = dsn
        self.poll_interval = poll_interval
        self._event = asyncio.Event()
        self._con: asyncpg.Connection | None = None
        self.notifications = 0

    def _on_notify(self, *_: object) -> None:
        self.notifications += 1
        self._event.set()

    async def start(self) -> None:
        await self._connect()

    async def _connect(self) -> None:
        try:
            con = await pool.connect(self._dsn, application_name="flow-control-listen")
            await con.add_listener(CHANNEL, self._on_notify)
        except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
            # Without a listener the loop still polls (OP-09).
            self._con = None
            return
        self._con = con

    @property
    def listening(self) -> bool:
        return self._con is not None and not self._con.is_closed()

    async def wait(self) -> bool:
        """Wait for a notification or the poll interval; True if notified."""
        started = time.monotonic()
        if not self.listening:
            await self._connect()
        remaining = max(0.0, self.poll_interval - (time.monotonic() - started))
        try:
            await asyncio.wait_for(self._event.wait(), timeout=remaining)
        except TimeoutError:
            return False
        finally:
            self._event.clear()
        return True

    async def close(self) -> None:
        con, self._con = self._con, None
        if con is not None and not con.is_closed():
            with contextlib.suppress(OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
                await con.remove_listener(CHANNEL, self._on_notify)
            await con.close()
