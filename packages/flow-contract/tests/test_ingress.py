"""Flow side of the contract on PostgreSQL (WP7): sessions, heartbeat, leases,
delivery answers, marker, dedup, rate, backlog, overflow, kill switch.

Rebuilds the conformance cases of spike f as product tests (MP-f).
"""

from __future__ import annotations

from importlib import resources

import asyncpg
import pytest
from contract_support import contract, event
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract import ingress as ing
from papaia_flow_contract import limits


def test_session_checks_provider_digest_and_contract(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            with pytest.raises(ing.ForbiddenError):
                await c.ingress.open_session("nope", "i1", c.digest, ["v1alpha"])
            with pytest.raises(ing.ConflictError, match="manifest_digest"):
                await c.ingress.open_session("demo", "i1", "sha256:" + "0" * 64, ["v1alpha"])
            with pytest.raises(ing.ConflictError, match="contract_version"):
                await c.ingress.open_session("demo", "i1", c.digest, ["v2"])
            first = await c.ingress.open_session("demo", "i1", c.digest, ["v1alpha"])
            inst = await c.ingress.authenticate(first.token)
            assert (inst.provider, inst.name) == ("demo", "i1")
            # The token is stored only as a hash.
            stored = await c.val("SELECT token_hash FROM flow_providers.instances")
            assert first.token.encode() not in bytes(stored)
            # A new session of the same instance ends the old one.
            await c.ingress.open_session("demo", "i1", c.digest, ["v1alpha"])
            with pytest.raises(ing.UnauthorizedError):
                await c.ingress.authenticate(first.token)
            await c.registry.set_state("demo", "suspended")
            with pytest.raises(ing.ForbiddenError, match="provider_suspended"):
                await c.ingress.open_session("demo", "i2", c.digest, ["v1alpha"])

    run(body())


def test_lease_epoch_config_and_marker_in_listing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(config={"cron": "* * * * *"})
            inst = await c.instance()
            assert (await c.ingress.subscriptions(inst)).subscriptions == ()
            await c.registry.assign_leases()
            listing = await c.ingress.subscriptions(inst)
            (sub,) = listing.subscriptions
            assert (sub.id, sub.config, sub.position, sub.epoch) == (
                "s1",
                {"cron": "* * * * *"},
                None,
                1,
            )
            assert listing.heartbeat_interval_s == limits.HEARTBEAT_INTERVAL_S
            result = await c.ingress.deliver(inst, "s1", 1, [event(1, "urn:demo:s1")], "p1")
            assert result.position_stored
            again = await c.ingress.subscriptions(inst)
            assert again.subscriptions[0].position == "p1"
            # The marker is not part of the revision: no wake-up per delivery.
            assert again.revision == listing.revision

    run(body())


def test_long_poll_returns_on_change_or_after_wait(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            c.ingress.long_poll_step_s = 0.02
            inst = await c.instance()
            empty = await c.ingress.subscriptions(inst)
            same = await c.ingress.subscriptions(inst, wait_s=0.1, revision=empty.revision)
            assert same.revision == empty.revision
            await c.bind()
            await c.registry.assign_leases()
            changed = await c.ingress.subscriptions(inst, wait_s=5, revision=empty.revision)
            assert changed.revision != empty.revision

    run(body())


def test_answers_per_event_in_request_order(dsn: str) -> None:  # noqa: F811
    # AR-53: accepted, duplicate or rejected with a reason, after the commit.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            batch = [
                event(1),
                event(2, "urn:other"),
                {"specversion": "1.0", "id": "x"},
                event(1),
                event(3, flowtaint="trusted"),
                event(4, data="x" * limits.ENVELOPE_MAX_BYTES),
                event(5),
            ]
            result = await c.ingress.deliver(inst, "s1", epoch, batch)
            got = [(r.id, r.status, r.reason) for r in result.results]
            assert got == [
                ("1", "accepted", None),
                ("2", "rejected", "wrong_source"),
                ("x", "rejected", "invalid_event"),
                ("1", "duplicate", None),
                ("3", "rejected", "invalid_event"),
                ("4", "rejected", "too_large"),
                ("5", "accepted", None),
            ]
            seqs = [r.sequence or 0 for r in result.results if r.status == "accepted"]
            assert seqs == sorted(seqs)
            envelope = await c.val(
                "SELECT envelope FROM flow_providers.events WHERE event_id = '1'"
            )
            assert envelope["flowtaint"] == "untrusted"
            assert envelope["flowsubscription"] == "s1"
            # The envelope is a JSON document, so its fields are reachable in SQL.
            kind, n = await c.env.pool.fetchrow(
                "SELECT jsonb_typeof(envelope), envelope->'data'->>'n'"
                " FROM flow_providers.events WHERE event_id = '1'"
            )
            assert (kind, n) == ("object", "1")
            again = await c.ingress.deliver(inst, "s1", epoch, [event(5)])
            assert again.results[0].status == "duplicate"

    run(body())


def test_dedup_window_ends_after_gw26(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1)])
            await c.sql(
                "UPDATE flow_providers.event_keys"
                " SET received_at = received_at - interval '25 hours'"
            )
            result = await c.ingress.deliver(inst, "s1", epoch, [event(1)])
            assert result.results[0].status == "accepted"
            assert await c.registry.expire() == (0, 0)

    run(body())


