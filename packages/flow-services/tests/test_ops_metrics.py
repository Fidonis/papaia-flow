"""Installation metrics of flow-control from PostgreSQL (OP-27, B-20; ADR 0081).

The minimum list of OP-27 appears after one scrape; trigger delay and run
duration are observed once per run; no series names a person and review rates
per workflow appear only from P-34 runs on.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from api_support import reset_governance
from contract_support import contract, event
from engine_support import dsn, event_identity, run  # noqa: F401 - fixture
from test_metrics import parse

from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.metrics import Registry
from papaia_flow_engine.interface import Metrics, ProviderReviewRate, ReviewRate
from papaia_flow_engine.retry import Outcome
from papaia_flow_services import governance as gov
from papaia_flow_services.blocklog import BlockLog
from papaia_flow_services.ops_metrics import ControlMetrics

OP27 = (
    "flow_runs",
    "flow_runs_created_total",
    "flow_run_duration_seconds",
    "flow_queue_depth",
    "flow_queue_oldest_ready_seconds",
    "flow_trigger_start_delay_seconds",
    "flow_trigger_backlog_oldest_seconds",
    "flow_step_retries",
    "flow_subscription_dead_letter_events",
    "flow_needs_review_runs",
    "flow_needs_review_oldest_seconds",
    "flow_subscription_leased",
    "flow_subscription_lag_seconds",
    "flow_subscription_dropped_total",
    "flow_db_size_bytes",
    "flow_db_replication_lag_seconds",
    "flow_recovery_hold",
    "flow_audit_export_backlog_entries",
    "flow_audit_export_lag_seconds",
    "flow_block_log_backlog_entries",
)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PERSON = "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9"


def test_control_metrics_cover_op27_without_persons(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    registry = Registry()

    async def body() -> str:
        async with contract(dsn) as c:
            await reset_governance(dsn)
            metrics = ControlMetrics(
                c.env.pool, registry, c.env.layer, BlockLog(tmp_path / "block.jsonl")
            )
            await registry.render()  # first scrape: the watermarks start at the newest run
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2)], None)
            assert await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once() == 2  # noqa: PLR2004
            for n in range(3):
                await gov.append(
                    c.env.pool,
                    "binding.created",
                    object_kind="binding",
                    object_id=f"b{n}",
                    actor=PERSON,
                )
            await gov.append(
                c.env.pool,
                "binding.revoked",
                object_kind="binding",
                object_id="b0",
                actor=PERSON,
            )
            # Both runs end through the worker protocol of the layer.
            for claim in await c.env.layer.claim("w1", 5):
                await c.env.layer.mark(claim)
                await c.env.layer.report(claim, Outcome.OK, {})
            text = await registry.render()
            assert metrics.queue is not None
            return text

    text = run(body())
    samples = parse(text)
    names = {key.split("{")[0].removesuffix("_bucket").removesuffix("_count") for key in samples}
    names |= {key.split("{")[0].removesuffix("_sum") for key in samples}
    assert set(OP27) <= names, set(OP27) - names
    assert samples["flow_runs_created_total"] == 2  # noqa: PLR2004
    assert samples["flow_trigger_start_delay_seconds_count"] == 2  # noqa: PLR2004
    assert samples['flow_run_duration_seconds_count{state="succeeded"}'] == 2  # noqa: PLR2004
    assert samples['flow_runs{state="succeeded"}'] == 2  # noqa: PLR2004
    assert samples['flow_subscription_leased{subscription="s1"}'] == 1
    assert samples['flow_audit_export_backlog_entries{sink="file"}'] == 4  # noqa: PLR2004
    assert samples['flow_audit_export_lag_seconds{sink="file"}'] >= 0
    assert samples["flow_block_log_backlog_entries"] == 1
    assert samples["flow_db_size_bytes"] > 0
    assert samples["flow_recovery_hold"] == 0
    assert samples["flow_events_lost"] == 0
    # No person id and no pseudonym in any series (SE-61, DS-03).
    assert not UUID.search(text)
    assert PERSON not in text
    assert "p-" not in "".join(k for k in samples if "{" in k)


def test_review_rates_per_workflow_only_from_five_runs() -> None:
    class Layer:
        async def metrics(self) -> Metrics:
            return Metrics(
                review_rates=(ReviewRate("small", 4, 4), ReviewRate("large", 10, 1)),
                provider_review_rates=(ProviderReviewRate("files", 3, 1),),
            )

    registry = Registry()
    metrics = ControlMetrics(None, registry, Layer())  # type: ignore[arg-type]
    asyncio.run(metrics._review_rates())
    lines = registry.metrics["flow_review_rate"].lines()
    assert lines == ['flow_review_rate{workflow="large"} 0.1']  # "small" is under P-34
    providers = registry.metrics["flow_review_rate_provider"].lines()
    assert providers == ['flow_review_rate_provider{provider="files"} 0.3333333333333333']


def test_a_scrape_survives_a_database_error() -> None:
    class Broken:
        def acquire(self) -> object:
            raise OSError("database gone")

    registry = Registry()
    ControlMetrics(Broken(), registry)
    samples = parse(asyncio.run(registry.render()))
    assert samples['flow_metrics_collector_errors_total{kind="control"}'] == 1
