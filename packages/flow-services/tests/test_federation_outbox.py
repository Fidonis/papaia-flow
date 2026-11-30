"""Signed outbox of the federated governance events on PostgreSQL (ADR 0085):
filled from the chain and its anchors, delivered at least once with
idempotent ids, verifiable offline."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

import asyncpg
import pytest
from api_support import api_rig, reset_governance
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import Env, dsn, engine, event_identity, run  # noqa: F401 - fixture

from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.consumer import Consumer
from papaia_flow_services import federation as fed
from papaia_flow_services import governance as gov
from papaia_flow_services.control import ControlLoops

KEY = Ed25519PrivateKey.generate()
KEYS = {gov.key_id(KEY.public_key()): KEY.public_key()}
PSEUDONYMS = gov.Pseudonyms(b"k" * 32)
SIGNER = fed.Signer(fed.Source("flow", "inst-a"), KEY, PSEUDONYMS)
SRC = ("flow", "inst-a")


@asynccontextmanager
async def chain(dsn: str) -> AsyncIterator[Env]:  # noqa: F811
    async with engine(dsn) as env:
        await reset_governance(dsn)
        yield env


async def _fill(env: Env, n: int, start: int = 0) -> None:
    for i in range(start, start + n):
        await gov.append(
            env.pool,
            "binding.created",
            object_kind="folder",
            object_id=f"/f{i}",
            actor="anna.author",
            detail={"subject": "bob", "role": "author"},
        )


class Flaky:
    """A sink that fails ``failures`` times, then keeps what it gets."""

    def __init__(self, failures: int = 0) -> None:
        self.failures = failures
        self.batches: list[tuple[int, int, list[str]]] = []

    async def send(self, first: int, last: int, lines: Sequence[str]) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("receiver away")
        self.batches.append((first, last, list(lines)))

    @property
    def lines(self) -> list[str]:
        return [x for _, _, b in self.batches for x in b]


def test_outbox_has_entries_before_the_anchor_that_covers_them(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 3)
            await gov.Anchorer(env.pool, KEY).anchor()
            await _fill(env, 1, start=3)
            sink = Flaky()
            box = fed.Outbox(env.pool, SIGNER, sink)
            assert await box.fill() == 5
            assert await box.deliver() == 5
            ids = [json.loads(x)["event"]["id"] for x in sink.lines]
            assert ids == [
                "flow:inst-a:entry:1",
                "flow:inst-a:entry:2",
                "flow:inst-a:entry:3",
                "flow:inst-a:entry:4",
                "flow:inst-a:anchor:3",
            ]
            findings, heads = fed.verify_events(sink.lines, KEYS)
            assert findings == []
            entries, _ = await gov.load(env.pool)
            assert heads[SRC] == fed.Head(4, entries[3].hash.hex(), 3)
            assert "anna.author" not in "".join(sink.lines)

    run(body())


def test_filling_again_adds_nothing(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 2)
            box = fed.Outbox(env.pool, SIGNER, Flaky())
            assert await box.fill() == 2
            assert await box.fill() == 0
            # A lost position (crash before its update) builds the same events again.
            await env.pool.execute("UPDATE flow_gov.outbox_position SET entry_seq = 0")
            assert await box.fill() == 0
            assert await env.pool.fetchval("SELECT count(*) FROM flow_gov.outbox") == 2

    run(body())


def test_failed_delivery_is_repeated_with_the_same_ids(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 2)
            sink = Flaky(failures=1)
            box = fed.Outbox(env.pool, SIGNER, sink, batch=10)
            await box.fill()
            assert await box.deliver(now=0.0) == 0
            pos = await env.pool.fetchrow("SELECT * FROM flow_gov.outbox_position")
            assert (pos["delivered_pos"], pos["attempts"], pos["last_error"]) == (
                0,
                1,
                "ConnectionError",
            )
            # Waits before the next try.
            assert await box.deliver(now=1.0) == 0
            assert await box.deliver(now=1000.0) == 2
            assert await env.pool.fetchval("SELECT attempts FROM flow_gov.outbox_position") == 0
            # The receiver got the batch once; a second, identical delivery is no finding.
            findings, heads = fed.verify_events(sink.lines + sink.lines, KEYS)
            assert findings == []
            assert heads[SRC].seq == 2

    run(body())


def test_delivery_without_a_confirmation_is_sent_again(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 2)
            sink = Flaky()
            box = fed.Outbox(env.pool, SIGNER, sink)
            await box.fill()
            await box.deliver()
            # A crash after the send and before the position moved.
            await env.pool.execute("UPDATE flow_gov.outbox_position SET delivered_pos = 0")
            await _fill(env, 1, start=2)
            await box.fill()
            assert await box.deliver() == 3
            findings, heads = fed.verify_events(sink.lines, KEYS)
            assert findings == []
            assert heads[SRC].seq == 3

    run(body())


def test_events_in_the_outbox_are_not_changed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 1)
            await fed.Outbox(env.pool, SIGNER).fill()
            with pytest.raises(asyncpg.PostgresError, match="not changed"):
                await env.pool.execute("UPDATE flow_gov.outbox SET line = 'x'")

    run(body())


def test_prune_keeps_what_was_not_delivered(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 3)
            box = fed.Outbox(env.pool, SIGNER, Flaky(), batch=2)
            await box.fill()
            await env.pool.execute("UPDATE flow_gov.outbox_position SET delivered_pos = 2")
            assert await box.prune(keep_days=0) == 2
            assert await env.pool.fetchval("SELECT count(*) FROM flow_gov.outbox") == 1

    run(body())


def test_a_rewritten_chain_contradicts_the_delivered_events(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 2)
            sink = Flaky()
            box = fed.Outbox(env.pool, SIGNER, sink)
            await box.fill()
            await box.deliver()
            # A database administrator rewrites entry 2 with valid hashes and
            # rebuilds the outbox: the receiver sees the conflict.
            entries, _ = await gov.load(env.pool)
            forged_body = entries[1].body.replace("/f1", "/other")
            forged = gov.Entry(
                2, forged_body, entries[0].hash, gov.entry_hash(entries[0].hash, forged_body)
            )
            again = fed.line(SIGNER.entry(forged))
            findings, _ = fed.verify_events([*sink.lines, again], KEYS)
            assert [f.kind for f in findings] == ["conflict"]

    run(body())


def test_control_round_fills_and_delivers(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await reset_governance(dsn)
            await _fill(r.env, 2)
            out = tmp_path / "events"
            out.mkdir()
            box = fed.outbox_from(
                {"FLOW_FEDERATION_DIR": str(out), "FLOW_INSTALLATION_ID": "inst-a"},
                r.env.pool,
                KEY,
                PSEUDONYMS,
            )
            assert box is not None
            loops = ControlLoops(
                r.env.layer,
                r.registry,
                PgActions(r.env.pool),
                Consumer(r.env.pool, r.env.layer, identify=event_identity),
                exporter=gov.Exporter(r.env.pool, tmp_path / "siem.jsonl", PSEUDONYMS),
                anchorer=gov.Anchorer(r.env.pool, KEY),
                outbox=box,
            )
            moved = await loops.tick()
            assert (moved["outboxed"], moved["delivered"]) == (3, 3)
            findings, heads = fed.verify_events(fed.read_directory(out), KEYS)
            assert findings == []
            assert heads[SRC].anchored_seq == 2

    run(body())


def test_federation_needs_an_installation_name() -> None:
    with pytest.raises(ValueError, match="FLOW_INSTALLATION_ID"):
        fed.outbox_from({"FLOW_FEDERATION_DIR": "/x"}, None, KEY, PSEUDONYMS)
    assert fed.outbox_from({}, None, KEY, PSEUDONYMS) is None