def test_stale_epoch_is_rejected_and_stores_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            result = await c.ingress.deliver(inst, "s1", epoch + 1, [event(1), event(2)], "p")
            assert {(r.status, r.reason) for r in result.results} == {("rejected", "stale_lease")}
            assert not result.position_stored
            assert await c.val("SELECT count(*) FROM flow_providers.events") == 0
            assert await c.val("SELECT position FROM flow_providers.subscriptions") is None

    run(body())


def test_takeover_after_three_missed_heartbeats(dsn: str) -> None:  # noqa: F811
    # AR-63, OP-06, GW-58: the second instance continues at the last marker
    # with a higher epoch; the first one is fenced; overlap is caught by dedup.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            first, epoch = await c.leased()
            other = await c.instance("i2")
            await c.ingress.subscriptions(other)
            await c.ingress.deliver(first, "s1", epoch, [event(1), event(2)], "after-2")
            await c.sql(
                "UPDATE flow_providers.instances SET last_heartbeat = clock_timestamp()"
                " - make_interval(secs => $1) WHERE id = $2",
                float(limits.HEARTBEAT_INTERVAL_S * limits.HEARTBEAT_MISSES + 1),
                first.id,
            )
            await c.expire_lease()
            changes = await c.registry.assign_leases()
            assert changes == [("s1", other.id, epoch + 1)]
            assert await c.val(
                "SELECT disturbed FROM flow_providers.instances WHERE id = $1", first.id
            )
            (sub,) = (await c.ingress.subscriptions(other)).subscriptions
            assert (sub.epoch, sub.position) == (epoch + 1, "after-2")
            late = await c.ingress.deliver(first, "s1", epoch, [event(3)])
            assert late.results[0].reason == "stale_lease"
            result = await c.ingress.deliver(other, "s1", sub.epoch, [event(2), event(3)])
            assert [r.status for r in result.results] == ["duplicate", "accepted"]
            # The first instance gets no subscription any more; the lease is audited.
            assert (await c.ingress.subscriptions(first)).subscriptions == ()
            assert (
                await c.val("SELECT count(*) FROM flow_providers.audit WHERE action='lease'") == 2
            )

    run(body())


def test_lease_without_live_instance_is_withdrawn(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.sql("UPDATE flow_providers.instances SET closed = true")
            assert await c.registry.assign_leases() == [("s1", None, epoch + 1)]
            assert await c.registry.assign_leases() == []

    run(body())


def test_rate_limit_answers_429_with_retry_after(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(rate_per_s=2.0, rate_burst=5)
            inst, epoch = await c.leased()
            with pytest.raises(ing.BackpressureError) as caught:
                await c.ingress.deliver(inst, "s1", epoch, [event(i) for i in range(6)], "p")
            # Time until the bucket holds the batch: (6 - 5) / 2 s, at least 1 s.
            assert caught.value.retry_after_s == 1
            assert await c.val("SELECT count(*) FROM flow_providers.event_keys") == 0
            assert await c.val("SELECT position FROM flow_providers.subscriptions") is None
            ok = await c.ingress.deliver(inst, "s1", epoch, [event(i) for i in range(5)])
            assert {r.status for r in ok.results} == {"accepted"}
            with pytest.raises(ing.BackpressureError):
                await c.ingress.deliver(inst, "s1", epoch, [event(i) for i in range(5, 10)])
            # Duplicates cost no tokens.
            dup = await c.ingress.deliver(inst, "s1", epoch, [event(0)])
            assert dup.results[0].status == "duplicate"

    run(body())


@pytest.mark.parametrize(
    ("rule", "statuses", "left"),
    [
        ("block", None, ["1", "2", "3"]),
        ("drop_newest", ["accepted", "rejected", "rejected"], ["1", "2", "3", "4"]),
        ("drop_oldest", ["accepted", "accepted", "accepted"], ["3", "4", "5", "6"]),
    ],
)
def test_backlog_and_overflow_rules(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    rule: str,
    statuses: list[str] | None,
    left: list[str],
) -> None:
    # GW-54, OP-104: dropped events are counted and audited.
    monkeypatch.setattr(limits, "BACKLOG_PER_SUBSCRIPTION", 4)

    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(overflow=rule)
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(i) for i in (1, 2, 3)], "p3")
            batch = [event(i) for i in (4, 5, 6)]
            if statuses is None:
                with pytest.raises(ing.BackpressureError) as caught:
                    await c.ingress.deliver(inst, "s1", epoch, batch, "p6")
                assert 1 <= caught.value.retry_after_s <= 60
                assert await c.val("SELECT position FROM flow_providers.subscriptions") == "p3"
            else:
                result = await c.ingress.deliver(inst, "s1", epoch, batch, "p6")
                assert [r.status for r in result.results] == statuses
                assert await c.val("SELECT dropped FROM flow_providers.subscriptions") == 2
                assert (
                    await c.val(
                        "SELECT count(*) FROM flow_providers.audit"
                        " WHERE action = 'dropped_overflow'"
                    )
                    == 1
                )
            rows = await c.env.pool.fetch(
                "SELECT event_id FROM flow_providers.events WHERE NOT consumed ORDER BY seq"
            )
            assert [r["event_id"] for r in rows] == left

    run(body())


