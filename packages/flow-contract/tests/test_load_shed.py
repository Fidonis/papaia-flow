"""Load shedding of flow-ingress (ADR 0110).

When the event queue is too deep or its oldest open event too old, a
delivery is answered with 429 and ``Retry-After`` before signature check,
replay lock and transaction touch the database. The queue is a stand-in
here: a sample function that returns depth and age.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from contract_support import contract, event
from engine_support import dsn, run  # noqa: F401 - fixture
from starlette.types import Receive, Scope, Send

from papaia_flow_contract.app import PREFIX, Security, SignedDelivery, create_secured_app
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.load_shed import LoadGate, LoadShed, QueueSample, Thresholds, pg_sample
from papaia_flow_contract.metrics import Registry
from papaia_flow_contract.tls import RequirePeer, Revocations


class Queue:
    """Stand-in of the event queue; counts how often it was sampled."""

    def __init__(self, depth: int = 0, age_s: float = 0.0) -> None:
        self.sample = QueueSample(depth, age_s)
        self.reads = 0
        self.fail = False

    async def __call__(self) -> QueueSample:
        self.reads += 1
        if self.fail:
            raise OSError("database gone")
        return self.sample


class Inner:
    """Stand-in of the secured app behind the gate: every call would load the database."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.calls += 1
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _post(app: Any, path: str = PREFIX + "/events") -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://flow") as http:
            return await http.post(path, json={"events": []})

    return asyncio.run(go())


def _setup(
    queue: Queue, clock: Clock | None = None, registry: Registry | None = None
) -> tuple[LoadShed, Inner]:
    inner = Inner()
    gate = LoadGate(
        queue,
        Thresholds(max_depth=1000, max_age_s=30.0, retry_after_s=7),
        clock=clock or Clock(),
    )
    return LoadShed(inner, gate, registry=registry), inner


def test_below_the_thresholds_deliveries_pass() -> None:
    app, inner = _setup(Queue(depth=999, age_s=29.0))
    assert _post(app).status_code == 200
    assert inner.calls == 1


@pytest.mark.parametrize(
    ("queue", "reason"),
    [(Queue(depth=1001), "queue_depth"), (Queue(depth=5, age_s=31.0), "queue_age")],
)
def test_a_full_or_old_queue_answers_429_without_the_database(queue: Queue, reason: str) -> None:
    registry = Registry()
    app, inner = _setup(queue, registry=registry)
    r = _post(app)
    assert r.status_code == 429
    assert r.headers["retry-after"] == "7"
    assert r.json() == {"reason": reason}
    assert inner.calls == 0
    assert f'reason="{reason}"' in asyncio.run(registry.render())


def test_only_deliveries_are_shed() -> None:
    app, inner = _setup(Queue(depth=10**9))
    # Heartbeats, results of actions and callbacks lower the load or keep leases.
    for path in ("/sessions", "/actions/1/result", "/callbacks/1", "/secret-redemptions"):
        assert _post(app, PREFIX + path).status_code == 200, path
    assert inner.calls == 4  # noqa: PLR2004


def test_the_queue_is_sampled_at_most_once_per_interval() -> None:
    clock = Clock()
    queue = Queue(depth=1)
    app, _ = _setup(queue, clock)
    for _ in range(5):
        _post(app)
    assert queue.reads == 1
    clock.now += 1.5
    _post(app)
    assert queue.reads == 2  # noqa: PLR2004


def test_a_failed_sample_does_not_shed() -> None:
    queue = Queue(depth=10**9)
    queue.fail = True
    app, inner = _setup(queue)
    # The delivery itself then meets the database and its own limits.
    assert _post(app).status_code == 200
    assert inner.calls == 1


def test_thresholds_come_from_the_environment() -> None:
    assert Thresholds.from_env({}) == Thresholds()
    found = Thresholds.from_env(
        {
            "FLOW_INGRESS_MAX_QUEUE_DEPTH": "2000",
            "FLOW_INGRESS_MAX_QUEUE_AGE_S": "45",
            "FLOW_INGRESS_RETRY_AFTER_S": "3",
        }
    )
    assert found == Thresholds(max_depth=2000, max_age_s=45.0, retry_after_s=3)
    for bad in (
        {"FLOW_INGRESS_MAX_QUEUE_DEPTH": "0"},
        {"FLOW_INGRESS_MAX_QUEUE_AGE_S": "-1"},
        {"FLOW_INGRESS_RETRY_AFTER_S": "61"},
        {"FLOW_INGRESS_MAX_QUEUE_DEPTH": "many"},
    ):
        with pytest.raises(ValueError, match="FLOW_INGRESS_"):
            Thresholds.from_env(bad)


def test_pg_sample_reads_depth_and_age_of_open_events(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with contract(dsn) as c:
            assert await pg_sample(c.env.pool)() == QueueSample(0, 0.0)
            await c.bind()
            inst, epoch = await c.leased()
            await c.ingress.deliver(inst, "s1", epoch, [event(1), event(2)])
            await c.sql(
                "UPDATE flow_providers.events SET received_at = clock_timestamp()"
                " - interval '90 seconds' WHERE event_id = '1'"
            )
            found = await pg_sample(c.env.pool)()
            assert found.depth == 2  # noqa: PLR2004
            assert 89.0 < found.age_s < 120.0  # noqa: PLR2004

    run(body())


def test_secured_app_sheds_after_the_peer_check_and_before_the_signature() -> None:
    gate = LoadGate(Queue(), Thresholds())
    secured = create_secured_app(PgIngress(None, b"k" * 32), Security(Revocations(None)), gate=gate)
    assert isinstance(secured, RequirePeer)
    assert isinstance(secured.app, LoadShed)
    assert isinstance(secured.app.app, SignedDelivery)
    plain = create_secured_app(PgIngress(None, b"k" * 32), Security(Revocations(None)))
    assert isinstance(plain, RequirePeer)
    assert isinstance(plain.app, SignedDelivery)
