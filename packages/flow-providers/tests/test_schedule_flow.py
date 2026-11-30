"""Schedule provider against the Flow side on PostgreSQL (AR-19, OP-06).

Two instances run the stream bridge with a controlled clock. Exactly one run
per due time, also across a takeover; an outage over several due times is
caught up per rule from the marker.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from contract_support import KEY, OneStep, reset_contract
from engine_support import DIGEST, dsn, engine, event_identity, run  # noqa: F401 - fixture

from papaia_flow_contract import limits
from papaia_flow_contract.app import create_app
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding, Registry
from papaia_flow_providers.schedule import MANIFEST, ScheduleRunner
from papaia_flow_sdk import FlowClient

UTC = dt.UTC


@dataclass
class Clock:
    now: dt.datetime

    def __call__(self) -> dt.datetime:
        return self.now


@dataclass
class World:
    registry: Registry
    consumer: Consumer
    http: httpx.AsyncClient
    digest: str
    pool: Any

    async def runner(self, name: str, clock: Clock) -> ScheduleRunner:
        client = FlowClient(self.http, "schedule", name, self.digest)
        await client.open()
        return ScheduleRunner(client, clock)

    async def ids(self) -> list[str]:
        rows = await self.pool.fetch(
            "SELECT event_id FROM flow_providers.events WHERE NOT dropped ORDER BY seq"
        )
        return [r["event_id"] for r in rows]


@asynccontextmanager
async def world(dsn: str, **config: Any) -> AsyncIterator[World]:  # noqa: F811
    async with engine(dsn, planner=OneStep()) as env:
        await reset_contract(dsn)
        registry = Registry(env.pool)
        digest = await registry.register(MANIFEST)
        await registry.bind(
            Binding(
                id="daily",
                provider="schedule",
                trigger="cron",
                workflow="w",
                folder="f",
                deployment_digest=DIGEST,
                config={"timezone": "UTC", **config},
                source="urn:papaia:schedule:daily",
            )
        )
        app = create_app(PgIngress(env.pool, KEY))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://flow"
        ) as http:
            yield World(
                registry,
                Consumer(env.pool, env.layer, identify=event_identity),
                http,
                digest,
                env.pool,
            )


def test_exactly_one_run_per_due_time_across_takeover(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with world(dsn, cron="*/10 * * * *", catch_up="all") as w:
            clock = Clock(dt.datetime(2026, 6, 1, 8, 0, 5, tzinfo=UTC))
            a = await w.runner("a", clock)
            b = await w.runner("b", clock)
            await a.heartbeat()
            await b.heartbeat()
            await w.registry.assign_leases()
            await a.heartbeat()
            await b.heartbeat()
            holder, other = (a, b) if a.subscriptions else (b, a)
            assert other.subscriptions == []
            await holder.tick()  # first start: marker only
            for minute in (10, 20):
                clock.now = clock.now.replace(minute=minute)
                await holder.tick()
                await other.tick()
                await holder.tick()  # nothing new: no second event
            assert await w.ids() == ["daily/2026-06-01T08:10:00Z", "daily/2026-06-01T08:20:00Z"]
            # The holder stops (no heartbeat); its lease expires.
            await w.pool.execute(
                "UPDATE flow_providers.instances SET last_heartbeat = clock_timestamp()"
                " - make_interval(secs => $1) WHERE instance = $2",
                float(limits.HEARTBEAT_INTERVAL_S * limits.HEARTBEAT_MISSES + 1),
                "a" if holder is a else "b",
            )
            await w.pool.execute(
                "UPDATE flow_providers.subscriptions"
                " SET lease_until = clock_timestamp() - interval '1 second'"
            )
            await w.registry.assign_leases()
            await other.heartbeat()
            assert other.subscriptions[0]["position"] == "2026-06-01T08:20:00+00:00"
            clock.now = clock.now.replace(minute=40, second=30)
            # The old holder still runs and tries to deliver: fenced.
            await holder.tick()
            await other.tick()
            assert await w.ids() == [
                "daily/2026-06-01T08:10:00Z",
                "daily/2026-06-01T08:20:00Z",
                "daily/2026-06-01T08:30:00Z",
                "daily/2026-06-01T08:40:00Z",
            ]
            assert await w.consumer.run_once() == 4
            assert await w.consumer.run_once() == 0
            runs = await w.pool.fetchval("SELECT count(DISTINCT run_id) FROM flow_providers.events")
            assert runs == 4

    run(body())


@pytest.mark.parametrize(
    ("rule", "fired"),
    [
        ("skip", []),
        ("latest", ["daily/2026-06-01T10:00:00Z"]),
        (
            "all",
            [
                "daily/2026-06-01T07:00:00Z",
                "daily/2026-06-01T08:00:00Z",
                "daily/2026-06-01T09:00:00Z",
                "daily/2026-06-01T10:00:00Z",
            ],
        ),
    ],
)
def test_outage_over_several_due_times(dsn: str, rule: str, fired: list[str]) -> None:  # noqa: F811
    async def body() -> None:
        async with world(dsn, cron="0 * * * *", catch_up=rule) as w:
            clock = Clock(dt.datetime(2026, 6, 1, 6, 0, 10, tzinfo=UTC))
            first = await w.runner("a", clock)
            await first.heartbeat()
            await w.registry.assign_leases()
            await first.heartbeat()
            await first.tick()
            # The provider was down from 06:00 to 10:20 and restarts as a new
            # instance; it continues at the marker stored with Flow.
            await w.pool.execute("UPDATE flow_providers.instances SET closed = true")
            clock.now = dt.datetime(2026, 6, 1, 10, 20, tzinfo=UTC)
            again = await w.runner("a", clock)
            await again.heartbeat()
            await w.registry.assign_leases()
            await again.heartbeat()
            wait = await again.tick()
            assert await w.ids() == fired
            assert 0 < wait <= 12
            assert again.subscriptions[0]["position"] == "2026-06-01T10:00:00+00:00"

    run(body())


def test_holiday_from_the_operating_calendar(dsn: str) -> None:  # noqa: F811
    calendar = {"workdays": [1, 2, 3, 4, 5], "holidays": ["2026-06-04"]}

    async def body() -> None:
        async with world(
            dsn, cron="0 8 * * *", business_days_only=True, calendar=calendar, catch_up="all"
        ) as w:
            clock = Clock(dt.datetime(2026, 6, 1, 0, 0, tzinfo=UTC))
            r = await w.runner("a", clock)
            await r.heartbeat()
            await w.registry.assign_leases()
            await r.heartbeat()
            await r.tick()
            clock.now = dt.datetime(2026, 6, 8, 0, 0, tzinfo=UTC)
            await r.tick()
            days = [i.split("/")[1][:10] for i in await w.ids()]
            assert days == ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-05"]

    run(body())


def test_invalid_config_is_reported_not_delivered(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with world(dsn, cron="bad") as w:
            r = await w.runner("a", Clock(dt.datetime(2026, 6, 1, tzinfo=UTC)))
            await r.heartbeat()
            await w.registry.assign_leases()
            await r.heartbeat()
            await r.tick()
            assert "daily" in r.errors
            assert await w.ids() == []

    run(body())
