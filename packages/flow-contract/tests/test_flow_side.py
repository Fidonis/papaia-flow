"""Artifacts, pull fencing, the consumer and the ingress privileges (WP7)."""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
from typing import Any

import asyncpg
import pytest
from contract_support import KEY, contract, event
from engine_support import dsn, event_identity, run  # noqa: F401 - fixture

from papaia_flow_contract import ingress as ing
from papaia_flow_contract import limits
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.roles import ingress_grants, provision_ingress_role
from papaia_flow_engine import pool as engine_pool

# Runs started by the consumer, as recorded at the events.
RUNS = "SELECT count(DISTINCT run_id) FROM flow_providers.events"


def _sum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


async def _grant(c: object, provider: str, *executions: str, seconds: float = 60) -> None:
    actions = PgActions(c.env.pool)  # type: ignore[attr-defined]
    until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)
    for execution in executions:
        await actions.grant_execution(provider, execution, until)


def test_artifact_upload_fetch_and_tokens(dsn: str) -> None:  # noqa: F811
    # AR-62: fetch with a foreign or expired token is rejected.
    async def body() -> None:
        async with contract(dsn) as c:
            inst = await c.instance()
            await _grant(c, inst.provider, "e1", "e2")
            data = b"\x00" * 100_000
            with pytest.raises(ing.BadRequestError, match="checksum"):
                await c.ingress.put_artifact(inst, data, _sum(b"x"), "a/b", execution="e1")
            with pytest.raises(ing.BadRequestError, match="binding"):
                await c.ingress.put_artifact(inst, data, _sum(data), "a/b")
            art = await c.ingress.put_artifact(
                inst, data, _sum(data), "application/octet-stream", execution="e1"
            )
            assert (art.size, art.sha256) == (len(data), _sum(data))
            token = c.ingress.artifact_token(art.ref, "e1")
            assert await c.ingress.get_artifact(art.ref, token) == (
                data,
                "application/octet-stream",
            )
            other = await c.ingress.put_artifact(inst, b"o", _sum(b"o"), "t/p", execution="e2")
            with pytest.raises(ing.ForbiddenError):  # token for another artifact
                await c.ingress.get_artifact(other.ref, token)
            with pytest.raises(ing.ForbiddenError):  # token for another execution
                await c.ingress.get_artifact(other.ref, c.ingress.artifact_token(other.ref, "e1"))
            # ADR 0096: flow-control hands an artifact of the run to a step of
            # another execution with an input token; it is still bound to the
            # artifact and can be neither forged nor reused for another one.
            given = c.ingress.artifact_token(other.ref, "e1", input_of_run=True)
            assert await c.ingress.get_artifact(other.ref, given) == (b"o", "t/p")
            with pytest.raises(ing.ForbiddenError):
                await c.ingress.get_artifact(art.ref, given)
            expired = c.ingress.artifact_token(art.ref, "e1", ttl_s=-1)
            with pytest.raises(ing.UnauthorizedError, match="expired"):
                await c.ingress.get_artifact(art.ref, expired)
            forged = ing.PgIngress(c.env.pool, b"z" * 32).artifact_token(art.ref, "e1")
            with pytest.raises(ing.UnauthorizedError):
                await c.ingress.get_artifact(art.ref, forged)
            with pytest.raises(ing.UnauthorizedError):
                await c.ingress.get_artifact(art.ref, "garbage")
            with pytest.raises(ing.NotFoundError):
                await c.ingress.get_artifact("art_none", c.ingress.artifact_token("art_none", "e1"))

    run(body())


