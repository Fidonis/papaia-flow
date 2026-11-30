"""Leadership of ``flow-control`` (OP-116).

Two instances compete for an advisory lock on a dedicated connection. The
winner raises the epoch in ``flow_exec.leadership``; every write of the
execution layer checks that epoch in its transaction, so an instance that lost
the lock (network cut, freeze) can no longer change anything.
"""

from __future__ import annotations

import asyncpg

from papaia_flow_engine import pool

LEADER_KEY = 0x666C6F77_6C656164  # "flowlead"


class Leadership:
    def __init__(self, dsn: str, holder: str, key: int = LEADER_KEY) -> None:
        self._dsn = dsn
        self._holder = holder
        self._key = key
        self._con: asyncpg.Connection | None = None
        self.epoch: int | None = None

    async def try_acquire(self) -> int | None:
        """Take the lock if it is free; return the new epoch or None."""
        if self.epoch is not None and await self.holds():
            return self.epoch
        await self.release()
        con = await pool.connect(self._dsn, application_name=f"flow-control-lead:{self._holder}")
        try:
            if not await con.fetchval("SELECT pg_try_advisory_lock($1)", self._key):
                await con.close()
                return None
            epoch: int = await con.fetchval(
                "UPDATE flow_exec.leadership SET epoch = epoch + 1, holder = $1,"
                " since = clock_timestamp() WHERE id = 1 RETURNING epoch",
                self._holder,
            )
        except BaseException:
            await con.close()
            raise
        self._con = con
        self.epoch = epoch
        return epoch

    async def holds(self) -> bool:
        """True while the lock connection is alive (the lock lives with it)."""
        con = self._con
        if con is None or con.is_closed():
            return False
        try:
            await con.fetchval("SELECT 1")
        except (asyncpg.PostgresError, OSError, asyncpg.InterfaceError):
            return False
        return True

    async def release(self) -> None:
        con, self._con, self.epoch = self._con, None, None
        if con is not None and not con.is_closed():
            try:
                await con.execute("SELECT pg_advisory_unlock_all()")
            finally:
                await con.close()
