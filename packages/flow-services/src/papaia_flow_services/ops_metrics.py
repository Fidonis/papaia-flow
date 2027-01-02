"""Installation metrics that ``flow-control`` reads from the database (OP-27; ADR 0081).

Collected at each scrape (:meth:`ControlMetrics.collect`), never stored.
Covered from the minimum list of OP-27: runs, run duration, queue depth and
age, trigger delay, retries, dead letter, ``needs_review``, state and delay
per subscription, dropped events per subscription, database size,
replication delay, recovery hold, the backlog of the audit export and the
block protocol, and the rows waiting in the outbox of the platform audit.
``flow_freeze_seconds`` comes from the process itself
(:class:`papaia_flow_services.observability.FreezeWatch`).

Two families are true histograms although the database is their source:
trigger delay (event accepted to run created; for ``schedule`` also the
planned time to run created) and run duration. A watermark remembers the last
run seen, so each run is observed once per process; after a restart the
watermark starts at the newest run.

No series names a person (DS-03): runs and durations carry the state only;
review rates per workflow (GW-68) appear only from P-34 = 5 runs on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_contract.metrics import LabelRefusedError, Registry, check_value
from papaia_flow_engine import ops, trace_deletions
from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_services import dead_letters, platform_audit
from papaia_flow_services.blocklog import BLOCK_ACTIONS, BlockLog

MIN_GROUP = 5  # P-34
WATERMARK_BATCH = 10_000
RUN_STATES = (
    "queued",
    "running",
    "waiting",
    "needs_reauth",
    "needs_review",
    "paused",
    "succeeded",
    "failed",
    "cancelled",
    "timed_out",
    "compensating",
    "compensated",
    "compensation_failed",
)
# OP-76: trigger to start <= 2 s, schedule punctuality <= 5 s.
DELAY_BUCKETS = (0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0, 300.0)
DURATION_BUCKETS = (1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 900.0, 3600.0, 14400.0, 86400.0)


def _safe(value: Any) -> str | None:
    try:
        return check_value(str(value))
    except LabelRefusedError:
        return None


@dataclass
class ControlMetrics:
    pool: asyncpg.Pool
    registry: Registry
    layer: ExecutionLayer | None = None
    block_log: BlockLog | None = None
    _last_trigger_run: int | None = field(default=None, init=False)
    _last_finished: Any = field(default=None, init=False)

    def __post_init__(self) -> None:  # noqa: PLR0915 - one registration per family
        r = self.registry
        self.deliveries = r.gauge(
            "flow_notification_deliveries",
            "Deliveries of notifications by channel (label kind) and state (ADR 0113).",
            ["kind", "state"],
        )
        self.signature_refused = r.gauge(
            "flow_notification_signature_refused",
            "Failed deliveries whose receiver refused the signature (ADR 0120).",
        )
        self.link_events = r.gauge(
            "flow_link_events",
            "Events of add-ons that were not handed over, by state (ADR 0115).",
            ["state"],
        )
        self.dead_letters = r.gauge(
            "flow_dead_letters",
            "What did not arrive and waits for an operator, by kind (ADR 0119).",
            ["kind"],
        )
        self.queue = r.gauge("flow_queue_depth", "Queue entries by state.", ["state"])
        self.queue_age = r.gauge(
            "flow_queue_oldest_ready_seconds", "Age of the oldest step that is due and not leased."
        )
        self.runs = r.gauge("flow_runs", "Runs in the store by state.", ["state"])
        self.created = r.counter("flow_runs_created_total", "Runs created since installation.")
        self.duration = r.histogram(
            "flow_run_duration_seconds",
            "Duration of ended runs, from creation to end, by final state.",
            DURATION_BUCKETS,
            ["state"],
        )
        self.trigger_delay = r.histogram(
            "flow_trigger_start_delay_seconds",
            "Time from an accepted event to the start of its run.",
            DELAY_BUCKETS,
        )
        self.schedule_delay = r.histogram(
            "flow_schedule_start_delay_seconds",
            "Time from the planned time of a schedule event to the start of its run.",
            DELAY_BUCKETS,
        )
        self.retries = r.gauge(
            "flow_step_retries", "Repeated step attempts of the runs in the store."
        )
        self.review = r.gauge("flow_needs_review_runs", "Runs in needs_review.")
        self.review_age = r.gauge(
            "flow_needs_review_oldest_seconds", "Age of the oldest run in needs_review (GW-27)."
        )
        self.review_rate = r.gauge(
            "flow_review_rate",
            "Share of runs of the last 24 h that went to needs_review, per workflow"
            " with at least 5 runs (GW-68, P-34).",
            ["workflow"],
        )
        self.review_rate_provider = r.gauge(
            "flow_review_rate_provider",
            "Share of runs of the last 24 h that went to needs_review, per provider (GW-68).",
            ["provider"],
        )
        self.backlog = r.gauge("flow_trigger_backlog_events", "Accepted events without a run.")
        self.backlog_age = r.gauge(
            "flow_trigger_backlog_oldest_seconds", "Age of the oldest accepted event without a run."
        )
        self.sub_up = r.gauge(
            "flow_subscription_leased",
            "1 when an active subscription is leased to a live provider instance.",
            ["subscription"],
        )
        self.sub_lag = r.gauge(
            "flow_subscription_lag_seconds",
            "Age of the oldest event of a subscription that has no run yet.",
            ["subscription"],
        )
        self.sub_dead = r.gauge(
            "flow_subscription_dead_letter_events",
            "Events of a subscription that were dropped or refused (OP-33).",
            ["subscription"],
        )
        self.dropped = r.counter(
            "flow_subscription_dropped_total",
            "Events dropped by the overflow rule of a subscription.",
            ["subscription"],
        )
        self.lost = r.gauge(
            "flow_events_lost",
            "Events dropped by a subscription whose overflow rule is block (must be 0).",
        )
        self.db_size = r.gauge("flow_db_size_bytes", "Size of the Flow database.")
        self.replicas = r.gauge("flow_db_replicas", "Standby servers streaming from this one.")
        self.replication = r.gauge(
            "flow_db_replication_lag_seconds", "Replay delay of the slowest standby (GW-46)."
        )
        self.hold = r.gauge("flow_recovery_hold", "1 while the installation is on restore hold.")
        self.hold_age = r.gauge("flow_recovery_hold_seconds", "Time on restore hold.")
        self.export_backlog = r.gauge(
            "flow_audit_export_backlog_entries",
            "Governance entries not yet exported, by sink.",
            ["sink"],
        )
        self.export_lag = r.gauge(
            "flow_audit_export_lag_seconds",
            "Age of the oldest governance entry not yet exported, by sink (OP-76: <= 60 s).",
            ["sink"],
        )
        self.block_backlog = r.gauge(
            "flow_block_log_backlog_entries",
            "Block entries of the chain not yet in the block protocol (OP-95).",
        )
        # Flow's series of papaia_audit_outbox_depth{source} (ADR 0132).
        self.outbox_depth = r.gauge(
            "flow_audit_outbox_depth",
            "Rows for the audit of the platform not yet acknowledged by papaia-audit.",
        )
        self.outbox_age = r.gauge(
            "flow_audit_outbox_oldest_seconds",
            "Age of the oldest row for the audit of the platform not yet acknowledged.",
        )
        self.trace_deletions = r.gauge(
            "flow_trace_deletions_open",
            "Traces of erased runs not yet deleted for good at the collector (ADR 0243).",
        )
        self.trace_deletions_age = r.gauge(
            "flow_trace_deletions_oldest_seconds", "Age of the oldest of them."
        )
        r.collector("control", self.collect)

    async def collect(self) -> None:
        async with self.pool.acquire() as con:
            await self._runs(con)
            await self._triggers(con)
            await self._subscriptions(con)
            await self._database(con)
            await self._governance(con)
            await self._audit_outbox(con)
            await self._notifications(con)
            await self._link_events(con)
        await self._trace_deletions()
        if self.layer is not None:
            await self._review_rates()

    async def _trace_deletions(self) -> None:
        found = await trace_deletions.still_open(self.pool)
        self.trace_deletions.set(found.count)
        self.trace_deletions_age.set(found.age_s)

    async def _audit_outbox(self, con: asyncpg.Connection) -> None:
        """Pending rows of the outbox and the age of the oldest (PLT-19); 0
        where there is no outbox. Counts only, no row is read."""
        found = await platform_audit.outbox_status(con)
        depth, age = found if found is not None else (0, 0.0)
        self.outbox_depth.set(depth)
        self.outbox_age.set(age)

    async def _notifications(self, con: asyncpg.Connection) -> None:
        """Counts only; no series names a person (DS-03)."""
        # The store of the API may not be migrated where only the engine runs.
        if await con.fetchval("SELECT to_regclass('flow_api.notification_deliveries')") is None:
            return
        rows = await con.fetch(
            "SELECT channel, state, count(*) AS n FROM flow_api.notification_deliveries"
            " GROUP BY channel, state"
        )
        counts: dict[tuple[str, ...], float] = {}
        for row in rows:
            channel = _safe(row["channel"])
            if channel is not None:
                counts[channel, row["state"]] = float(row["n"])
        self.deliveries.replace(counts)
        self.signature_refused.set(
            await con.fetchval(
                "SELECT count(*) FROM flow_api.notification_deliveries"
                " WHERE state = 'failed' AND error = 'signature_refused'"
            )
        )

    async def _link_events(self, con: asyncpg.Connection) -> None:
        """Counts only; neither the add-on nor the content of an event."""
        if await con.fetchval("SELECT to_regclass('flow_api.link_events')") is None:
            return
        rows = await con.fetch(
            "SELECT state, count(*) AS n FROM flow_api.link_events GROUP BY state"
        )
        self.link_events.replace({(row["state"],): float(row["n"]) for row in rows})

    async def _runs(self, con: asyncpg.Connection) -> None:
        facts = await ops.run_facts(con)
        self.queue.replace({(s,): n for s, n in facts.queue.items()})
        self.queue_age.set(facts.oldest_ready_s)
        self.runs.replace({(s,): facts.states.get(s, 0) for s in RUN_STATES})
        dead = await dead_letters.counts(con, facts.states)
        self.dead_letters.replace({(kind,): float(n) for kind, n in dead.items()})
        self.created.set_total({(): float(facts.created_total)})
        self.review.set(facts.needs_review)
        self.review_age.set(facts.needs_review_oldest_s)
        self.retries.set(facts.retries)
        if self._last_finished is None:
            self._last_finished = await ops.latest_finished(con)
            return
        ended = await ops.ended_since(con, self._last_finished, WATERMARK_BATCH)
        for run in ended:
            self.duration.observe(run.seconds, state=run.state)
        if ended:
            self._last_finished = ended[-1].finished_at

    async def _triggers(self, con: asyncpg.Connection) -> None:
        backlog = await con.fetchrow(
            "SELECT count(*) AS n, coalesce(extract(epoch FROM clock_timestamp()"
            " - min(received_at)), 0)::float8 AS age FROM flow_providers.events"
            " WHERE NOT consumed AND NOT dropped"
        )
        self.backlog.set(backlog["n"])
        self.backlog_age.set(backlog["age"])
        if self._last_trigger_run is None:
            self._last_trigger_run = await ops.latest_run(con)
            return
        starts = await ops.trigger_starts_since(con, self._last_trigger_run, WATERMARK_BATCH)
        if not starts:
            return
        events = {
            r["seq"]: r
            for r in await con.fetch(
                "SELECT e.seq, e.received_at,"
                " CASE WHEN s.provider = 'schedule'"
                "  AND e.envelope->'data'->>'scheduled' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T'"
                "  THEN (e.envelope->'data'->>'scheduled')::timestamptz END AS planned"
                " FROM flow_providers.events e"
                " JOIN flow_providers.subscriptions s ON s.id = e.subscription"
                " WHERE e.seq = ANY($1::bigint[])",
                [s.trigger_event for s in starts],
            )
        }
        for start in starts:
            found = events.get(start.trigger_event)
            if found is None:
                continue  # the event was purged already
            accepted = (start.created_at - found["received_at"]).total_seconds()
            self.trigger_delay.observe(max(0.0, accepted))
            if found["planned"] is not None:
                planned = (start.created_at - found["planned"]).total_seconds()
                self.schedule_delay.observe(max(0.0, planned))
        self._last_trigger_run = starts[-1].run_id

    async def _subscriptions(self, con: asyncpg.Connection) -> None:
        rows = await con.fetch(
            "SELECT s.id, s.overflow, s.dropped,"
            " (s.lease_until > clock_timestamp() AND i.id IS NOT NULL AND NOT i.disturbed"
            "  AND NOT i.closed) AS leased,"
            " coalesce((SELECT extract(epoch FROM clock_timestamp() - min(e.received_at))"
            "  FROM flow_providers.events e WHERE e.subscription = s.id"
            "  AND NOT e.consumed AND NOT e.dropped), 0)::float8 AS lag,"
            " (SELECT count(*) FROM flow_providers.events e WHERE e.subscription = s.id"
            "  AND e.dropped) AS dead"
            " FROM flow_providers.subscriptions s"
            " LEFT JOIN flow_providers.instances i ON i.id = s.lease_instance"
            " WHERE s.active"
        )
        up: dict[tuple[str, ...], float] = {}
        lag: dict[tuple[str, ...], float] = {}
        dead: dict[tuple[str, ...], float] = {}
        dropped: dict[tuple[str, ...], float] = {}
        lost = 0
        for row in rows:
            name = _safe(row["id"])
            if row["overflow"] == "block":
                lost += row["dropped"]
            if name is None:
                continue
            up[(name,)] = 1.0 if row["leased"] else 0.0
            lag[(name,)] = row["lag"]
            dead[(name,)] = row["dead"]
            dropped[(name,)] = row["dropped"]
        self.sub_up.replace(up)
        self.sub_lag.replace(lag)
        self.sub_dead.replace(dead)
        self.dropped.set_total(dropped)
        self.lost.set(lost)

    async def _database(self, con: asyncpg.Connection) -> None:
        self.db_size.set(await con.fetchval("SELECT pg_database_size(current_database())"))
        repl = await con.fetchrow(
            "SELECT count(*) AS n,"
            " coalesce(max(extract(epoch FROM replay_lag)), 0)::float8 AS lag"
            " FROM pg_stat_replication"
        )
        self.replicas.set(repl["n"])
        self.replication.set(repl["lag"])

    async def _governance(self, con: asyncpg.Connection) -> None:
        if not await con.fetchval("SELECT to_regclass('flow_gov.chain') IS NOT NULL"):
            return
        hold = await con.fetchrow(
            "SELECT held, coalesce(extract(epoch FROM clock_timestamp() - since), 0)::float8"
            " AS age FROM flow_gov.hold"
        )
        self.hold.set(1 if hold and hold["held"] else 0)
        self.hold_age.set(hold["age"] if hold and hold["held"] else 0)
        positions = {"file": await con.fetchval("SELECT seq FROM flow_gov.export_position")}
        if await con.fetchval("SELECT to_regclass('flow_gov.siem_position') IS NOT NULL"):
            for row in await con.fetch("SELECT sink, seq FROM flow_gov.siem_position"):
                positions[row["sink"]] = row["seq"]
        backlog: dict[tuple[str, ...], float] = {}
        ages: dict[tuple[str, ...], float] = {}
        for sink, seq in positions.items():
            row = await con.fetchrow(
                "SELECT count(*) AS n, coalesce(extract(epoch FROM clock_timestamp()"
                " - min(at)), 0)::float8 AS age FROM flow_gov.chain WHERE seq > $1",
                seq,
            )
            backlog[(sink,)] = row["n"]
            ages[(sink,)] = row["age"]
        self.export_backlog.replace(backlog)
        self.export_lag.replace(ages)
        if self.block_log is not None:
            position = self.block_log.position()
            self.block_backlog.set(
                await con.fetchval(
                    "SELECT count(*) FROM flow_gov.chain WHERE seq > $1"
                    " AND body::jsonb->>'action' = ANY($2::text[])",
                    position[0] if position else 0,
                    list(BLOCK_ACTIONS),
                )
            )

    async def _review_rates(self) -> None:
        assert self.layer is not None  # noqa: S101 - checked by the caller
        found = await self.layer.metrics()
        rates: dict[tuple[str, ...], float] = {}
        for rate in found.review_rates:
            name = _safe(rate.workflow)
            if name is not None and rate.runs >= MIN_GROUP:
                rates[(name,)] = rate.rate
        self.review_rate.replace(rates)
        providers: dict[tuple[str, ...], float] = {}
        for prate in found.provider_review_rates:
            name = _safe(prate.provider)
            if name is not None:
                providers[(name,)] = prate.rate
        self.review_rate_provider.replace(providers)
