"""Watchdog round of flow-control (ADR 0116).

Flags what stands still, from data that exists already, and starts nothing:

* runs: a wait whose due time passed and that was not woken
  (``wait_overdue``), a wait without a due time that is older than the limit
  of its reason (``wait_long``: approval, signal), a step that has been ready
  for longer than the limit and that no worker took (``queue_age``). The
  flag is a column of the run (``GET /runs?stuck=true``) and goes away when
  the reason no longer holds;
* schedules: an active ``schedule`` subscription whose next planned time
  after its position passed more than the limit ago.

Each new flag is one entry of the governance chain; the counts are metrics.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

import asyncpg

from papaia_flow_contract.metrics import Registry
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_providers.schedule import CronError, Schedule, parse_position
from papaia_flow_services import governance

log = logging.getLogger(__name__)

DAY_S = 86400.0
OVERDUE_S = 300.0
QUEUE_AGE_S = 300.0
SCHEDULE_LATE_S = 300.0
LONG_WAIT_S: Mapping[str, float] = {"approval": 7 * DAY_S, "signal": 7 * DAY_S}
EVERY_S = 60.0


def _seconds(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name, "").strip()
    if not raw:
        return default
    value = float(raw)
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


@dataclass
class Watchdog:
    pool: asyncpg.Pool
    layer: PgExecutionLayer
    overdue_s: float = OVERDUE_S
    queue_age_s: float = QUEUE_AGE_S
    schedule_late_s: float = SCHEDULE_LATE_S
    long_wait_s: Mapping[str, float] = field(default_factory=lambda: dict(LONG_WAIT_S))
    every_s: float = EVERY_S
    _last: float = field(default=-1e18, init=False)
    # Schedules flagged now; kept in memory, so a restart reports them once more.
    late: dict[str, dt.datetime] = field(default_factory=dict, init=False)

    @classmethod
    def from_env(
        cls, env: Mapping[str, str], pool: asyncpg.Pool, layer: PgExecutionLayer
    ) -> Watchdog:
        long_wait = _seconds(env, "FLOW_WATCHDOG_LONG_WAIT_S", 7 * DAY_S)
        return cls(
            pool,
            layer,
            overdue_s=_seconds(env, "FLOW_WATCHDOG_OVERDUE_S", OVERDUE_S),
            queue_age_s=_seconds(env, "FLOW_WATCHDOG_QUEUE_AGE_S", QUEUE_AGE_S),
            schedule_late_s=_seconds(env, "FLOW_WATCHDOG_SCHEDULE_LATE_S", SCHEDULE_LATE_S),
            long_wait_s={"approval": long_wait, "signal": long_wait},
        )

    async def due(self) -> dict[str, int]:
        """One round when the interval has passed, else nothing."""
        now = time.monotonic()
        if now - self._last < self.every_s:
            return {}
        self._last = now
        return await self.round()

    async def round(self, now: dt.datetime | None = None) -> dict[str, int]:
        flags = await self.layer.flag_stuck(
            overdue_s=self.overdue_s, long_wait_s=self.long_wait_s, queue_age_s=self.queue_age_s
        )
        for flag in flags:
            await governance.append(
                self.pool,
                "run.stuck",
                object_kind="run",
                object_id=str(flag.run_id),
                actor="flow-control",
                detail={"reason": flag.reason, "workflow": flag.workflow},
            )
        late = await self.late_schedules(now or dt.datetime.now(dt.UTC))
        new = sorted(set(late) - set(self.late))
        for subscription in new:
            await governance.append(
                self.pool,
                "schedule.late",
                object_kind="subscription",
                object_id=subscription,
                actor="flow-control",
                detail={"planned": late[subscription].isoformat()},
            )
        self.late = late
        return {"stuck": len(flags), "schedules_late": len(new)}

    async def late_schedules(self, now: dt.datetime) -> dict[str, dt.datetime]:
        """Active schedule subscriptions that did not fire within their
        window, with the planned time they missed. A subscription without a
        position has not been served yet and is not judged."""
        rows = await self.pool.fetch(
            "SELECT id, config, position FROM flow_providers.subscriptions"
            " WHERE provider = 'schedule' AND active AND position IS NOT NULL ORDER BY id"
        )
        late: dict[str, dt.datetime] = {}
        for row in rows:
            try:
                schedule = Schedule.from_config(dict(row["config"]))
                planned = schedule.next_due(parse_position(row["position"]))
            except (CronError, ValueError, KeyError, TypeError):
                continue  # not a position or a configuration this check reads
            if planned is not None and (now - planned).total_seconds() > self.schedule_late_s:
                late[str(row["id"])] = planned
        return late


@dataclass
class WatchdogMetrics:
    """Gauges of the watchdog, read at each scrape."""

    registry: Registry
    watchdog: Watchdog

    def __post_init__(self) -> None:
        self.stuck = self.registry.gauge(
            "flow_runs_stuck", "Runs the watchdog flags, by reason.", ["reason"]
        )
        self.schedules = self.registry.gauge(
            "flow_schedules_late", "Schedules that did not fire within their window."
        )
        self.registry.collector("watchdog", self.collect)

    async def collect(self) -> None:
        counts = await self.watchdog.layer.stuck_counts()
        self.stuck.replace({(reason,): n for reason, n in counts.items()})
        self.schedules.set(len(self.watchdog.late))
