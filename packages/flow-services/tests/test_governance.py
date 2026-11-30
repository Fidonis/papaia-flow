"""Governance chain, anchors and export on PostgreSQL (SE-60, P-25, OP-73; T-13)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from api_support import api_rig, auth, reset_governance
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import Env, dsn, engine, event_identity, run  # noqa: F401 - fixture

from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.consumer import Consumer
from papaia_flow_services import governance as gov
from papaia_flow_services import siem
from papaia_flow_services.api import PREFIX
from papaia_flow_services.control import ControlLoops

PSEUDONYMS = gov.Pseudonyms(b"k" * 32)


def _w(*roles: str) -> dict[str, str]:
    return auth(*roles, key=str(uuid.uuid4()))


@asynccontextmanager
async def chain(dsn: str) -> AsyncIterator[Env]:  # noqa: F811
    async with engine(dsn) as env:
        await reset_governance(dsn)
        yield env


async def _fill(env: Env, n: int, actor: str = "anna.author") -> None:
    for i in range(n):
        await gov.append(
            env.pool,
            "binding.created",
            object_kind="folder",
            object_id=f"/f{i}",
            actor=actor,
            detail={"role": "author", "environment": "dev"},
        )


def test_entries_form_a_verifiable_chain(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 3)
            entries, _ = await gov.load(env.pool)
            assert [e.seq for e in entries] == [1, 2, 3]
            assert entries[0].prev_hash == gov.GENESIS
            assert entries[1].prev_hash == entries[0].hash
            first = json.loads(entries[0].body)
            assert (first["action"], first["object"], first["actor"]) == (
                "binding.created",
                "/f0",
                "anna.author",
            )
            assert gov.verify(entries) == []

    run(body())


def test_chain_is_append_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _fill(env, 1)
            for stmt in (
                "UPDATE flow_gov.chain SET body = 'x'",
                "DELETE FROM flow_gov.chain",
                "TRUNCATE flow_gov.chain",
            ):
                with pytest.raises(asyncpg.PostgresError, match="append-only"):
                    await env.pool.execute(stmt)

    run(body())


def test_detail_takes_only_short_scalars_and_action_is_checked(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            with pytest.raises(ValueError, match="short scalar"):
                await gov.append(
                    env.pool,
                    "workflow.activated",
                    object_kind="workflow",
                    object_id="w",
                    actor="a",
                    detail={"input": {"text": "payload"}},
                )
            with pytest.raises(ValueError, match="short scalar"):
                await gov.append(
                    env.pool,
                    "workflow.activated",
                    object_kind="workflow",
                    object_id="w",
                    actor="a",
                    detail={"note": "x" * 500},
                )
            with pytest.raises(ValueError, match="invalid governance action"):
                await gov.append(env.pool, "DROP", object_kind="x", object_id="x", actor="a")
            # The function refuses a bad action also when called directly.
            with pytest.raises(asyncpg.InvalidParameterValueError):
                await env.pool.fetchval("SELECT flow_gov.append('bad', 'x', 'x', 'a', '{}'::jsonb)")

    run(body())


def test_concurrent_appends_keep_one_chain(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await asyncio.gather(*(_fill(env, 5, actor=f"u{i}") for i in range(4)))
            entries, _ = await gov.load(env.pool)
            assert len(entries) == 20
            assert gov.verify(entries) == []

    run(body())


def test_anchor_signs_the_head_only_when_it_moved(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            key = Ed25519PrivateKey.generate()
            anchorer = gov.Anchorer(env.pool, key)
            assert await anchorer.anchor() is None  # empty chain
            await _fill(env, 2)
            assert await anchorer.anchor() == 2
            assert await anchorer.anchor() is None  # head did not move
            await _fill(env, 1)
            assert await anchorer.anchor() == 3
            entries, anchors = await gov.load(env.pool)
            assert [a.seq for a in anchors] == [2, 3]
            assert gov.verify(entries, anchors, key.public_key()) == []
            other = Ed25519PrivateKey.generate().public_key()
            assert {f.kind for f in gov.verify(entries, anchors, other)} == {"anchor_signature"}

    run(body())


def test_export_is_continuous_and_pseudonymous(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            path = tmp_path / "siem.jsonl"
            exporter = gov.Exporter(env.pool, path, PSEUDONYMS, batch=2)
            await _fill(env, 3, actor="anna.author")
            await gov.append(
                env.pool,
                "provider.registered",
                object_kind="provider",
                object_id="files",
                actor="service/control",
            )
            assert await exporter.export() == 4
            assert await exporter.export() == 0
            await _fill(env, 1)
            assert await exporter.export() == 1
            lines = gov.read_export(path)
            assert [line["seq"] for line in lines] == [1, 2, 3, 4, 5]
            text = path.read_text("utf-8")
            assert "anna.author" not in text
            assert lines[0]["entry"]["actor"] == PSEUDONYMS.of("anna.author")
            assert lines[3]["entry"]["actor"] == "service/control"
            entries, _ = await gov.load(env.pool)
            assert gov.verify(entries, exported=lines) == []

    run(body())


def test_tampered_entry_between_two_anchors_is_detected(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    # T-13: a database administrator rewrites entry 3 between the anchors at 2
    # and 5. Changing only the body breaks the chain; recomputing every later
    # hash keeps the chain consistent in itself, but the signed anchor and the
    # copy in the SIEM export no longer match.
    async def body() -> None:
        async with chain(dsn) as env:
            key = Ed25519PrivateKey.generate()
            anchorer = gov.Anchorer(env.pool, key)
            path = tmp_path / "siem.jsonl"
            exporter = gov.Exporter(env.pool, path, PSEUDONYMS)
            await _fill(env, 2)
            await anchorer.anchor()
            await _fill(env, 3)
            await anchorer.anchor()
            await exporter.export()

            async with env.pool.acquire() as con:
                await con.execute("ALTER TABLE flow_gov.chain DISABLE TRIGGER chain_append_only")
                forged = await con.fetchval("SELECT body FROM flow_gov.chain WHERE seq = 3")
                forged = forged.replace("anna.author", "someone.else")
                await con.execute("UPDATE flow_gov.chain SET body = $1 WHERE seq = 3", forged)
            entries, anchors = await gov.load(env.pool)
            exported = gov.read_export(path)
            kinds = {
                (f.seq, f.kind) for f in gov.verify(entries, anchors, key.public_key(), exported)
            }
            assert (3, "hash") in kinds

            # The administrator now recomputes the chain from entry 3 on.
            async with env.pool.acquire() as con:
                prev = bytes(await con.fetchval("SELECT hash FROM flow_gov.chain WHERE seq = 2"))
                for row in await con.fetch(
                    "SELECT seq, body FROM flow_gov.chain WHERE seq >= 3 ORDER BY seq"
                ):
                    new = gov.entry_hash(prev, row["body"])
                    await con.execute(
                        "UPDATE flow_gov.chain SET prev_hash = $2, hash = $3 WHERE seq = $1",
                        row["seq"],
                        prev,
                        new,
                    )
                    prev = new
            entries, anchors = await gov.load(env.pool)
            assert gov.verify(entries) == []  # consistent in itself
            kinds = {
                (f.seq, f.kind) for f in gov.verify(entries, anchors, key.public_key(), exported)
            }
            assert (5, "anchor_hash") in kinds
            assert {(3, "export_hash"), (4, "export_hash"), (5, "export_hash")} <= kinds

    run(body())


def test_delegation_and_hand_over_persons_are_pseudonymised() -> None:
    body = json.dumps(
        {
            "actor": "p-admin",
            "detail": {"delegator": "p-yvonne", "subject": "p-xaver", "from": "p-a",
                       "deputy_for": "p-b", "run": 7},
        }
    )  # fmt: skip
    entry = gov.pseudonymised(body, PSEUDONYMS)
    detail = entry["detail"]
    assert detail["delegator"] == PSEUDONYMS.of("p-yvonne")
    assert detail["subject"] == PSEUDONYMS.of("p-xaver")
    assert detail["from"] == PSEUDONYMS.of("p-a")
    assert detail["deputy_for"] == PSEUDONYMS.of("p-b")
    assert detail["run"] == 7  # noqa: PLR2004


def test_pseudonyms_need_a_long_key() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        gov.Pseudonyms(b"short")
    assert PSEUDONYMS.of("anna") == PSEUDONYMS.of("anna") != PSEUDONYMS.of("bert")
    assert gov.Pseudonyms(b"x" * 32).of("anna") != PSEUDONYMS.of("anna")


def _chain_actions(entries: list[gov.Entry]) -> list[tuple[str, str, str]]:
    out = []
    for e in entries:
        body = json.loads(e.body)
        out.append((body["action"], body["object"], str(body["detail"].get("phase", ""))))
    return out


def test_changes_over_the_api_are_chained_without_payloads(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    # SE-60 coverage of the M2 surface; T-55 part: a marker in the run input is
    # neither in the chain nor in the export.
    marker = "MARKER-7f3a9c"

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(state="draft")
            await r.apply()
            run_id = await r.start()
            started = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello", "input": {"text": marker}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert started.status_code in {201, 400, 409}, started.text
            await r.http.post(
                PREFIX + "/access/folders", json={"path": "/team"}, headers=_w("flow-admin")
            )
            await r.http.post(
                PREFIX + "/access/simulate",
                json={"subject": {"person_id": "P-x", "roles": []}, "target": {"folder": "/"}},
                headers=auth("flow-auditor"),
            )
            on = {"scope": "folder:/demo", "on": True, "reason": "incident"}
            await r.http.post(PREFIX + "/switches", json=on, headers=_w("flow-operator"))
            bad = {"scope": "workflow:nope", "on": True, "reason": "x"}
            await r.http.post(PREFIX + "/switches", json=bad, headers=_w("flow-operator"))
            assert run_id

            entries, _ = await gov.load(r.env.pool)
            got = _chain_actions(entries)
            assert gov.verify(entries) == []
            # The rig's root bindings come first.
            assert got[0] == ("binding.bootstrapped", "/", "")
            assert ("workflow.draft_saved", "hello", "") in got
            assert ("workflow.activated", "hello", "") in got
            assert ("folder.created", "/team", "") in got
            assert ("access.simulated", "/", "") in got
            switch = [g for g in got if g[0] == "kill_switch.set"]
            assert [g[2] for g in switch] == ["requested", "done"]
            # Starting runs is not a governance change (the run audit has it).
            assert not any(g[0].startswith("run.") for g in got)

            path = tmp_path / "siem.jsonl"
            await gov.Exporter(r.env.pool, path, PSEUDONYMS).export()
            exported = path.read_text("utf-8")
            assert marker not in exported
            assert all(marker not in e.body for e in entries)
            # Persons appear pseudonymised in the export.
            assert "P-adm" not in exported

    run(body())


def test_control_loop_exports_then_anchors(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    class Sink:
        kind = "https"
        events: list[dict[str, Any]] = []

        async def send(self, events: list[dict[str, Any]]) -> None:
            self.events.extend(events)

        async def close(self) -> None:
            return None

    sink = Sink()

    async def body() -> None:
        async with api_rig(dsn) as r:
            await reset_governance(dsn)  # an empty chain, as at a first start
            key = Ed25519PrivateKey.generate()
            path = tmp_path / "siem.jsonl"
            loops = ControlLoops(
                r.env.layer,
                r.registry,
                PgActions(r.env.pool),
                Consumer(r.env.pool, r.env.layer, identify=event_identity),
                exporter=gov.Exporter(r.env.pool, path, PSEUDONYMS),
                anchorer=gov.Anchorer(r.env.pool, key),
                export_every_s=0.0,
                siem=siem.SiemExporter(r.env.pool, [sink], PSEUDONYMS),
            )
            first = await loops.tick()
            assert (first["exported"], first["anchored"], first["siem"]) == (0, 0, 0)
            # The first entry after an empty head is anchored at once.
            await r.apply()
            second = await loops.tick()
            entries, anchors = await gov.load(r.env.pool)
            assert second["exported"] == len(entries) > 0
            # OP-73: the SIEM sinks get the same entries (ADR 0082).
            assert second["siem"] == len(entries)
            assert [e.seq for e in entries] == [e["seq"] for e in sink.events]
            assert second["anchored"] == 1
            assert anchors[-1].seq == entries[-1].seq
            # Then at most one anchor per interval; the export goes on.
            await r.apply(state="draft")
            third = await loops.tick()
            assert third["exported"] == 1
            assert third["anchored"] == 0
            entries, anchors = await gov.load(r.env.pool)
            assert gov.verify(entries, anchors, key.public_key(), gov.read_export(path)) == []

    run(body())