def test_unreferenced_upload_expires(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst = await c.instance()
            kept = await c.ingress.put_artifact(inst, b"k", _sum(b"k"), "t/p", subscription="s1")
            gone = await c.ingress.put_artifact(
                inst, b"g", _sum(b"g"), "t/p", subscription="s1", ttl_s=0.0
            )
            with pytest.raises(ing.NotFoundError):
                await c.ingress.put_artifact(inst, b"g", _sum(b"g"), "t/p", subscription="nope")
            await c.ingress.reference_artifact(kept.ref, "run-1")
            await asyncio.sleep(0.01)
            assert await c.registry.expire() == (1, 0)
            refs = {
                r["ref"] for r in await c.env.pool.fetch("SELECT ref FROM flow_providers.artifacts")
            }
            assert refs == {kept.ref}
            assert gone.ref not in refs
            token = c.ingress.artifact_token(kept.ref, "run-1")
            assert (await c.ingress.get_artifact(kept.ref, token))[0] == b"k"

    run(body())


def test_claim_check_keeps_the_artifacts_an_accepted_event_names(dsn: str) -> None:  # noqa: F811
    # AR-62, ADR 0090: an event names its uploads in `flowartifacts`; only
    # uploads of the same provider and subscription that have not expired.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            await c.bind("s2", source="urn:demo:s2")
            inst, epoch = await c.leased()
            big = b"{}" + b" " * 100_000
            art = await c.ingress.put_artifact(
                inst, big, _sum(big), "application/json", subscription="s1"
            )
            foreign = await c.ingress.put_artifact(inst, b"f", _sum(b"f"), "t/p", subscription="s2")
            gone = await c.ingress.put_artifact(
                inst, b"g", _sum(b"g"), "t/p", subscription="s1", ttl_s=0.0
            )
            await asyncio.sleep(0.01)
            named = [
                event(1, flowartifacts=art.ref),
                event(2, flowartifacts=foreign.ref),
                event(3, flowartifacts=gone.ref),
                event(4, flowartifacts="art_" + "0" * 32),
            ]
            result = await c.ingress.deliver(inst, "s1", epoch, named)
            assert [(r.status, r.reason) for r in result.results] == [
                ("accepted", None),
                ("rejected", "unknown_artifact"),
                ("rejected", "unknown_artifact"),
                ("rejected", "unknown_artifact"),
            ]
            kept = await c.env.pool.fetch(
                "SELECT ref FROM flow_providers.artifacts WHERE referenced"
            )
            assert [r["ref"] for r in kept] == [art.ref]
            assert await c.registry.expire() == (1, 0)

    run(body())


def test_artifact_size_limit(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(limits, "ARTIFACT_MAX_BYTES", 10)

    async def body() -> None:
        async with contract(dsn) as c:
            inst = await c.instance()
            with pytest.raises(ing.TooLargeError):
                await c.ingress.put_artifact(inst, b"x" * 11, _sum(b"x" * 11), "t/p", execution="e")

    run(body())


def test_poll_claims_are_fenced_by_epoch(dsn: str) -> None:  # noqa: F811
    # MP-f proposal 7: only the latest poll job stores events and marker.
    async def body() -> None:
        async with contract(dsn, delivery="pull") as c:
            await c.bind()
            assert await c.registry.delivery_mode("s1") == "pull"
            assert await c.registry.assign_leases() == []  # pull is not leased
            (job,) = await c.registry.claim_poll(interval_s=60)
            assert await c.registry.claim_poll() == []  # not due again yet
            await c.sql("UPDATE flow_providers.subscriptions SET poll_due = NULL")
            (newer,) = await c.registry.claim_poll()
            assert newer.epoch == job.epoch + 1
            late = await c.ingress.deliver(None, "s1", job.epoch, [event(1)], "p1")
            assert late.results[0].reason == "stale_lease"
            ok = await c.ingress.deliver(None, "s1", newer.epoch, [event(1)], "p1")
            assert ok.results[0].status == "accepted"
            await c.sql("UPDATE flow_providers.subscriptions SET poll_due = NULL")
            (third,) = await c.registry.claim_poll()
            assert third.position == "p1"

    run(body())


def test_one_run_per_event_and_restart_after_crash(dsn: str) -> None:  # noqa: F811
    # AR-53, OP-105: the consumer crashed after starting the run.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2)])
            consumer = Consumer(c.env.pool, c.env.layer, identify=event_identity)
            first_seq = await c.val("SELECT min(seq) FROM flow_providers.events")
            row = await c.env.pool.fetchrow(
                "SELECT e.seq, e.envelope, s.id AS subscription, s.workflow, s.folder,"
                " s.deployment_digest, s.overlap FROM flow_providers.events e"
                " JOIN flow_providers.subscriptions s ON s.id = e.subscription WHERE e.seq = $1",
                first_seq,
            )
            crashed = await consumer._start(row)  # started, never marked
            assert crashed is not None
            assert await consumer.run_once() == 2
            assert await consumer.run_once() == 0
            assert await c.val(RUNS) == 2
            assert (
                await c.val("SELECT run_id FROM flow_providers.events WHERE seq = $1", first_seq)
                == crashed
            )
            view = await c.env.layer.run(crashed)
            assert view.state == "queued"
            # The run input is the event itself: definitions read trigger.data.
            assert view.input["id"] == "1"
            assert view.input["data"] == {"n": 1}

    run(body())


@pytest.mark.parametrize(("overlap", "runs", "skipped"), [("skip", 1, 2), ("queue", 3, 0)])
def test_overlap_protection(dsn: str, overlap: str, runs: int, skipped: int) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(overlap=overlap)
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2), event(3)])
            await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once()
            assert await c.val(RUNS) == runs
            assert (
                await c.val(
                    "SELECT count(*) FROM flow_providers.audit WHERE action = 'skipped_overlap'"
                )
                == skipped
            )
            assert await c.val("SELECT count(*) FROM flow_providers.events WHERE consumed") == 3

    run(body())


