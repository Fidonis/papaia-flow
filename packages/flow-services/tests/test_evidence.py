"""Pseudonymisation and retention of the approval evidence (SE-57, P-21,
GW-33, T-60; ADR 0067). The database tests need ``FLOW_TEST_DSN``."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import asyncpg
import pytest
from api_support import reset_governance
from engine_support import Env, dsn, engine, run  # noqa: F401 - fixture

from papaia_flow_services import evidence
from papaia_flow_services import governance as gov

PSEUDONYMS = gov.Pseudonyms(b"k" * 32)
DIGEST = "sha256:" + "a" * 64


def test_retention_defaults_and_bounds() -> None:
    assert evidence.retention_from({}) == evidence.Retention(10, 0)
    assert evidence.retention_from(
        {"FLOW_EVIDENCE_YEARS": "6", "FLOW_EVIDENCE_PLAIN_YEARS": " 6 "}
    ) == evidence.Retention(6, 6)
    for env in (
        {"FLOW_EVIDENCE_YEARS": "0"},
        {"FLOW_EVIDENCE_YEARS": "11"},
        {"FLOW_EVIDENCE_PLAIN_YEARS": "-1"},
        {"FLOW_EVIDENCE_YEARS": "5", "FLOW_EVIDENCE_PLAIN_YEARS": "6"},
    ):
        with pytest.raises(ValueError, match="FLOW_EVIDENCE"):
            evidence.retention_from(env)


@asynccontextmanager
async def store(dsn: str) -> AsyncIterator[Env]:  # noqa: F811
    async with engine(dsn) as env:
        await reset_governance(dsn)
        yield env


async def _row(env: Env, person: str, age: str, deputy: str | None = None) -> int:
    seq: int = await env.pool.fetchval(
        "INSERT INTO flow_gov.approval_evidence (business_key, release_id, workflow, folder,"
        " environment, slot, decision, person, deputy, deployment_digest, parameter_hash,"
        " risk_level, decided_at) VALUES ('rel-1', 1, 'w', '/f', 'dev', 'reviewer', 'approve',"
        " $1, $2, $3, $3, 'H', clock_timestamp() - $4::text::interval) RETURNING seq",
        person,
        deputy,
        DIGEST,
        age,
    )
    return seq


async def _person(env: Env, seq: int) -> tuple[str, str | None, bool]:
    row = await env.pool.fetchrow(
        "SELECT person, deputy, pseudonymised_at IS NOT NULL AS done"
        " FROM flow_gov.approval_evidence WHERE seq = $1",
        seq,
    )
    assert row is not None
    return row["person"], row["deputy"], row["done"]


def test_person_pseudonymised_after_the_duty_and_row_deleted_after_retention(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with store(dsn) as env:
            fresh = await _row(env, "P-1", "1 day")
            due = await _row(env, "P-2", "2 years 1 day", deputy="P-3")
            old = await _row(env, "P-4", "11 years")
            done, gone = await evidence.sweep(env.pool, PSEUDONYMS, evidence.Retention(10, 2))
            assert (done, gone) == (2, 1)  # the old row is pseudonymised, then deleted
            assert await _person(env, fresh) == ("P-1", None, False)
            assert await _person(env, due) == (PSEUDONYMS.of("P-2"), PSEUDONYMS.of("P-3"), True)
            assert (
                await env.pool.fetchval(
                    "SELECT count(*) FROM flow_gov.approval_evidence WHERE seq = $1", old
                )
                == 0
            )
            # Nothing due: no second change, no chain entry.
            assert await evidence.sweep(env.pool, PSEUDONYMS, evidence.Retention(10, 2)) == (0, 0)
            entries, _ = await gov.load(env.pool)
            bodies = [json.loads(e.body) for e in entries]
            assert [b["action"] for b in bodies] == ["evidence.retention"]
            assert bodies[0]["detail"] == {
                "pseudonymised": 2,
                "deleted": 1,
                "plain_years": 2,
                "years": 10,
            }
            # Without a registered duty every decision is pseudonymised.
            assert await evidence.sweep(env.pool, PSEUDONYMS, evidence.Retention(10, 0)) == (1, 0)
            assert (await _person(env, fresh))[0] == PSEUDONYMS.of("P-1")

    run(body())


def test_evidence_allows_no_other_change(dsn: str) -> None:  # noqa: F811
    async def body() -> None:  # T-60
        async with store(dsn) as env:
            seq = await _row(env, "P-1", "1 day")
            pseudonym = PSEUDONYMS.of("P-1")
            refused = (
                # Pseudonymised without the mark, or into a name of choice.
                ("UPDATE flow_gov.approval_evidence SET person = $1 WHERE seq = $2", pseudonym),
                (
                    "UPDATE flow_gov.approval_evidence SET person = 'P-9',"
                    " pseudonymised_at = clock_timestamp() WHERE seq = $2 AND $1 <> ''",
                    pseudonym,
                ),
                # Another column changed together with the pseudonym.
                (
                    "UPDATE flow_gov.approval_evidence SET person = $1, decision = 'reject',"
                    " pseudonymised_at = clock_timestamp() WHERE seq = $2",
                    pseudonym,
                ),
                # A young row deleted, with or without a retention named.
                ("DELETE FROM flow_gov.approval_evidence WHERE seq = $2 AND $1 <> ''", pseudonym),
            )
            for sql, arg in refused:
                with pytest.raises(asyncpg.PostgresError, match="immutable"):
                    await env.pool.execute(sql, arg, seq)
            async with env.pool.acquire() as con, con.transaction():
                await con.execute("SELECT set_config('flow_gov.evidence_years', '1', true)")
                with pytest.raises(asyncpg.PostgresError, match="immutable"):
                    await con.execute("DELETE FROM flow_gov.approval_evidence")
            with pytest.raises(asyncpg.PostgresError, match="immutable"):
                await env.pool.execute("TRUNCATE flow_gov.approval_evidence")
            await env.pool.execute(
                "UPDATE flow_gov.approval_evidence SET person = $1,"
                " pseudonymised_at = clock_timestamp() WHERE seq = $2",
                pseudonym,
                seq,
            )
            # Once pseudonymised, the row is final.
            with pytest.raises(asyncpg.PostgresError, match="immutable"):
                await env.pool.execute(
                    "UPDATE flow_gov.approval_evidence SET person = $1,"
                    " pseudonymised_at = clock_timestamp() WHERE seq = $2",
                    PSEUDONYMS.of("P-2"),
                    seq,
                )

    run(body())
