"""Lifecycle of the approval evidence (SE-57, P-21, GW-33; ADR 0067).

flow-control runs :func:`sweep` with the hourly purge:

* the person (and a deputy) of a decision stays in plain text while the
  installation keeps a duty to retain it (``FLOW_EVIDENCE_PLAIN_YEARS``,
  default 0: no duty registered); after that the row carries the keyed
  pseudonyms of SE-61 instead. The pseudonyms are stable per key, so an
  auditor still sees that two decisions came from different persons;
* a row older than the retention of GW-33 (``FLOW_EVIDENCE_YEARS``, 1 to 10
  years, default 10) is deleted.

The table refuses every other change (migration 0006). Each sweep that
changes a row writes one entry with the counts to the governance chain.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import asyncpg

from papaia_flow_services import governance

EVIDENCE_YEARS = 10  # GW-33
EVIDENCE_YEARS_MAX = 10  # GW-33 range; P-21 allows up to 30
SWEEP_BATCH = 1000


@dataclass(frozen=True)
class Retention:
    years: int = EVIDENCE_YEARS
    plain_years: int = 0

    def __post_init__(self) -> None:
        if not 1 <= self.years <= EVIDENCE_YEARS_MAX:
            raise ValueError("FLOW_EVIDENCE_YEARS must be between 1 and 10 (GW-33)")
        if not 0 <= self.plain_years <= self.years:
            raise ValueError("FLOW_EVIDENCE_PLAIN_YEARS must be between 0 and FLOW_EVIDENCE_YEARS")


def retention_from(env: Mapping[str, str]) -> Retention:
    """The retention of an installation; a value out of range is refused."""

    def number(name: str, default: int) -> int:
        text = env.get(name, "").strip()
        return int(text) if text else default

    return Retention(
        number("FLOW_EVIDENCE_YEARS", EVIDENCE_YEARS), number("FLOW_EVIDENCE_PLAIN_YEARS", 0)
    )


async def sweep(
    pool: asyncpg.Pool, pseudonyms: governance.Pseudonyms, retention: Retention
) -> tuple[int, int]:
    """Pseudonymise and delete due rows; returns (pseudonymised, deleted)."""
    async with pool.acquire() as con, con.transaction():
        rows = await con.fetch(
            "SELECT seq, person, deputy FROM flow_gov.approval_evidence"
            " WHERE pseudonymised_at IS NULL"
            " AND decided_at < clock_timestamp() - make_interval(years => $1)"
            " ORDER BY seq LIMIT $2 FOR UPDATE",
            retention.plain_years,
            SWEEP_BATCH,
        )
        for row in rows:
            await con.execute(
                "UPDATE flow_gov.approval_evidence SET person = $2, deputy = $3,"
                " pseudonymised_at = clock_timestamp() WHERE seq = $1",
                row["seq"],
                pseudonyms.of(row["person"]),
                pseudonyms.of(row["deputy"]) if row["deputy"] else None,
            )
        await con.execute(
            "SELECT set_config('flow_gov.evidence_years', $1, true)", str(retention.years)
        )
        deleted = await con.fetchval(
            "WITH gone AS (DELETE FROM flow_gov.approval_evidence"
            " WHERE decided_at < clock_timestamp() - make_interval(years => $1) RETURNING 1)"
            " SELECT count(*) FROM gone",
            retention.years,
        )
        if rows or deleted:
            await governance.append(
                con,
                "evidence.retention",
                object_kind="evidence",
                object_id="approval_evidence",
                actor="flow-control",
                detail={
                    "pseudonymised": len(rows),
                    "deleted": int(deleted),
                    "plain_years": retention.plain_years,
                    "years": retention.years,
                },
            )
        return len(rows), int(deleted)


async def pseudonymise_person(
    pool: asyncpg.Pool, pseudonyms: governance.Pseudonyms, retention: Retention, person: str
) -> tuple[int, int]:
    """An erasure request of ``person`` (Art. 17, ADR 0087): their evidence
    rows past the registered duty are pseudonymised now instead of at the next
    sweep; rows within the duty stay (Art. 17 (3) (b)). Returns
    (pseudonymised, kept). The other person of a row (decider or deputy) is
    pseudonymised with it."""
    async with pool.acquire() as con, con.transaction():
        rows = await con.fetch(
            "SELECT seq, person, deputy,"
            " decided_at < clock_timestamp() - make_interval(years => $2) AS due"
            " FROM flow_gov.approval_evidence WHERE pseudonymised_at IS NULL"
            " AND (person = $1 OR deputy = $1) ORDER BY seq FOR UPDATE",
            person,
            retention.plain_years,
        )
        due = [r for r in rows if r["due"]]
        for row in due:
            await con.execute(
                "UPDATE flow_gov.approval_evidence SET person = $2, deputy = $3,"
                " pseudonymised_at = clock_timestamp() WHERE seq = $1",
                row["seq"],
                pseudonyms.of(row["person"]),
                pseudonyms.of(row["deputy"]) if row["deputy"] else None,
            )
        if due:
            await governance.append(
                con,
                "evidence.retention",
                object_kind="evidence",
                object_id="approval_evidence",
                actor="flow-control",
                detail={"pseudonymised": len(due), "deleted": 0, "reason": "subject_request"},
            )
        return len(due), len(rows) - len(due)