def test_events_the_trigger_filter_refuses_start_no_run(dsn: str) -> None:  # noqa: F811
    # The filter `when` of the trigger decides before the start; a refused
    # event is consumed without a run and audited as skipped_filter.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2), event(3)])
            seen: list[tuple[str, str, int]] = []

            async def admit(subscription: str, digest: str, envelope: Any) -> bool:
                seen.append((subscription, digest, envelope["data"]["n"]))
                return bool(envelope["data"]["n"] != 2)  # noqa: PLR2004

            consumer = Consumer(c.env.pool, c.env.layer, identify=event_identity, admit=admit)
            assert await consumer.run_once() == 3  # noqa: PLR2004
            assert await c.val(RUNS) == 2  # noqa: PLR2004
            assert [n for _, _, n in seen] == [1, 2, 3]
            assert {s for s, _, _ in seen} == {"s1"}
            audit = await c.val(
                "SELECT detail ->> 'sequence' FROM flow_providers.audit"
                " WHERE action = 'skipped_filter'"
            )
            assert audit is not None
            assert await c.val("SELECT count(*) FROM flow_providers.events WHERE consumed") == 3

    run(body())


def test_events_of_a_signalling_trigger_wake_runs_instead_of_starting(dsn: str) -> None:  # noqa: F811
    # FA-35, ADR 0095: the consumer hands the event to waiting runs of the
    # subscription's workflow; nothing starts, and the outcome is audited.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2), event(3)])
            sent: list[tuple[str, str, Any, str | None]] = []

            class Layer:
                async def start(self, start: Any) -> int:
                    return await c.env.layer.start(start)

                async def deliver_signal(
                    self,
                    name: str,
                    corr: str,
                    payload: Any = None,
                    workflow: str | None = None,
                    *,
                    told_at: Any = None,
                ) -> list[int]:
                    # Who is behind such an event is not told of debug (ADR 0246).
                    assert told_at is None
                    sent.append((name, corr, payload["id"], workflow))
                    return [41] if corr == "k-1" else []

            async def signal(sub: str, digest: str, envelope: Any) -> tuple[str, str | None] | None:
                n = envelope["data"]["n"]
                return None if n == 3 else ("reply", "k-1" if n == 1 else None)  # noqa: PLR2004

            assert (
                await Consumer(
                    c.env.pool, Layer(), identify=event_identity, signal=signal
                ).run_once()
                == 3
            )  # noqa: PLR2004
            assert sent == [("reply", "k-1", "1", "w")]
            assert await c.val(RUNS) == 1  # only the third event started a run
            audit = await c.env.pool.fetch(
                "SELECT action, detail FROM flow_providers.audit"
                " WHERE action LIKE 'signal%' ORDER BY id"
            )
            assert [(a["action"], a["detail"].get("runs")) for a in audit] == [
                ("signalled", [41]),
                ("signal_failed", None),
            ]

    run(body())


def test_events_of_a_deactivated_subscription_start_no_run(dsn: str) -> None:  # noqa: F811
    # A retired workflow (M2 WP11): events accepted before the deactivation
    # are consumed without a run and audited; they stay readable.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2)])
            await c.sql("UPDATE flow_providers.subscriptions SET active = false")
            assert await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once() == 2  # noqa: PLR2004
            assert await c.val(RUNS) == 0
            assert (
                await c.val(
                    "SELECT count(*) FROM flow_providers.audit WHERE action = 'skipped_inactive'"
                )
                == 2  # noqa: PLR2004
            )
            assert await c.val("SELECT count(*) FROM flow_providers.events WHERE consumed") == 2  # noqa: PLR2004

    run(body())


