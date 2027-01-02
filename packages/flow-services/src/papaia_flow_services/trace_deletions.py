"""Deletes the traces of erased runs at the collector (ADR 0243; trace
contract, version 1).

**What is to be deleted** the database writes down itself, in the transaction
that erases a run or drops it: a request of a person, the retention period, a
restore that erases again, a command (migration ``0029`` of the engine). So an erasure
neither waits for the collector nor fails with it.

**Twice.** A deletion is sent until the answer is 200, and five minutes later once
more in the same way, for a collector that was killed while a batch of spans was
on its way. Only then it is forgotten, and the run forgets its trace ids. Each step
stands in the database and outlives a restart.

**One trace does not hold up the others.** What fails goes behind them, and after
each failure half as many go together, down to one. It is tried on for as long
as it takes, at most every five minutes. An answer about Flow itself (sign-in
refused, no such service) and a collector that cannot be reached count for
nobody: Flow pauses.

The mode of the traces does not matter: what was sent before ``off`` is deleted all
the same. Without a collector or without the secret for deletions they wait.
Their number stands in the metrics and, for administrators, in the console. No
trace id is logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass, field

import asyncpg
import httpx

from papaia_flow_engine import trace_deletions as stored

log = logging.getLogger("papaia.flow.traces")

# Trace ids in one message, by the contract.
MAX_IDS = 1000
SECOND_AFTER = dt.timedelta(minutes=5)
# The collector waits for spans on their way before it answers.
REQUEST_S = 90.0
# Seconds between two looks for what other processes erased.
LOOK_S = 10.0
# How long the stop waits for the database, and then for the connection.
CLOSE_S = 0.3
FIRST_PAUSE_S, LONGEST_PAUSE_S = 1.0, 300.0
# From so many failures on a trace counts as one that cannot be deleted.
STUCK_TRIES = 12
# Answers that concern Flow and not these traces.
_ABOUT_FLOW = frozenset({401, 403, 404, 405})


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def together(tries: int) -> int:
    """How many go in one message after ``tries`` failures."""
    return max(1, MAX_IDS >> min(tries, 10))


def _pause(tries: int) -> float:
    return min(FIRST_PAUSE_S * 2 ** min(tries, 10), LONGEST_PAUSE_S)


@dataclass
class Deletions:
    """Sends them one message after the other."""

    pool: asyncpg.Pool
    http: httpx.AsyncClient
    url: str
    clock: Callable[[], dt.datetime] = _now
    _away: bool = False
    _stuck: int = field(default=0, init=False)

    async def flush(self) -> bool:
        """Send what is due; False when the collector needs a pause."""
        while (batch := await stored.due(self.pool, self.clock(), together)) is not None:
            problem, away = await self._send(batch)
            if problem and not self._away:
                # Once per outage, not once per message.
                log.warning("traces not deleted at the collector: %s", problem)
            self._away = bool(problem)
            if away:
                return False
            if problem:
                again = self.clock() + dt.timedelta(seconds=_pause(batch.tries))
                await stored.failed(self.pool, batch, again)
            else:
                await stored.taken(self.pool, batch, self.clock() + SECOND_AFTER)
        await self._count_stuck()
        return True

    async def _send(self, batch: stored.Batch) -> tuple[str, bool]:
        """What kept the batch from being deleted, and whether that holds for
        every other one too."""
        try:
            answer = await self.http.post(
                self.url, json={"trace_ids": list(batch.trace_ids)}, timeout=REQUEST_S
            )
        except httpx.ConnectError as exc:
            return type(exc).__name__, True
        except Exception as exc:  # noqa: BLE001 - whatever it is: not deleted
            return type(exc).__name__, False
        if answer.status_code == 200:  # noqa: PLR2004 - no other answer says it is done
            return "", False
        return f"status {answer.status_code}", answer.status_code in _ABOUT_FLOW

    async def _count_stuck(self) -> None:
        stuck = (await stored.still_open(self.pool, STUCK_TRIES)).stuck
        if stuck and stuck != self._stuck:
            log.error("%d traces cannot be deleted at the collector; Flow goes on trying", stuck)
        self._stuck = stuck

    async def run(self, stop: asyncio.Event) -> None:
        """In the background until ``stop``, which cuts off a request under way:
        its traces stay and go after the next start. Nothing waits longer than
        :data:`CLOSE_S` each for the database and the connection."""
        sending = asyncio.create_task(self._loop())
        try:
            await stop.wait()
        finally:
            sending.cancel()
            await asyncio.wait({sending}, timeout=CLOSE_S)
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(CLOSE_S):
                    await self.http.aclose()

    async def _loop(self) -> None:
        pause = FIRST_PAUSE_S
        while True:
            try:
                done = await self.flush()
            except Exception as exc:  # noqa: BLE001 - the database is away for a moment
                log.warning("deletions of traces not read: %s", type(exc).__name__)
                done = False
            await asyncio.sleep(LOOK_S if done else pause)
            pause = FIRST_PAUSE_S if done else min(pause * 2, LONGEST_PAUSE_S)


async def waiting(pool: asyncpg.Pool) -> int:
    """How many traces are not deleted for good yet."""
    return await stored.count_open(pool)


async def tell_waiting(pool: asyncpg.Pool) -> None:
    """At the start without a receiver of deletions: what is left open."""
    with contextlib.suppress(asyncpg.PostgresError):
        if count := await waiting(pool):
            log.warning("%d traces wait to be deleted, but no receiver of deletions is set", count)
