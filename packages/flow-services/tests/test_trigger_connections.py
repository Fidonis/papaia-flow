"""Connections of triggers (ADR 0089; SE-93, OP-85, P-41, B-19).

A poll of a trigger with a connection carries the connection's settings and
a one-time reference bound to the subscription and the epoch of the poll; a
trigger provider with a standing connection names its lease and gets the
secrets only while it holds that lease. Needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from engine_support import dsn, run  # noqa: F401
from test_secret_refs import (
    PASSWORD,
    PROVIDER,
    SEND,
    Setup,
    _flow_side,
    _manifest,
    _request,
    evaluator,
    setup,
)

from papaia_flow_contract import limits, sealing, spec
from papaia_flow_contract import signing as sg
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding, PollJob
from papaia_flow_contract.tls import client_context
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_sdk import SecretRedeemer, provider_app
from papaia_flow_services.connection_use import Verdict
from papaia_flow_services.secret_refs import RedemptionRefusedError

__all__ = ["evaluator"]
CONFIG = {"host": "broker.example.com", "port": 8883}


def _with_triggers(name: str) -> dict[str, Any]:
    manifest = _manifest(name)
    base = {
        "version": 1,
        "title": {"en": "t"},
        "guarantee": "at_least_once",
        "replay": "none",
        "config_schema": {"type": "object"},
        "events": [{"type": "x.t.v1", "data_schema": {"type": "object"}}],
        "trust": "untrusted",
    }
    manifest["spec"]["triggers"] = [
        {**base, "name": "stream_in", "delivery": "stream"},
        {**base, "name": "pull_in", "delivery": "pull"},
    ]
    return manifest


async def _subscription(s: Setup, trigger: str, connection: str | None = "c1") -> str:
    sub_id = f"wf.{trigger}.{connection or 'none'}"
    await s.r.registry.bind(
        Binding(
            id=sub_id,
            provider=PROVIDER,
            trigger=trigger,
            workflow="wf",
            folder="/",
            deployment_digest="sha256:" + "0" * 64,
            config={},
            source=f"urn:t:{trigger}",
            connection=connection,
        )
    )
    return sub_id


async def _prepare(s: Setup) -> None:
    manifest = _with_triggers(PROVIDER)
    await s.r.registry.register(manifest, trust="operator")
    s.refs.config_of = _config


async def _config(name: str) -> dict[str, Any]:
    return dict(CONFIG) if name == "c1" else {}


async def _refused(s: Setup, cert: str, request: Any) -> str:
    with pytest.raises(RedemptionRefusedError) as exc:
        await s.refs.redeem_answer(cert, request)
    return exc.value.reason


def test_a_poll_carries_settings_and_a_reference_bound_to_its_epoch(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            await _prepare(s)
            sub = await _subscription(s, "pull_in")
            [job] = await s.r.registry.claim_poll(interval_s=0)
            assert job.connection == {"name": "c1"}
            s.r.protocol.connection_config = _config
            handed = await s.r.protocol._poll_connection(job)
            assert handed["name"] == "c1"
            assert handed["config"] == CONFIG
            private, cert, request = _request(s, handed["secret_ref"])
            answer = await s.refs.redeem_answer(cert, request)
            values = sealing.open_sealed(answer["sealed"], private, handed["secret_ref"], PROVIDER)
            assert values == {"password": PASSWORD}
            assert answer["connection"] == {"name": "c1", "config": CONFIG}
            # Spent; and a reference of an overtaken poll gives nothing.
            assert await _refused(s, cert, request) == "unknown_or_spent"
            handed = await s.r.protocol._poll_connection(job)
            await s.r.env.pool.execute(
                "UPDATE flow_providers.subscriptions SET epoch = epoch + 1 WHERE id = $1", sub
            )
            _, cert, request = _request(s, handed["secret_ref"])
            assert await _refused(s, cert, request) == "stale_lease"
            # The poll job of a trigger without a connection carries none.
            await _subscription(s, "pull_in", connection=None)
            chain = await s.r.env.pool.fetch(
                "SELECT body FROM flow_gov.chain WHERE body::text LIKE '%secret.delivered%'"
            )
            assert len(chain) == 1
            assert sub in chain[0]["body"]

    run(body())


async def _lease(s: Setup, sub: str, provider: str = PROVIDER) -> int:
    ingress = PgIngress(s.r.env.pool, b"k" * 32)
    digest = spec.manifest_digest(_with_triggers(provider))
    await ingress.open_session(provider, "i-1", digest, [limits.CONTRACT_VERSION])
    await s.r.registry.assign_leases()
    epoch: int = await s.r.env.pool.fetchval(
        "SELECT epoch FROM flow_providers.subscriptions WHERE id = $1", sub
    )
    return epoch


def test_the_lease_holder_gets_the_connection_at_every_setup(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            await _prepare(s)
            sub = await _subscription(s, "stream_in")
            epoch = await _lease(s, sub)
            ref = sealing.lease_reference(sub, epoch, time.time())
            private, cert, request = _request(s, ref)
            answer = await s.refs.redeem_answer(cert, request)
            assert sealing.open_sealed(answer["sealed"], private, ref, PROVIDER) == {
                "password": PASSWORD
            }
            assert answer["connection"] == {"name": "c1", "config": CONFIG}
            # Every connection setup asks again: a lease reference is not spent.
            again = await s.refs.redeem_answer(cert, request)
            assert again["connection"]["name"] == "c1"
            # Another epoch, an old time, a foreign provider: nothing.
            _, cert, request = _request(s, sealing.lease_reference(sub, epoch + 1, time.time()))
            assert await _refused(s, cert, request) == "stale_lease"
            _, cert, request = _request(s, sealing.lease_reference(sub, epoch, time.time() - 60))
            assert await _refused(s, cert, request) == "expired"
            _, cert, request = _request(
                s, sealing.lease_reference(sub, epoch, time.time()), "other"
            )
            assert await _refused(s, cert, request) == "wrong_provider"
            # The lease ends (the instance is closed): nothing.
            await s.r.env.pool.execute("UPDATE flow_providers.instances SET closed = true")
            _, cert, request = _request(s, sealing.lease_reference(sub, epoch, time.time()))
            assert await _refused(s, cert, request) == "stale_lease"
            # A subscription without a connection has no lease reference.
            bare = await _subscription(s, "stream_in", connection=None)
            _, cert, request = _request(s, sealing.lease_reference(bare, 1, time.time()))
            assert await _refused(s, cert, request) == "unknown_or_spent"

    run(body())


def test_lease_reference_for_a_connection_without_secrets_gives_its_settings(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            await _prepare(s)
            s.connections["c2"] = type(s.connections["c1"])(
                "c2", f"{PROVIDER}@1", provider=PROVIDER, effect="send"
            )
            sub = await _subscription(s, "stream_in", connection="c2")
            epoch = await _lease(s, sub)
            ref = sealing.lease_reference(sub, epoch, time.time())
            private, cert, request = _request(s, ref)
            answer = await s.refs.redeem_answer(cert, request)
            assert sealing.open_sealed(answer["sealed"], private, ref, PROVIDER) == {}
            assert answer["connection"] == {"name": "c2", "config": {}}

    run(body())


class Rule:
    """The rule of ADR 0158 as the redemption asks it."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        self.asked: list[tuple[str, str | None, str | None]] = []

    async def verdict(self, connection: str, kind: str | None, subject: str | None) -> Verdict:
        self.asked.append((connection, kind, subject))
        return Verdict(self.reason, secrets=True)