def test_ingress_role_has_only_its_privileges(dsn: str) -> None:  # noqa: F811
    # OP-07 / B-04 as extended by ADR 0008.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            await c.sql("DROP ROLE IF EXISTS flow_ingress_t")
            await c.sql("CREATE ROLE flow_ingress_t NOLOGIN")
            for stmt in ingress_grants("flow_ingress_t"):
                await c.sql(stmt)
            restricted = await asyncpg.create_pool(
                c.env.dsn, min_size=1, max_size=2, init=_as_ingress
            )
            try:
                ingress = ing.PgIngress(restricted, KEY)
                session = await ingress.open_session("demo", "i1", c.digest, ["v1alpha"])
                inst = await ingress.authenticate(session.token)
                await ingress.subscriptions(inst)
                await c.registry.assign_leases()
                (sub,) = (await ingress.subscriptions(inst)).subscriptions
                result = await ingress.deliver(inst, "s1", sub.epoch, [event(1)], "p1")
                assert result.results[0].status == "accepted"
                data = b"a"
                await ingress.put_artifact(inst, data, _sum(data), "t/p", subscription="s1")
                # WP8: replay lock, back channel and callbacks with the ingress role.
                assert await ingress.first_delivery("demo", "m-1") is True
                assert await ingress.first_delivery("demo", "m-1") is False
                owner = PgActions(c.env.pool)
                limited = PgActions(restricted)
                soon = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=1)
                job = await owner.enqueue(
                    "demo", "a", {}, run_id=1, fence=1, repeatability="safe", deadline=soon
                )
                assert [j.id for j in await limited.fetch(inst, 1, 0)] == [job]
                await limited.answer(inst, job, {"status": "succeeded"})
                cb, token = await owner.open_callback("demo", run_id=1, fence=1, deadline=soon)
                await limited.callback(cb, token, "demo", {"status": "succeeded"})
                async with restricted.acquire() as con:
                    for forbidden in (
                        "INSERT INTO flow_providers.action_jobs (id, provider, action, call,"
                        " run_id, fence, repeatability, fetch_by, deadline) VALUES ('x', 'demo',"
                        " 'a', '{}', 1, 1, 'safe', now(), now())",
                        "UPDATE flow_providers.action_jobs SET call = '{}'",
                        "DELETE FROM flow_providers.delivery_ids",
                        "UPDATE flow_providers.callbacks SET token_hash = ''",
                        "UPDATE flow_providers.providers SET signing_keys = '{}'",
                        "UPDATE flow_providers.subscriptions SET epoch = 99",
                        "UPDATE flow_providers.subscriptions SET lease_instance = NULL",
                        "DELETE FROM flow_providers.events",
                        "UPDATE flow_providers.events SET run_id = 1",
                        "UPDATE flow_providers.providers SET state = 'accepted'",
                        "DELETE FROM flow_providers.audit",
                    ):
                        with pytest.raises(asyncpg.InsufficientPrivilegeError):
                            await con.execute(forbidden)
            finally:
                await restricted.close()
                await c.sql("DROP OWNED BY flow_ingress_t")
                await c.sql("DROP ROLE flow_ingress_t")

    run(body())


async def _as_ingress(con: asyncpg.Connection) -> None:
    # Same codecs as the pool of flow-ingress (engine_pool.create_pool).
    await engine_pool.init_connection(con)
    await con.execute("SET ROLE flow_ingress_t")


def test_role_name_is_checked() -> None:
    with pytest.raises(ValueError, match="role"):
        ingress_grants("x; DROP TABLE y")


