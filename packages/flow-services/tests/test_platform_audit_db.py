"""The audit outbox of the platform on PostgreSQL (FLO-52, PLT-19; ADR 0132).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlparse, urlunparse

import asyncpg
import pytest
import test_api
from api_support import HELLO, api_rig, auth, reset_governance
from engine_support import Env, dsn, engine  # noqa: F401 - fixture
from papaia_kit.audit import validate_event

from papaia_flow_contract.roles import provision_role
from papaia_flow_engine import pool as engine_pool
from papaia_flow_services import governance as gov
from papaia_flow_services import platform_audit
from papaia_flow_services.api import PREFIX

ROLE = "flow_audit_writer_test"
PASSWORD = secrets.token_hex(12)  # throw-away role of the throw-away database


@pytest.fixture
def stack() -> Iterator[None]:
    platform_audit.configure({"PAPAIA_MODE": "suite"}, program="flow-control")
    try:
        yield
    finally:
        platform_audit.reset()


@asynccontextmanager
async def chain(dsn: str) -> AsyncIterator[Env]:  # noqa: F811
    async with engine(dsn) as env:
        await env.sql("DROP TABLE IF EXISTS public.audit_outbox, public.audit_outbox_state")
        await reset_governance(dsn)
        yield env


async def _append(con: Any, n: int = 1, actor: str = "P-anna") -> None:
    for i in range(n):
        await gov.append(
            con,
            "binding.created",
            object_kind="folder",
            object_id=f"/f{i}",
            actor=actor,
            detail={"role": "author", "environment": "dev"},
        )


async def _outbox(env: Env) -> list[dict[str, Any]]:
    rows = await env.pool.fetch("SELECT source_seq, body FROM audit_outbox ORDER BY source_seq")
    return [json.loads(r["body"]) | {"_key": r["source_seq"]} for r in rows]


def test_standalone_writes_no_outbox_row(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        platform_audit.configure({}, program="flow-control")
        try:
            async with chain(dsn) as env:
                await _append(env.pool, 2)
                assert await env.val("SELECT count(*) FROM flow_gov.chain") == 2  # noqa: PLR2004
                assert await _outbox(env) == []
        finally:
            platform_audit.reset()

    asyncio.run(body())


def test_every_entry_of_the_chain_gives_one_row_in_the_stack(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _append(env.pool, 3)
            rows = await _outbox(env)
            assert [r["_key"] for r in rows] == [1, 2, 3]
            assert [r["source_seq"] for r in rows] == [1, 2, 3]
            assert await env.val("SELECT count(*) FROM flow_gov.chain") == 3  # noqa: PLR2004
            for row in rows:
                del row["_key"]
                validate_event(row, stage="submission")
                assert row["writer"] == "papaia-flow/control"
                assert (row["event"], row["sub"]) == ("role_changed", "P-anna")
            # The detail of the chain stays in the chain.
            assert "author" not in json.dumps(rows)

    asyncio.run(body())


def test_entry_and_row_commit_or_roll_back_together(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _append(env.pool)
            with pytest.raises(RuntimeError, match="undo"):
                async with env.pool.acquire() as con, con.transaction():
                    await _append(con, 2)
                    raise RuntimeError("undo")
            assert await env.val("SELECT count(*) FROM flow_gov.chain") == 1
            assert [r["_key"] for r in await _outbox(env)] == [1]
            # The number of a rolled-back row is handed out again: no gap.
            async with env.pool.acquire() as con, con.transaction():
                await _append(con)
            assert [r["_key"] for r in await _outbox(env)] == [1, 2]

    asyncio.run(body())


def test_a_self_approval_reaches_the_row_as_its_flag(dsn: str, stack: None) -> None:  # noqa: F811
    """E-18, Ä-52 A4: the row of an approval by the author while four eyes
    are off carries ``selbstfreigabe: true``; no other detail leaves the chain."""

    async def body() -> None:
        async with chain(dsn) as env:
            for flag in (True, False):
                await gov.append(
                    env.pool,
                    "release.decided",
                    object_kind="workflow",
                    object_id="hello",
                    actor="P-anna",
                    detail={"slot": "reviewer", "selbstfreigabe": flag, "four_eyes": False},
                )
            flagged, plain = await _outbox(env)
            for row in (flagged, plain):
                del row["_key"]
                validate_event(row, stage="submission")
            assert flagged["detail"] == {"selbstfreigabe": True}
            assert "detail" not in plain

    asyncio.run(body())


def test_without_the_outbox_nothing_is_written(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await env.sql("DROP TABLE public.audit_outbox")
            with pytest.raises(platform_audit.OutboxError):
                await _append(env.pool)
            # No audit row, no effect: the entry of the chain is rolled back.
            assert await env.val("SELECT count(*) FROM flow_gov.chain") == 0

    asyncio.run(body())


def test_operator_actions_of_the_execution_layer_give_a_row(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            platform_audit.attach(env.layer)
            await env.layer.set_kill_switch("global", True, reason="drill", actor="P-dora")
            await env.layer.set_kill_switch("global", False, reason="over", actor="P-dora")
            rows = await _outbox(env)
            assert [r["event"] for r in rows] == ["emergency_stop_set", "emergency_stop_lifted"]
            assert {r["sub"] for r in rows} == {"P-dora"}
            # The reason is free text and stays in Flow's own table.
            assert "drill" not in json.dumps(rows)
            assert len(await env.layer.audit()) == 2  # noqa: PLR2004

    asyncio.run(body())


def _as_role(dsn: str) -> str:  # noqa: F811
    parts = urlparse(dsn)
    host = parts.netloc.rsplit("@", 1)[-1]
    return urlunparse(parts._replace(netloc=f"{ROLE}:{PASSWORD}@{host}"))


def test_a_writing_role_appends_and_can_do_nothing_else(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            async with env.pool.acquire() as owner:
                await provision_role(owner, ROLE, PASSWORD, gov.governance_grants)
            await _append(env.pool)
            con = await engine_pool.connect(_as_role(dsn))
            try:
                await _append(con, actor="P-ben")
                for statement in (
                    "SELECT * FROM audit_outbox",
                    "UPDATE audit_outbox SET body = '{}'",
                    "DELETE FROM audit_outbox",
                    "TRUNCATE audit_outbox",
                    "UPDATE audit_outbox_state SET id = 1",
                    "DELETE FROM audit_outbox_state",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await con.execute(statement)
            finally:
                await con.close()
            rows = await _outbox(env)
            assert [(r["_key"], r["sub"]) for r in rows] == [(1, "P-anna"), (2, "P-ben")]

    asyncio.run(body())


class _Ingest:
    """Stand-in of the ingest: stores once per ``source_seq``, may fail."""

    def __init__(self) -> None:
        self.stored: dict[int, dict[str, Any]] = {}
        self.fail = False
        self.calls = 0

    async def send(self, body: bytes) -> bytes:
        self.calls += 1
        if self.fail:
            raise platform_audit.IngestError("unreachable", "ConnectionRefusedError")
        acknowledged = []
        for line in body.decode("utf-8").splitlines():
            row = json.loads(line)
            self.stored.setdefault(row["source_seq"], row)
            acknowledged.append({"source_seq": row["source_seq"], "seq": row["source_seq"] + 100})
        return json.dumps({"acknowledged": acknowledged}).encode()


def test_delivery_keeps_rows_until_they_are_acknowledged(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with chain(dsn) as env:
            await _append(env.pool, 3)
            ingest = _Ingest()
            delivery = platform_audit.delivery(env.pool, ingest)
            ingest.fail = True
            failed = await delivery.deliver_once()
            assert (failed.ok, failed.error) == (False, "unreachable")
            assert len(await _outbox(env)) == 3  # noqa: PLR2004
            status = await delivery.status()
            assert status.depth == 3  # noqa: PLR2004
            assert status.oldest_time is not None
            ingest.fail = False
            done = await delivery.deliver_once()
            assert (done.sent, done.acknowledged) == (3, 3)
            assert sorted(ingest.stored) == [1, 2, 3]
            assert await _outbox(env) == []
            # The counter goes on after the purge.
            await _append(env.pool)
            assert [r["_key"] for r in await _outbox(env)] == [4]

    asyncio.run(body())


def test_reading_over_http_standalone_and_in_the_stack(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            await r.env.layer.cancel(run_id, actor="P-dana", reason="test")
            auditor, cem = auth("flow-auditor", sub="dana"), auth("flow-user", sub="cem")
            # Standalone: the audit role reads, everyone else gets 403 (FLO-52-A6).
            assert r.api.stack is False
            read = await r.http.get(f"{PREFIX}/audit", headers=auditor)
            assert read.status_code == 200, read.text  # noqa: PLR2004
            # The cancel and, older, the start of the run (FLO-52-A1).
            assert [row["actor"] for row in read.json()["audit"]] == ["P-dana", "P-u-1"]
            assert read.headers["cache-control"] == "no-store"
            of_run = await r.http.get(f"{PREFIX}/audit?run={run_id}", headers=auditor)
            assert [row["action"] for row in of_run.json()["audit"]] == ["cancel", "run.started"]
            assert (await r.http.get(f"{PREFIX}/audit?run=x", headers=auditor)).status_code == 400  # noqa: PLR2004
            assert (await r.http.get(f"{PREFIX}/audit", headers=cem)).status_code == 403  # noqa: PLR2004
            assert (await r.http.get(f"{PREFIX}/audit")).status_code == 401  # noqa: PLR2004
            logs = await r.http.get(f"{PREFIX}/runs/{run_id}/logs", headers=auth("flow-admin"))
            assert set(logs.json()) == {"journal", "audit"}
            # The stack: no route of Flow answers with an audit row, for anyone.
            r.api.stack = True
            for who in (auditor, cem, auth("flow-admin")):
                for path in ("/audit", f"/audit?run={run_id}"):
                    gone = await r.http.get(PREFIX + path, headers=who)
                    assert gone.status_code == 404, path  # noqa: PLR2004
                    assert gone.json()["class"] == "forbidden_or_not_found"
                    assert "P-dana" not in gone.text
            logs = await r.http.get(f"{PREFIX}/runs/{run_id}/logs", headers=auth("flow-admin"))
            assert logs.status_code == 200  # noqa: PLR2004
            assert set(logs.json()) == {"journal"}
            assert "P-dana" not in logs.text

    asyncio.run(body())


# -- FLO-52-A1: the actions of the criterion, one row each --------------------------------

CORRELATION = "0193e4a2-7c1d-7b3e-9f00-5a6b7c8d9e0f"


async def _create_draft(r: Any) -> Any:
    return "/workflows", {"definition": HELLO, "state": "draft"}


async def _change_draft(r: Any) -> Any:
    await r.apply(state="draft")
    return "/workflows", {"definition": HELLO.replace("1h", "2h"), "state": "draft"}


def _a1_setup(name: str) -> Any:
    async def setup(r: Any) -> Any:
        path, body, _effect = await test_api.SETUPS[name](r)
        return path, body

    return setup


# Action of FLO-52-A1: (setup, roles of the actor, version expected in the object).
A1: dict[str, tuple[Any, tuple[str, ...], bool]] = {
    "create_workflow": (_create_draft, ("flow-admin",), True),
    "change_workflow": (_change_draft, ("flow-admin",), True),
    "submit_release": (_a1_setup("submit_release"), ("flow-admin",), True),
    "approve_release": (_a1_setup("decide_release"), ("flow-reviewer",), True),
    "activate_release": (_a1_setup("activate_release"), ("flow-operator",), True),
    "share_workflow": (_a1_setup("create_share"), ("flow-admin",), True),
    "start_run": (_a1_setup("start_run"), ("flow-admin",), True),
    "decide_approval": (_a1_setup("decide_approval"), ("flow-user",), False),
    "set_kill_switch": (_a1_setup("set_switch"), ("flow-admin",), False),
}


@pytest.mark.parametrize("action", sorted(A1))
def test_each_action_of_flo52_a1_gives_exactly_one_row(
    dsn: str,  # noqa: F811
    stack: None,
    action: str,
) -> None:
    setup, roles, versioned = A1[action]
    scope = "flow:approval.decide" if action == "decide_approval" else None
    # A decision comes from a decision client of the bundle (FLO-30-A6).
    azp = "flow-console" if action == "decide_approval" else "papaia-studio"

    async def body() -> None:
        async with api_rig(dsn) as r:
            platform_audit.attach(r.env.layer)
            path, payload = await setup(r)
            await r.env.sql("DELETE FROM audit_outbox")
            headers = auth(*roles, key=f"a1-{action}", azp=azp, scope=scope)
            headers["X-Papaia-Correlation-Id"] = CORRELATION
            answer = await r.http.post(PREFIX + path, json=payload, headers=headers)
            assert answer.status_code in (200, 201), answer.text
            rows = await _outbox(r.env)
            assert len(rows) == 1, [row["operation"] for row in rows]
            row = rows[0]
            assert row["operation"] == platform_audit.FLO_52_A1[action]
            assert (row["sub"], row["identity_kind"]) == ("P-u-1", "person")
            assert (row["correlation_id"], row["azp"]) == (CORRELATION, azp)
            assert row["result"] == "allowed"
            assert row["time"]
            assert ("@" in row["object_ref"]["id"]) is versioned, row["object_ref"]
            validate_event({k: v for k, v in row.items() if k != "_key"})

    asyncio.run(body())


def test_a_refused_action_gives_one_denied_row(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            path, payload, _effect = await test_api.SETUPS["decide_approval"](r)
            await r.env.sql("DELETE FROM audit_outbox")
            # Ben is no assignee: flow-control refuses the vote.
            headers = auth(
                "flow-user",
                sub="ben",
                key="a1-ben",
                scope="flow:approval.decide",
                azp="flow-console",
            )
            answer = await r.http.post(PREFIX + path, json=payload, headers=headers)
            assert answer.status_code >= 400  # noqa: PLR2004
            rows = await _outbox(r.env)
            # flow-api refuses the vote before a command is sent (PLT-19-A2).
            assert [(row["operation"], row["result"]) for row in rows] == [
                ("api.decide_approval", "denied")
            ]
            assert (rows[0]["sub"], rows[0]["error_code"]) == ("P-ben", answer.json()["code"])
            assert "parameter_hash" not in json.dumps(rows)

    asyncio.run(body())


def test_a_run_keeps_the_correlation_id_of_its_start(dsn: str, stack: None) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            platform_audit.attach(r.env.layer)
            await r.apply()
            answer = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello"},
                headers=auth("flow-user", key="corr-1") | {"X-Papaia-Correlation-Id": "run-c-1"},
            )
            run_id = answer.json()["run_id"]
            assert (await r.env.layer.run(run_id)).correlation_id == "run-c-1"
            # A start without the header gets a new id of its own.
            view = await r.env.layer.run(await r.start())
            assert view.correlation_id is not None
            assert view.correlation_id != "run-c-1"

    asyncio.run(body())


def test_a_start_gives_one_platform_row_and_its_run_audit_row(dsn: str, stack: None) -> None:  # noqa: F811
    """The run audit records the start in every mode; in the stack the one
    platform row of the start stays the one of the start itself (FLO-52-A1:
    one row per action), and the audit route stays closed (ADR 0132)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            platform_audit.attach(r.env.layer)
            await r.apply()
            await r.env.sql("DELETE FROM audit_outbox")
            run_id = await r.start()
            rows = await _outbox(r.env)
            assert [row["operation"] for row in rows] == ["run.started"]
            assert rows[0]["object_ref"]["id"].startswith(f"{run_id}@")
            (started,) = await r.env.layer.audit(run_id)
            assert (started.action, started.actor) == ("run.started", "P-u-1")
            r.api.stack = True
            gone = await r.http.get(f"{PREFIX}/audit?run={run_id}", headers=auth("flow-admin"))
            assert gone.status_code == 404  # noqa: PLR2004
            assert gone.json()["class"] == "forbidden_or_not_found"

    asyncio.run(body())
