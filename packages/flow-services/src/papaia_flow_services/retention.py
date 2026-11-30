"""Regular retention purge of run data (OP-16, DS-02, GW-30 to GW-32, P-19;
ADR 0088).

flow-control runs :meth:`RunPurge.sweep` with the hourly purge:

* the payload of a finished run is erased after GW-30 (succeeded runs,
  ``FLOW_RUN_PAYLOAD_DAYS``, 0 to 30, default 7) or GW-31 (every other end,
  ``FLOW_RUN_FAILED_PAYLOAD_DAYS``, 0 to 90, default 30), each capped by the
  maximum of P-19 for the data class of the run's deployment. A run whose
  deployment is unknown gets the strictest cap;
* the artifacts of an erased run go with its payload, and so do the
  envelopes of the events that started or woke it (ADR 0097, ADR 0106);
* once per installation, the events and artifacts left by runs erased
  before they went with the run are purged (``flow_api.erasure_tasks``,
  task ``leftovers``; PLT-66);
* the metadata of an erased run is dropped after GW-32
  (``FLOW_RUN_METADATA_DAYS``, default and maximum 90) into daily counts.

A restriction (Art. 18) does not extend the retention: P-19 is a maximum
(ADR 0087). The retention classes of a release (C5) take effect only after
the legal review; until then they do not change these periods. Each sweep
that changes something writes one entry ``run.retention`` with the counts to
the governance chain (DS-02: "Löschläufe sind ... protokolliert").
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, field

import asyncpg

from papaia_flow_contract import artifact_holds
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_engine.interface import ExecutionLayer
from papaia_flow_services import erasure, governance
from papaia_flow_services.api_store import Deployments

PAYLOAD_DAYS = 7  # GW-30
PAYLOAD_DAYS_MAX = 30
FAILED_PAYLOAD_DAYS = 30  # GW-31
FAILED_PAYLOAD_DAYS_MAX = 90
METADATA_DAYS = 90  # GW-32
# P-19: maximum of the payload per data class.
P19_DAYS = {
    "public": 365,
    "internal": 365,
    "partner_contact": 90,
    "personal": 90,
    "employee": 60,
    "confidential": 60,
    "special": 30,
    "professional_secret": 30,
}
UNKNOWN_CLASS_DAYS = min(P19_DAYS.values())
SWEEP_MAX = 20_000  # runs looked at per sweep; the rest follows next hour
PAGE = 500
ACTOR = "flow-control"
LEFTOVERS = "leftovers"


@dataclass(frozen=True)
class RunRetention:
    succeeded_days: int = PAYLOAD_DAYS
    failed_days: int = FAILED_PAYLOAD_DAYS
    metadata_days: int = METADATA_DAYS

    def __post_init__(self) -> None:
        if not 0 <= self.succeeded_days <= PAYLOAD_DAYS_MAX:
            raise ValueError("FLOW_RUN_PAYLOAD_DAYS must be between 0 and 30 (GW-30)")
        if not 0 <= self.failed_days <= FAILED_PAYLOAD_DAYS_MAX:
            raise ValueError("FLOW_RUN_FAILED_PAYLOAD_DAYS must be between 0 and 90 (GW-31)")
        if not max(1, self.succeeded_days, self.failed_days) <= self.metadata_days <= METADATA_DAYS:
            raise ValueError(
                "FLOW_RUN_METADATA_DAYS must be between the payload days and 90 (GW-32)"
            )

    def days(self, state: str, data_class: str | None) -> int:
        """Days the payload of a run that ended in ``state`` is kept."""
        base = self.succeeded_days if state == "succeeded" else self.failed_days
        return min(base, P19_DAYS.get(data_class or "", UNKNOWN_CLASS_DAYS))


def retention_from(env: Mapping[str, str]) -> RunRetention:
    """The retention of an installation; a value out of range is refused."""

    def number(name: str, default: int) -> int:
        text = env.get(name, "").strip()
        return int(text) if text else default

    return RunRetention(
        number("FLOW_RUN_PAYLOAD_DAYS", PAYLOAD_DAYS),
        number("FLOW_RUN_FAILED_PAYLOAD_DAYS", FAILED_PAYLOAD_DAYS),
        number("FLOW_RUN_METADATA_DAYS", METADATA_DAYS),
    )


@dataclass
class RunPurge:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    retention: RunRetention = field(default_factory=RunRetention)
    _classes: dict[str, str | None] = field(default_factory=dict)

    async def data_class(self, digest: str) -> str | None:
        """Data class of the deployment a run names; None when unknown."""
        if digest not in self._classes:
            found = await Deployments(self.pool).by_digest(digest)
            data_class = None
            if found is not None:
                try:
                    spec = load(found["definition"]).data.get("spec") or {}
                    data_class = spec.get("data_class") if isinstance(spec, dict) else None
                except DefinitionError:
                    data_class = None
            self._classes[digest] = data_class if isinstance(data_class, str) else None
        return self._classes[digest]

    async def sweep(self) -> tuple[int, int]:
        """Erase due payloads and drop due metadata; returns (erased, dropped)."""
        now: dt.datetime = await self.pool.fetchval("SELECT clock_timestamp()")
        r = self.retention
        floor = min(r.succeeded_days, r.failed_days, UNKNOWN_CLASS_DAYS)
        erased, seen, after, artifacts = 0, 0, 0, 0
        while seen < SWEEP_MAX:
            page = await self.layer.expired_runs(
                now - dt.timedelta(days=floor), after=after, limit=PAGE
            )
            if not page:
                break
            for run in page:
                days = r.days(run.state, await self.data_class(run.deployment_digest))
                if run.finished_at < now - dt.timedelta(days=days):
                    done = await erasure.erase(
                        self.pool, self.layer, run.run_id, actor=ACTOR, reason="retention"
                    )
                    erased += int(done.payload)
                    artifacts += done.artifacts
            seen += len(page)
            after = page[-1].run_id
        dropped: list[int] = []
        while len(dropped) < SWEEP_MAX:
            ids = await self.layer.drop_runs(now - dt.timedelta(days=r.metadata_days))
            if not ids:
                break
            await erasure.drop_side_rows(self.pool, ids)
            dropped += ids
        leftover_events, leftover_artifacts = await self.leftovers()
        artifacts += leftover_artifacts
        if erased or dropped or leftover_events or leftover_artifacts:
            await governance.append(
                self.pool,
                "run.retention",
                object_kind="installation",
                object_id="runs",
                actor=ACTOR,
                detail={
                    "erased": erased,
                    "artifacts": artifacts,
                    "leftover_events": leftover_events,
                    "dropped": len(dropped),
                    "succeeded_days": r.succeeded_days,
                    "failed_days": r.failed_days,
                    "metadata_days": r.metadata_days,
                },
            )
        return erased, len(dropped)

    async def leftovers(self) -> tuple[int, int]:
        """Once per installation: release the events and delete the artifacts
        of runs whose payload was erased before they went with it. Returns
        (events, artifacts); (0, 0) once the task is done."""
        done = await self.pool.fetchval(
            "SELECT 1 FROM flow_api.erasure_tasks WHERE name = $1", LEFTOVERS
        )
        if done:
            return 0, 0
        found = await artifact_holds.release_leftovers(self.pool, erasure.kept_by(self.layer))
        await self.pool.execute(
            "INSERT INTO flow_api.erasure_tasks (name) VALUES ($1) ON CONFLICT DO NOTHING",
            LEFTOVERS,
        )
        return found