def test_a_trigger_gets_credentials_only_while_shared_with_its_service_account(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """FLO-33-A2, PLT-53-A4 for triggers (ADR 0158): the lease and the poll
    of a subscription get credentials only while the connection is shared
    with the identity the subscribing workflow runs as; refused, nothing is
    sealed, the chain says why, and a poll gets no reference."""

    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            await _prepare(s)
            rule = Rule("connection_withdrawn")
            s.refs.use = rule

            async def subscriber(subscription: str) -> tuple[str | None, str | None]:
                return "service", "svc-flow-ben"

            s.refs.subscriber = subscriber
            sub = await _subscription(s, "stream_in")
            epoch = await _lease(s, sub)
            _, cert, request = _request(s, sealing.lease_reference(sub, epoch, time.time()))
            assert await _refused(s, cert, request) == "connection_withdrawn"
            assert rule.asked == [("c1", "service", "svc-flow-ben")]
            poll = await _subscription(s, "pull_in")
            [job] = [
                j for j in await s.r.registry.claim_poll(interval_s=0) if j.subscription == poll
            ]
            # The poll gets no reference at all.
            assert "secret_ref" not in await s.r.protocol._poll_connection(job)
            refused = await s.r.env.pool.fetch(
                "SELECT body FROM flow_gov.chain WHERE body::text LIKE '%secret.refused%'"
                " AND body::text LIKE '%connection_withdrawn%'"
            )
            assert len(refused) == 1
            rule.reason = ""
            _, cert, request = _request(s, sealing.lease_reference(sub, epoch, time.time()))
            assert (await s.refs.redeem_answer(cert, request))["connection"]["name"] == "c1"
            assert "secret_ref" in await s.r.protocol._poll_connection(job)

    run(body())


def test_poll_job_round_trips_its_connection() -> None:
    from papaia_flow_services.poller_service import _job  # noqa: PLC0415

    job = _job(
        {
            "subscription": "s",
            "provider": "p",
            "trigger": "t",
            "source": "urn:s",
            "epoch": 2,
            "connection": {"name": "c1", "config": CONFIG, "secret_ref": "r"},
        }
    )
    assert isinstance(job, PollJob)
    assert job.connection == {"name": "c1", "config": CONFIG, "secret_ref": "r"}


def test_lease_redemption_through_ingress_and_settings_in_action_calls(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    """The toolkit asks with its lease over the real relay; a step call
    carries the settings of its connection beside the reference."""

    async def body() -> None:
        async with setup(dsn, tmp_path, evaluator) as s:
            await _prepare(s)
            s.r.protocol.connection_config = _config
            key, cert, key_file = s.provider_key()
            http = httpx.AsyncClient(
                base_url=await _flow_side(s),
                verify=client_context(cert, key_file, s.r.ca.ca_file("service")),
                auth=sg.SigningAuth(private_key=s.signing_key),
            )
            s.r.clients.append(http)
            redeemer = SecretRedeemer(http, PROVIDER, key)
            seen: list[dict[str, Any]] = []

            async def send(data: Any, call: dict[str, Any]) -> dict[str, Any]:
                seen.append(dict(call["connection"].get("config") or {}))
                return {}

            url = await s.r.provider(
                PROVIDER,
                provider_app(_with_triggers(PROVIDER), actions={"send": send}, redeem=redeemer),
            )
            await s.r.registry.register(
                _with_triggers(PROVIDER),
                endpoint=url,
                signing_keys=(sg.public_key_text(s.signing_key),),
            )
            sub = await _subscription(s, "stream_in")
            epoch = await _lease(s, sub)
            got = await redeemer.connection(sub, epoch)
            assert got == {"name": "c1", "config": CONFIG, "secrets": {"password": PASSWORD}}
            run_id = await s.r.start(SEND)
            worker = await s.r.worker()
            assert await s.r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert seen == [CONFIG]

    run(body())
