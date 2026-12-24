"""The delegations flow.run of a person over the module API of the personal
area (ME-14-A2/A5, PLT-58-A4/A7, FLO-41-A4; ADR 0137, ADR 0139).

Needs ``FLOW_TEST_DSN`` (``make test-db``). A person lists and revokes only
their own delegations, without a fresh sign-in; a revocation ends the sealed
material, ends the offline session at the IdP and halts the person's runs
with ``identity_revoked``.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import as_person, dsn, plan, run  # noqa: F401 - fixture
from test_run_delegation_db import OFFLINE, SEALER, Idp, _reset

from papaia_flow_engine.interface import StepPlan
from papaia_flow_services import me_delegations, platform_audit
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.run_delegation import (
    Delegation,
    DelegationError,
    Limits,
    RunDelegations,
)

ANNA = "P-anna"
BEN = "P-ben"
MINE = PREFIX + "/me/delegations"
CORRELATION = "c0a8-4e2f-91"


@pytest.fixture
def stack() -> Iterator[None]:
    """In the stack every entry of the chain is one row of the platform audit."""
    platform_audit.configure({"PAPAIA_MODE": "suite"}, program="flow-control")
    try:
        yield
    finally:
        platform_audit.reset()


@asynccontextmanager
async def rig(url: str) -> AsyncIterator[tuple[ApiRig, RunDelegations, Idp]]:
    async with api_rig(url) as r:
        await _reset(url)
        control = r.api.control
        assert isinstance(control, LocalControl)
        idp = Idp()
        control.delegations = RunDelegations(r.env.pool, SEALER, Limits())
        control.delegation_renewer = idp
        yield r, control.delegations, idp


async def _grant(store: RunDelegations, person: str = ANNA, material: str = OFFLINE) -> Delegation:
    return await store.grant(person, material, auth_time=time.time() - 30)


def _as(sub: str, **kw: Any) -> dict[str, str]:
    return auth("flow-user", sub=sub, groups=(), **kw)


async def _revoke(r: ApiRig, path: str, sub: str = "anna", key: str | None = None) -> Any:
    headers = _as(sub, key=key or str(uuid.uuid4())) | {"X-Papaia-Correlation-Id": CORRELATION}
    return await r.http.delete(path, headers=headers)


async def _waiting_run(r: ApiRig, person: str = ANNA) -> int:
    steps = (StepPlan("read", wait="timer", wait_seconds=600), StepPlan("write"))
    run_id: int = await r.env.layer.enqueue(plan(*steps))
    await as_person(r.env.pool, run_id, person)
    await r.env.layer.claim("w", 1)
    return run_id


def test_the_routes_of_the_delegations_are_described() -> None:
    described = {(op.method, op.path): op for op in OPERATIONS}
    for method, path in (
        ("GET", "/me/delegations"),
        ("GET", "/me/delegations/{delegation_id}"),
        ("DELETE", "/me/delegations/{delegation_id}"),
        ("DELETE", "/me/delegations/{delegation_id}/{purpose}"),
        ("GET", "/me/owner-workflows"),
    ):
        assert (method, path) in described, (method, path)
        assert described[(method, path)].no_store
    # A revocation is a write: it needs an Idempotency-Key, never a body.
    assert described[("DELETE", "/me/delegations/{delegation_id}")].writes
    assert described[("DELETE", "/me/delegations/{delegation_id}/{purpose}")].writes
    reads = {"me_delegations", "me_delegation"}
    assert reads == me_delegations.UNSTORED


def test_a_person_lists_and_revokes_their_own_delegation_without_a_fresh_sign_in(
    dsn: str,  # noqa: F811
    stack: None,
) -> None:
    async def body() -> None:
        async with rig(dsn) as (r, store, idp):
            mine = await _grant(store)
            listed = await r.http.get(MINE, headers=_as("anna"))
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            assert listed.headers["cache-control"] == "no-store"
            (row,) = listed.json()["delegations"]
            assert row["id"] == str(mine.delegation_id)
            assert (row["module"], row["purposes"], row["state"]) == (
                "flow",
                ["flow.run"],
                "active",
            )
            assert row["granted_at"] and row["expires_at"] and row["max_expires_at"]
            # Never material, never the client.
            assert OFFLINE not in listed.text and "client_id" not in row
            one = await r.http.get(f"{MINE}/{mine.delegation_id}", headers=_as("anna"))
            assert (one.status_code, one.json()["id"]) == (200, row["id"])

            await r.env.pool.execute("DELETE FROM audit_outbox")
            key = str(uuid.uuid4())
            # The token is an hour old: revoking needs no fresh sign-in (ME-14-A5).
            ended = await _revoke(r, f"{MINE}/{mine.delegation_id}", key=key)
            assert ended.status_code == 200, ended.text  # noqa: PLR2004
            assert ended.headers["cache-control"] == "no-store"
            answer = ended.json()
            assert answer["operation_id"].startswith("op-")
            assert (answer["delegation"]["state"], answer["delegation"]["reason"]) == (
                "revoked",
                "person",
            )
            assert idp.revoked == [OFFLINE]  # RFC 7009 at the IdP
            assert await store.active(ANNA) is None
            # One audit row per revocation, with the correlation id of the request.
            bodies = await r.env.val("SELECT array_agg(body ORDER BY source_seq) FROM audit_outbox")
            rows = [json.loads(b) for b in bodies]
            revoked = [x for x in rows if x["event"] == "delegation_revoked"]
            assert len(revoked) == 1, rows
            assert revoked[0]["correlation_id"] == CORRELATION
            assert revoked[0]["object_ref"]["id"] == str(mine.delegation_id)
            assert OFFLINE not in json.dumps(rows)
            # A repeat of the key answers the first answer and writes nothing.
            again = await _revoke(r, f"{MINE}/{mine.delegation_id}", key=key)
            assert again.json() == answer
            assert again.headers.get("idempotency-replayed") == "true"
            count = await r.env.val(
                "SELECT count(*) FROM audit_outbox"
                " WHERE body::jsonb->>'event' = 'delegation_revoked'"
            )
            assert count == 1
            listed = await r.http.get(MINE, headers=_as("anna"))
            assert [d["state"] for d in listed.json()["delegations"]] == ["revoked"]

    run(body())


def test_the_form_per_purpose_revokes_flow_run_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, _idp):
            mine = await _grant(store)
            other = await _revoke(r, f"{MINE}/{mine.delegation_id}/assist.tools")
            assert (other.status_code, other.json()["code"]) == (404, "unknown_item")
            assert await store.active(ANNA) is not None
            ended = await _revoke(r, f"{MINE}/{mine.delegation_id}/flow.run")
            assert ended.status_code == 200, ended.text  # noqa: PLR2004
            assert ended.json()["delegation"]["state"] == "revoked"
            assert await store.active(ANNA) is None

    run(body())


def test_a_person_never_reads_or_revokes_another_persons_delegation(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn) as (r, store, idp):
            theirs = await _grant(store, BEN, "offline-material-of-ben")
            await _grant(store)
            listed = await r.http.get(MINE, headers=_as("anna"))
            assert str(theirs.delegation_id) not in listed.text
            for path in (f"{MINE}/{theirs.delegation_id}", f"{MINE}/not-a-delegation"):
                read = await r.http.get(path, headers=_as("anna"))
                assert (read.status_code, read.json()["code"]) == (404, "unknown_item"), read.text
                ended = await _revoke(r, path)
                assert (ended.status_code, ended.json()["code"]) == (404, "unknown_item")
            assert await store.active(BEN) is not None
            assert idp.revoked == []
            # A service identity has no delegations of its own here.
            service = await r.http.get(MINE, headers=auth("flow-user", sub="svc", person=""))
            assert (service.status_code, service.json()["code"]) == (403, "forbidden")
            anonymous = await r.http.get(MINE)
            assert (anonymous.status_code, anonymous.json()["code"]) == (401, "unauthorized")
            # Every write carries an Idempotency-Key (contract v2).
            keyless = await r.http.delete(f"{MINE}/{theirs.delegation_id}", headers=_as("anna"))
            assert (keyless.status_code, keyless.json()["code"]) == (400, "malformed_request")
            # A revocation takes no fields.
            fields = await r.http.request(
                "DELETE",
                f"{MINE}/{theirs.delegation_id}",
                json={"owner": BEN},
                headers=_as("anna", key=str(uuid.uuid4())),
            )
            assert (fields.status_code, fields.json()["code"]) == (400, "malformed_request")
            assert await store.active(BEN) is not None

    run(body())


def test_a_waiting_run_is_held_after_the_person_revoked(dsn: str) -> None:  # noqa: F811
    """PLT-58-A4: after the revocation the run halts with identity_revoked
    and no step reaches the target under the person's name."""

    async def body() -> None:
        async with rig(dsn) as (r, store, idp):
            mine = await _grant(store)
            await _grant(store, BEN, "offline-material-of-ben")
            waiting = await _waiting_run(r)
            theirs = await _waiting_run(r, BEN)
            assert (await r.env.layer.run(waiting)).state == "waiting"
            ended = await _revoke(r, f"{MINE}/{mine.delegation_id}")
            assert ended.status_code == 200, ended.text  # noqa: PLR2004
            view = await r.env.layer.run(waiting)
            assert (view.state, view.error_class) == ("paused", "identity_revoked")
            with pytest.raises(DelegationError) as caught:
                await store.redeem(ANNA, renewer=idp, audience="notes-mcp")
            assert caught.value.reason == "identity_revoked"
            assert idp.seen == []
            # Revocation acts per person: Ben's run and delegation go on.
            assert (await r.env.layer.run(theirs)).state == "waiting"
            assert await store.active(BEN) is not None

    run(body())


