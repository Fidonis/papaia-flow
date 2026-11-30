"""Artifacts end with the run data of their events and runs (DS-02, DS-09,
AR-62; ADR 0097). The database tests need ``FLOW_TEST_DSN``."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from api_support import reset_api, reset_governance
from contract_support import ContractEnv, contract, event
from engine_support import dsn, event_identity, run  # noqa: F401 - fixture
from test_subject_rights import backdate_end, restore_payload

from papaia_flow_contract import artifact_holds
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.admin import Catalog, ErasedError
from papaia_flow_contract.consumer import Consumer
from papaia_flow_engine.interface import InvalidTransitionError
from papaia_flow_engine.retry import Outcome
from papaia_flow_services import erasure, subject_rights
from papaia_flow_services.retention import RunPurge


def _sum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@asynccontextmanager
async def rig(dsn: str) -> AsyncIterator[ContractEnv]:  # noqa: F811
    async with contract(dsn) as c:
        await reset_api(dsn)
        await reset_governance(dsn)
        await c.bind()
        yield c


async def _upload(
    c: ContractEnv, data: bytes, *, subscription: str | None = None, execution: str | None = None
) -> str:
    inst = await c.instance()
    if execution is not None:
        until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)
        await PgActions(c.env.pool).grant_execution(inst.provider, execution, until)
    art = await c.ingress.put_artifact(
        inst, data, _sum(data), "t/p", subscription=subscription, execution=execution
    )
    return art.ref


async def _deliver(c: ContractEnv, *events: dict[str, Any]) -> None:
    inst, epoch = await c.leased()
    result = await c.ingress.deliver(inst, "s1", epoch, list(events))
    assert {r.status for r in result.results} == {"accepted"}


async def _finish_all(c: ContractEnv) -> None:
    """Every queued run does its one step and succeeds."""
    while claims := await c.env.layer.claim("w1", 10):
        for claim in claims:
            await c.env.layer.mark(claim)
            await c.env.layer.report(claim, Outcome.OK, {})


async def _run_of(c: ContractEnv, event_id: str) -> int:
    return int(
        await c.val("SELECT run_id FROM flow_providers.events WHERE event_id = $1", event_id)
    )


async def _refs(c: ContractEnv) -> set[str]:
    return {r["ref"] for r in await c.env.pool.fetch("SELECT ref FROM flow_providers.artifacts")}


def test_erasing_a_run_erases_its_artifacts_unless_another_event_holds_them(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as c:
            own = await _upload(c, b"own", subscription="s1")
            shared = await _upload(c, b"shared", subscription="s1")
            await _deliver(
                c,
                event(1, flowartifacts=f"{own} {shared}"),
                event(2, flowartifacts=shared),
            )
            assert await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once() == 2  # noqa: PLR2004
            first, second = await _run_of(c, "1"), await _run_of(c, "2")
            page = await _upload(c, b"page", execution=f"{first}:a:1")
            other_page = await _upload(c, b"other", execution=f"{second}:a:1")
            await _finish_all(c)
            # The artifacts named by the event of the run and those uploaded
            # for its executions go with its payload; the other event still
            # holds the shared one.
            erased = await erasure.erase(
                c.env.pool, c.env.layer, first, actor="t", reason="retention"
            )
            assert erased.payload is True
            assert erased.artifacts == 2  # noqa: PLR2004
            assert await _refs(c) == {shared, other_page}
            assert page not in await _refs(c)
            released = await c.val(
                "SELECT released_at IS NOT NULL FROM flow_providers.events WHERE event_id = '1'"
            )
            assert released is True
            # The last holder goes: nothing of the two runs is left.
            erased = await erasure.erase(c.env.pool, c.env.layer, second, actor="t", reason="x")
            assert erased.artifacts == 2  # noqa: PLR2004
            assert await _refs(c) == set()
            # Erasing again finds nothing more and says so.
            again = await erasure.erase(c.env.pool, c.env.layer, second, actor="t", reason="x")
            assert (again.payload, again.artifacts) == (False, 0)

    run(body())


def test_a_replayed_run_holds_the_artifacts_of_its_event(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as c:
            ref = await _upload(c, b"pdf", subscription="s1")
            await _deliver(c, event(1, flowartifacts=ref))
            await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once()
            first = await _run_of(c, "1")
            seq = await c.val("SELECT seq FROM flow_providers.events WHERE event_id = '1'")
            catalog = Catalog(c.env.pool)
            replay = await c.env.layer.start(
                await catalog.replay_start(seq, actor="op", identify=event_identity)
            )
            await catalog.record_replay(seq, replay)
            await _finish_all(c)
            # The first run goes, the replay still reads the artifact.
            assert (await erasure.erase(c.env.pool, c.env.layer, first, actor="t", reason="x")) == (
                erasure.Erased(True, 0)
            )
            assert await _refs(c) == {ref}
            erased = await erasure.erase(c.env.pool, c.env.layer, replay, actor="t", reason="x")
            assert erased == erasure.Erased(True, 1)
            assert await _refs(c) == set()

    run(body())


def test_artifacts_of_events_without_a_run_are_kept_for_a_bounded_period(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as c:
            skipped = await _upload(c, b"skip", subscription="s1")
            waiting = await _upload(c, b"wait", subscription="s1")
            kept = await _upload(c, b"keep", subscription="s1")
            await _deliver(c, event(1, flowartifacts=skipped), event(2, flowartifacts=kept))

            async def admit(subscription: str, digest: str, envelope: Any) -> bool:
                return bool(envelope["id"] != "1")

            assert (
                await Consumer(
                    c.env.pool, c.env.layer, identify=event_identity, admit=admit
                ).run_once()
                == 2
            )  # noqa: PLR2004
            await _deliver(c, event(3, flowartifacts=waiting))  # not consumed yet
            # Within the hold of an unreferenced upload nothing goes.
            assert await c.registry.expire() == (0, 0)
            assert await _refs(c) == {skipped, waiting, kept}
            await c.sql(
                "UPDATE flow_providers.events SET received_at = received_at - interval '25 hours'"
            )
            # The event without a run no longer holds its artifact; an event not
            # consumed yet and one that started a run still do.
            artifacts, _ = await c.registry.expire()
            assert artifacts == 1
            assert await _refs(c) == {waiting, kept}
            # A replay after that finds the artifact gone (ADR 0096: refused).

    run(body())


def test_the_retention_purge_erases_artifacts_and_records_only_counts(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as c:
            ref = await _upload(c, b"mail of a@b.c", subscription="s1")
            await _deliver(c, event(1, flowartifacts=ref))
            await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once()
            run_id = await _run_of(c, "1")
            page = await _upload(c, b"rows", execution=f"{run_id}:a:1")
            await _finish_all(c)
            await backdate_end(c.env, run_id, "31 days")
            purge = RunPurge(c.env.pool, c.env.layer)
            assert await purge.sweep() == (1, 0)
            assert ref not in await _refs(c)
            assert page not in await _refs(c)
            (entry,) = [
                json.loads(r["body"])
                for r in await c.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            ]
            assert entry["action"] == "run.retention"
            assert (entry["detail"]["erased"], entry["detail"]["artifacts"]) == (1, 2)
            assert ref not in json.dumps(entry)
            assert "a@b.c" not in json.dumps(entry)

    run(body())


def test_an_erasure_is_applied_to_the_artifacts_again_after_a_restore(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as c:
            ref = await _upload(c, b"pdf", subscription="s1")
            await _deliver(c, event(1, flowartifacts=ref))
            await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once()
            run_id = await _run_of(c, "1")
            await _finish_all(c)
            backup = dict(
                await c.env.pool.fetchrow(
                    "SELECT ref, provider, subscription, data, size, sha256, media_type,"
                    " referenced FROM flow_providers.artifacts WHERE ref = $1",
                    ref,
                )
            )
            await erasure.erase(c.env.pool, c.env.layer, run_id, actor="t", reason="x")
            assert await _refs(c) == set()
            # A restore of a backup taken before the erasure brings back the
            # payload, the event as unreleased and the artifact.
            await restore_payload(c.env, run_id, {"customer": "a@b.c"})
            await c.sql("UPDATE flow_providers.events SET released_at = NULL")
            await c.sql(
                "INSERT INTO flow_providers.artifacts (ref, provider, subscription, data, size,"
                " sha256, media_type, referenced) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
                *backup.values(),
            )
            entry = {"action": "run.erased", "object": str(run_id), "detail": {"request": 1}}
            await subject_rights.erase_again(c.env.pool, c.env.layer, entry, "flow-restore")
            assert await _refs(c) == set()
            assert (await c.env.layer.run(run_id)).erased_at is not None

    run(body())


def test_a_run_not_ended_keeps_its_artifacts(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as c:
            ref = await _upload(c, b"pdf", subscription="s1")
            await _deliver(c, event(1, flowartifacts=ref))
            await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once()
            run_id = await _run_of(c, "1")
            with pytest.raises(InvalidTransitionError):
                await erasure.erase(c.env.pool, c.env.layer, run_id, actor="t", reason="x")
            assert await _refs(c) == {ref}

    run(body())


def test_event_payloads_end_with_their_run_and_after_gw_34(dsn: str) -> None:  # noqa: F811
    # GW-34, ADR 0106: the envelope is the run input; erasing the run erases
    # it, and every consumed event loses it after 30 days (dropped: 14 days).
    # What remains (id, source, type, artifact references) names nobody.
    async def body() -> None:
        async with rig(dsn) as c:
            ref = await _upload(c, b"pdf", subscription="s1")
            await _deliver(
                c,
                event(1, flowartifacts=ref, subject="erika@example.org"),
                event(2),
                event(3),
            )
            assert await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once() == 3  # noqa: PLR2004
            await _finish_all(c)

            async def envelope(i: str) -> dict[str, Any]:
                value = await c.val(
                    "SELECT envelope FROM flow_providers.events WHERE event_id = $1", i
                )
                return dict(value)

            await erasure.erase(
                c.env.pool, c.env.layer, await _run_of(c, "1"), actor="t", reason="x"
            )
            gone = await envelope("1")
            assert gone == {
                "specversion": "1.0",
                "id": "1",
                "source": "urn:demo:s1",
                "type": "x.demo.tick.v1",
                "flowartifacts": ref,
                "flowerased": True,
            }
            seq = await c.val("SELECT seq FROM flow_providers.events WHERE event_id = '1'")
            with pytest.raises(ErasedError):
                await Catalog(c.env.pool).replay_start(seq, actor="op", identify=event_identity)
            # Within GW-34 nothing else is touched.
            assert await artifact_holds.erase_due(c.env.pool) == 0
            assert (await envelope("2"))["data"] == {"n": 2}
            await c.env.pool.execute(
                "UPDATE flow_providers.events SET received_at = received_at - interval '31 days'"
                " WHERE event_id = '2'"
            )
            await c.env.pool.execute(
                "UPDATE flow_providers.events SET dropped = true,"
                " received_at = received_at - interval '15 days' WHERE event_id = '3'"
            )
            assert await artifact_holds.erase_due(c.env.pool) == 2  # noqa: PLR2004
            assert "data" not in await envelope("2")
            assert "data" not in await envelope("3")
            assert await artifact_holds.erase_due(c.env.pool) == 0  # once

    run(body())
