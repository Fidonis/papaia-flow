"""Operator views of providers, subscriptions and events (WP9, FA-19)."""

from __future__ import annotations

import pytest
from contract_support import contract, event
from engine_support import dsn, event_identity, run  # noqa: F401 - fixture

from papaia_flow_contract.admin import Catalog, NotFoundError


def test_providers_subscriptions_and_verification(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            cat = Catalog(c.env.pool)
            (prov,) = await cat.providers()
            assert (prov["name"], prov["state"], prov["version"]) == ("demo", "accepted", "1.0.0")
            assert (await cat.provider("demo"))["manifest"]["metadata"]["name"] == "demo"
            assert (await cat.verify_provider("demo"))["ok"] is True
            await c.sql(
                "UPDATE flow_providers.providers SET manifest_digest = $1", "sha256:" + "0" * 64
            )
            codes = [f["code"] for f in (await cat.verify_provider("demo"))["findings"]]
            assert codes == ["manifest_digest_mismatch"]
            (sub,) = await cat.subscriptions("demo")
            assert (sub["id"], sub["trigger"], sub["leased"]) == ("s1", "tick@1", False)
            assert await cat.subscriptions("other") == []
            with pytest.raises(NotFoundError):
                await cat.provider("nope")
            with pytest.raises(NotFoundError):
                await cat.subscription("nope")

    run(body())


def test_reset_position_raises_the_epoch_and_is_audited(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1)], "p1")
            cat = Catalog(c.env.pool)
            sub = await cat.reset_position("s1", "p0", actor="otto")
            assert (sub["position"], sub["epoch"], sub["leased"]) == ("p0", epoch + 1, False)
            # The old lease holder is fenced out.
            stale = await c.ingress.deliver(inst, "s1", epoch, [event(2)], "p2")
            assert {r.reason for r in stale.results} == {"stale_lease"}
            assert await c.val("SELECT position FROM flow_providers.subscriptions") == "p0"
            assert (
                await c.val(
                    "SELECT count(*) FROM flow_providers.audit WHERE action = 'position_reset'"
                )
                == 1
            )
            with pytest.raises(ValueError, match="at most"):
                await cat.reset_position("s1", "x" * 5000)
            with pytest.raises(NotFoundError):
                await cat.reset_position("nope", None)

    run(body())


def test_events_are_listed_and_replayed_as_a_new_start(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2)], "p")
            cat = Catalog(c.env.pool)
            listed = await cat.events("s1")
            assert [e["id"] for e in listed] == ["2", "1"]
            first = listed[-1]["sequence"]
            assert [e["id"] for e in await cat.events(before=listed[0]["sequence"])] == ["1"]
            got = await cat.event(first)
            assert got["envelope"]["data"] == {"n": 1}
            start = await cat.replay_start(first, actor="otto", identify=event_identity)
            assert start.trigger_event is None
            # A replayed run acts as the account of the subscription (FL-14).
            assert start.identity is not None
            assert start.identity.subject == "svc-flow-test"
            assert (await cat.replay_start(first, actor="otto")).identity is None
            assert start.input == got["envelope"]
            with pytest.raises(NotFoundError):
                await cat.event(10_000)
            with pytest.raises(NotFoundError):
                await cat.replay_start(10_000)

    run(body())