def test_installation_backlog(dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(limits, "BACKLOG_PER_INSTALLATION", 2)

    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(overflow="drop_oldest")
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2)])
            with pytest.raises(ing.BackpressureError, match="backlog_installation"):
                await c.ingress.deliver(inst, "s1", epoch, [event(3)])

    run(body())


def test_suspended_provider_and_kill_switch_reject_with_403(dsn: str) -> None:  # noqa: F811
    # OP-100: effective at once.
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.env.layer.set_kill_switch("provider:demo", True)
            with pytest.raises(ing.ForbiddenError, match="kill_switch"):
                await c.ingress.deliver(inst, "s1", epoch, [event(1)])
            await c.env.layer.set_kill_switch("provider:demo", False)
            await c.registry.set_state("demo", "suspended")
            with pytest.raises(ing.ForbiddenError, match="provider_suspended"):
                await c.ingress.deliver(inst, "s1", epoch, [event(1)])
            assert await c.val("SELECT count(*) FROM flow_providers.events") == 0

    run(body())


def test_batch_and_marker_limits(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind(rate_burst=1000)
            inst, epoch = await c.leased()
            many = [event(i) for i in range(limits.BATCH_MAX_EVENTS + 1)]
            with pytest.raises(ing.TooLargeError):
                await c.ingress.deliver(inst, "s1", epoch, many)
            heavy = [event(i, data="x" * 60_000) for i in range(20)]
            with pytest.raises(ing.TooLargeError):
                await c.ingress.deliver(inst, "s1", epoch, heavy)
            with pytest.raises(ing.BadRequestError):
                await c.ingress.deliver(inst, "s1", epoch, [], "x" * 4097)
            with pytest.raises(ing.NotFoundError):
                await c.ingress.deliver(inst, "nope", epoch, [event(1)])
            # A marker without events is stored (empty page of a pull job).
            empty = await c.ingress.deliver(inst, "s1", epoch, [], "p0")
            assert empty.position_stored

    run(body())


def test_retry_after_is_clamped() -> None:
    assert ing.retry_after(0.01) == 1
    assert ing.retry_after(4.2) == 5
    assert ing.retry_after(1e6) == 60


def test_token_key_must_be_long_enough() -> None:
    with pytest.raises(ValueError, match="token_key"):
        ing.PgIngress(None, b"short")


def test_migration_unwraps_documents_stored_as_strings(dsn: str) -> None:  # noqa: F811
    # Stacks before the fix stored documents double encoded (a JSON string
    # holding the document); migration 0003 turns them into documents.
    sql = (
        resources.files("papaia_flow_contract.migrations")
        .joinpath("0003_unwrap_string_documents.sql")
        .read_text("utf-8")
    )

    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(7)])
            await c.sql("UPDATE flow_providers.events SET envelope = to_jsonb(envelope::text)")
            await c.sql("UPDATE flow_providers.providers SET manifest = to_jsonb(manifest::text)")
            # The audit is append-only; old rows were inserted as strings.
            await c.sql(
                "INSERT INTO flow_providers.audit (subscription, action, detail)"
                " VALUES ('s1', 'position_reset', to_jsonb('{\"to\": \"p1\"}'::text))"
            )
            assert await c.val("SELECT jsonb_typeof(envelope) FROM flow_providers.events") == (
                "string"
            )
            await c.sql(sql)
            assert (
                await c.val(
                    "SELECT detail->>'to' FROM flow_providers.audit WHERE action = 'position_reset'"
                )
                == "p1"
            )
            with pytest.raises(asyncpg.PostgresError, match="append-only"):
                await c.sql("DELETE FROM flow_providers.audit")
            assert (
                await c.val(
                    "SELECT envelope->'data'->>'n' FROM flow_providers.events WHERE event_id = '7'"
                )
                == "7"
            )
            assert (
                await c.val(
                    "SELECT count(*) FROM flow_providers.providers"
                    " WHERE jsonb_typeof(manifest) <> 'object'"
                )
                == 0
            )

    run(body())