def test_provisioned_ingress_login_role_cannot_leave_op07(dsn: str) -> None:  # noqa: F811
    # Dev stack: flow-ingress logs in with this role, never as owner (WP8 decision 2).
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            password = "x" * 24
            async with c.env.pool.acquire() as con:
                if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = 'flow_ingress_l'"):
                    await con.execute("DROP OWNED BY flow_ingress_l CASCADE")
                await provision_ingress_role(con, "flow_ingress_l", password)
                await provision_ingress_role(con, "flow_ingress_l", password)  # idempotent
            con = await asyncpg.connect(c.env.dsn, user="flow_ingress_l", password=password)
            try:
                assert await con.fetchval("SELECT current_user") == "flow_ingress_l"
                assert await con.fetchval("SELECT count(*) FROM flow_providers.providers") >= 1
                for stmt in (
                    "DELETE FROM flow_providers.events",
                    "UPDATE flow_providers.subscriptions SET epoch = 0",
                    "SELECT count(*) FROM pg_catalog.pg_authid",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await con.execute(stmt)
            finally:
                await con.close()
            async with c.env.pool.acquire() as con:
                await con.execute("DROP OWNED BY flow_ingress_l CASCADE")
                await con.execute("DROP ROLE flow_ingress_l")

    run(body())


def test_provision_rejects_bad_role_and_short_password() -> None:
    async def body() -> None:
        with pytest.raises(ValueError, match="invalid role"):
            await provision_ingress_role(None, "x; DROP", "y" * 20)
        with pytest.raises(ValueError, match="shorter"):
            await provision_ingress_role(None, "flow_ingress", "short")

    run(body())


def test_upload_binds_to_an_execution_only_for_the_provider_it_was_handed_to(
    dsn: str,  # noqa: F811
) -> None:
    """ADR 0080: an execution id can be guessed; flow-control's record of the
    claim decides which provider may bind uploads to it, and until when."""

    async def body() -> None:
        async with contract(dsn) as c:
            inst = await c.instance()
            data = b"row\n"
            with pytest.raises(ing.NotFoundError, match="unknown_execution"):
                await c.ingress.put_artifact(inst, data, _sum(data), "t/p", execution="7:rows:1")
            await c.env.pool.execute(
                "INSERT INTO flow_providers.providers (name, manifest, manifest_digest)"
                " SELECT 'other', manifest, manifest_digest FROM flow_providers.providers"
                " WHERE name = $1",
                inst.provider,
            )
            await _grant(c, "other", "7:rows:1")
            with pytest.raises(ing.NotFoundError, match="unknown_execution"):
                await c.ingress.put_artifact(inst, data, _sum(data), "t/p", execution="7:rows:1")
            # A later claim for this provider does not take the execution over.
            await _grant(c, inst.provider, "7:rows:1")
            with pytest.raises(ing.NotFoundError, match="unknown_execution"):
                await c.ingress.put_artifact(inst, data, _sum(data), "t/p", execution="7:rows:1")
            await _grant(c, inst.provider, "7:rows:2")
            art = await c.ingress.put_artifact(inst, data, _sum(data), "t/p", execution="7:rows:2")
            assert art.size == len(data)
            await _grant(c, inst.provider, "7:rows:3", seconds=-120)
            with pytest.raises(ing.NotFoundError, match="unknown_execution"):
                await c.ingress.put_artifact(inst, data, _sum(data), "t/p", execution="7:rows:3")
            assert await PgActions(c.env.pool).purge() >= 1
            left = await c.env.pool.fetchval(
                "SELECT count(*) FROM flow_providers.executions WHERE execution = '7:rows:3'"
            )
            assert left == 0

    run(body())


def test_unreferenced_uploads_expire_after_24_hours() -> None:
    """Decision B3."""
    assert limits.ARTIFACT_UNREFERENCED_TTL_S == 24 * 3600


def test_a_trigger_run_continues_the_trace_of_its_event(dsn: str) -> None:  # noqa: F811
    # OP-29, B-20 (ADR 0081): an event with the CloudEvents attribute
    # `traceparent` starts a run in the same trace; without one, or with an
    # invalid one, the run starts a trace of its own.
    trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    given = f"00-{trace}-00f067aa0ba902b7-01"

    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            events = [event(1, traceparent=given), event(2), event(3, traceparent="00-bad")]
            await c.ingress.deliver(inst, "s1", epoch, events)
            assert await Consumer(c.env.pool, c.env.layer, identify=event_identity).run_once() == 3  # noqa: PLR2004
            found: dict[str, str] = {}
            for summary in await c.env.layer.runs():
                view = await c.env.layer.run(summary.run_id)
                assert view.traceparent is not None
                found[view.input["id"]] = view.traceparent
            assert found["1"].split("-")[1] == trace
            assert found["1"] != given  # a child span of the span of the event
            assert len({v.split("-")[1] for v in found.values()}) == 3  # noqa: PLR2004

    run(body())