def test_without_a_delegation_key_the_list_is_empty(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            listed = await r.http.get(MINE, headers=_as("anna"))
            assert (listed.status_code, listed.json()) == (200, {"delegations": []})
            ended = await _revoke(r, f"{MINE}/{uuid.uuid4()}")
            assert (ended.status_code, ended.json()["code"]) == (404, "unknown_item")

    run(body())


def test_the_view_shows_both_ends_from_the_limits_in_force(dsn: str) -> None:  # noqa: F811
    """PLT-58-A6 (Ä-57): the ends come from the lifetime of the installation."""

    async def body() -> None:
        async with rig(dsn) as (r, _store, _idp):
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.delegations = RunDelegations(r.env.pool, SEALER, Limits(30, 60))
            mine = await _grant(control.delegations)
            row = (await r.http.get(f"{MINE}/{mine.delegation_id}", headers=_as("anna"))).json()
            granted = dt.datetime.fromisoformat(row["granted_at"])
            idle = dt.datetime.fromisoformat(row["idle_expires_at"])
            most = dt.datetime.fromisoformat(row["max_expires_at"])
            assert (idle - granted, most - granted) == (dt.timedelta(30), dt.timedelta(60))
            assert row["expires_at"] == row["idle_expires_at"]

    run(body())


def _definition(name: str, title: str) -> str:
    head = "apiVersion: flow.papaia/v1\nkind: Workflow\n"
    return head + f"metadata:\n  name: {name}\n  title: {title}\n"


async def _active(r: ApiRig, name: str, title: str, owner: str) -> None:
    await r.api.deployments.add(
        workflow=name,
        folder="office",
        state="active",
        definition=_definition(name, title),
        definition_digest="sha256:" + hashlib.sha256(name.encode()).hexdigest(),
        deployment_digest=None,
        lock=None,
        capabilities=[],
        actor=owner or "P-svc",
        run_owner=owner,
    )


def test_a_person_sees_the_workflows_that_run_as_them_and_no_other(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn) as (r, _, __):
            await _active(r, "weekly", "Wochenbericht", ANNA)
            await _active(r, "intake", "Eingang", ANNA)
            await _active(r, "bens", "Bens Ablauf", BEN)
            await _active(r, "service", "Mit Dienstkonto", "")
            mine = await r.http.get(PREFIX + "/me/owner-workflows", headers=_as("anna"))
            assert mine.status_code == 200, mine.text  # noqa: PLR2004
            assert mine.headers["cache-control"] == "no-store"
            rows = mine.json()["workflows"]
            assert [(w["workflow"], w["title"]) for w in rows] == [
                ("intake", "Eingang"),
                ("weekly", "Wochenbericht"),
            ]
            assert all(w["folder"] == "office" and w["since"] for w in rows)
            bens = await r.http.get(PREFIX + "/me/owner-workflows", headers=_as("ben"))
            assert [w["workflow"] for w in bens.json()["workflows"]] == ["bens"]

    run(body())
