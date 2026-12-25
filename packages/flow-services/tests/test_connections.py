"""Connections as approved objects, rights of use and secrets over the API
(SE-14, SE-22, SE-23, SE-24, SE-25, SE-58; T-02, T-08, T-36 third case;
ADR 0052, ADR 0108).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from api_support import FOUR_EYES_MODES, HELLO, ApiRig, api_rig, auth, follow_four_eyes
from engine_support import dsn, run  # noqa: F401

from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.connections import ConnectionStore

SECRET = "pw-Very-Secret-4711"  # noqa: S105 - test value
CRM = {
    "name": "crm",
    "contract": "sql@1",
    "provider": "sql",
    "effect": "read",
    "hosts": ["db1.internal:5432"],
    "scope": ["crm.customers"],
    "data_class": "personal",
}


def _h(*roles: str, sub: str) -> dict[str, str]:
    return auth(*roles, sub=sub, key=str(uuid.uuid4()))


async def _decide(
    r: ApiRig, version: int, slot: str, sub: str, *roles: str, decision: str = "approve"
) -> Any:
    return await r.http.post(
        f"{PREFIX}/connections/crm/versions/{version}/decision",
        json={"slot": slot, "decision": decision, "reason": "checked"},
        headers=_h(*roles, sub=sub),
    )


async def _approved_crm(r: ApiRig, **change: Any) -> dict[str, Any]:
    created = await r.http.post(
        PREFIX + "/connections", json={**CRM, **change}, headers=_h("flow-admin", sub="adm1")
    )
    assert created.status_code == 201, created.text
    version = created.json()["version"]
    done = await _decide(r, version, "admin", "adm2", "flow-admin")
    if "data_owner" in created.json()["slots"]:
        done = await _decide(r, version, "data_owner", "dob", "flow-user")
    assert done.json()["state"] == "approved", done.text
    return dict(created.json())


def test_connection_needs_admin_and_data_owner_and_a_host_change_one_approval(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            author = await r.http.post(
                PREFIX + "/connections", json=CRM, headers=_h("flow-author", sub="aut")
            )
            assert author.status_code == 403  # noqa: PLR2004
            created = await r.http.post(
                PREFIX + "/connections", json=CRM, headers=_h("flow-admin", sub="adm1")
            )
            assert created.status_code == 201, created.text  # noqa: PLR2004
            v1 = created.json()
            assert (v1["version"], v1["state"], v1["slots"]) == (
                1,
                "proposed",
                ["admin", "data_owner"],
            )
            same = await _decide(r, 1, "admin", "adm1", "flow-admin")
            assert same.json()["code"] == "FLOW-CONNECTION-SAME-PERSON"
            not_admin = await _decide(r, 1, "admin", "rev", "flow-reviewer")
            assert not_admin.status_code == 403  # noqa: PLR2004
            ok = await _decide(r, 1, "admin", "adm2", "flow-admin")
            assert ok.json()["state"] == "proposed"
            stranger = await _decide(r, 1, "data_owner", "nobody", "flow-user")
            assert stranger.json()["code"] == "FLOW-CONNECTION-NOT-ENTITLED"
            twice = await _decide(r, 1, "data_owner", "adm2", "flow-admin")
            assert twice.json()["code"] in (
                "FLOW-CONNECTION-SAME-PERSON",
                "FLOW-CONNECTION-NOT-ENTITLED",
            )
            done = await _decide(r, 1, "data_owner", "dob", "flow-user")
            assert done.json()["state"] == "approved"
            # A workflow that uses the connection (its lock names it).
            await Deployments(r.env.pool).add(
                workflow="report",
                folder="demo",
                state="active",
                definition=HELLO,
                definition_digest="sha256:" + "1" * 64,
                deployment_digest="sha256:" + "2" * 64,
                lock={"connections": {"crm": {"contract": "sql@1", "used_by": ["/a"]}}},
                capabilities=["connection:crm:read"],
                actor="P-x",
            )
            # T-36 (third case): a host change is a new version with one approval.
            moved = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "hosts": ["db2.internal:5432"]},
                headers=_h("flow-admin", sub="adm1"),
            )
            v2 = moved.json()
            assert (v2["version"], v2["state"], v2["affected_workflows"]) == (
                2,
                "proposed",
                ["report"],
            )
            listed = (await r.http.get(PREFIX + "/connections", headers=auth("flow-user"))).json()
            assert listed["connections"] == [
                {"name": "crm", "in_force": 1, "latest": 2, "latest_state": "proposed"}
            ]
            await _decide(r, 2, "admin", "adm2", "flow-admin")
            final = await _decide(r, 2, "data_owner", "dob", "flow-user")
            assert (final.json()["state"], final.json()["affected_workflows"]) == (
                "approved",
                ["report"],
            )
            got = (await r.http.get(PREFIX + "/connections/crm", headers=auth("flow-user"))).json()
            assert [v["state"] for v in got["versions"]] == ["superseded", "approved"]
            bound = (await r.api.connections.in_force())["crm"]  # type: ignore[union-attr]
            assert (bound.endpoint, bound.provider, bound.effect) == (
                "db2.internal:5432",
                "sql",
                "read",
            )
            again = await _decide(r, 2, "admin", "adm3", "flow-admin")
            assert again.json()["code"] == "FLOW-CONNECTION-NOT-PROPOSED"
            other = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "effect": "write"},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert other.json()["code"] == "FLOW-CONNECTION-IDENTITY-CHANGED"
            bad = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "hosts": ["https://db1/x"]},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            chain = await r.env.pool.fetch(
                "SELECT body::jsonb->>'action' AS action FROM flow_gov.chain"
                " WHERE body::jsonb->>'object_kind' = 'connection' ORDER BY seq"
            )
            actions = [c["action"] for c in chain]
            assert actions.count("connection.proposed") == 2  # noqa: PLR2004
            assert actions.count("connection.approved") == 2  # noqa: PLR2004

    run(body())


def test_internal_connection_needs_only_the_admin(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            created = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "data_class": "internal"},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert created.json()["slots"] == ["admin"]
            done = await _decide(r, 1, "admin", "adm2", "flow-admin")
            assert done.json()["state"] == "approved"
            wrong = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "data_class": "internal", "hosts": ["db9.internal"]},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert wrong.status_code == 201  # noqa: PLR2004
            slot = await _decide(r, 2, "data_owner", "dob", "flow-user")
            assert slot.json()["code"] == "FLOW-CONNECTION-SLOT-UNKNOWN"
            rejected = await _decide(r, 2, "admin", "adm2", "flow-admin", decision="reject")
            assert rejected.json()["state"] == "rejected"
            bound = (await r.api.connections.in_force())["crm"]  # type: ignore[union-attr]
            assert bound.endpoint == "db1.internal:5432"

    run(body())


def test_a_receiving_connection_needs_no_hosts(dsn: str) -> None:  # noqa: F811
    """ADR 0201: a webhook connection verifies calls that come in; it needs
    no target host and opens no way out without one. A connection that
    dials still names its hosts."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("webhook", "sql")) as r:
            hook = {
                "contract": "webhook@1",
                "provider": "webhook",
                "effect": "read",
                "data_class": "internal",
            }
            without = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "hosts": []},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert without.json()["code"] == "FLOW-API-INVALID-REQUEST", without.text
            await _approved_crm(r, **hook, hosts=[])
            store = ConnectionStore(r.env.pool)
            assert (await store.in_force())["crm"].provider_name() == "webhook"
            assert "webhook" not in await store.egress_targets()

    run(body())


def test_right_of_use_decides_usage_and_the_author_ceiling(dsn: str) -> None:  # noqa: F811
    """SE-14, SE-24, T-02: without a right of use the author may not use the
    connection; a release declaring it is raised to level H."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            await _approved_crm(r, data_class="internal")
            usage = f"{PREFIX}/connections/crm/usage"
            denied = await r.http.get(usage, headers=auth("flow-author", sub="aut"))
            assert (denied.status_code, denied.json()["code"]) == (403, "FLOW-ACCESS-NO-USE-RIGHT")
            grant = await r.http.post(
                f"{PREFIX}/connections/crm/use-rights",
                json={"kind": "person", "subject": "P-aut"},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert grant.status_code == 201, grant.text  # noqa: PLR2004
            allowed = await r.http.get(usage, headers=auth("flow-author", sub="aut"))
            assert allowed.json() == {
                "name": "crm",
                "version": 1,
                "contract": "sql@1",
                "provider": "sql",
                "effect": "read",
                "scope": ["crm.customers"],
                "data_class": "internal",
            }
            unknown = await r.http.post(
                f"{PREFIX}/connections/no-such/use-rights",
                json={"kind": "person", "subject": "P-aut"},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert (unknown.status_code, unknown.json()["code"]) == (404, "FLOW-API-NOT-FOUND")
            by_author = await r.http.post(
                f"{PREFIX}/connections/crm/use-rights",
                json={"kind": "person", "subject": "P-aut"},
                headers=_h("flow-author", sub="aut"),
            )
            assert by_author.status_code == 403  # noqa: PLR2004
            got = (await r.http.get(PREFIX + "/connections/crm", headers=auth("flow-user"))).json()
            assert [u["subject"] for u in got["use_rights"]] == ["P-aut"]
            revoke = await r.http.post(
                f"{PREFIX}/use-rights/{grant.json()['id']}/revoke",
                headers=_h("flow-admin", sub="adm1"),
            )
            assert revoke.status_code == 200  # noqa: PLR2004
            # Revoked: refused from the next request on.
            after = await r.http.get(usage, headers=auth("flow-author", sub="aut"))
            assert after.status_code == 403  # noqa: PLR2004

    run(body())


def test_secrets_are_write_only_and_never_stored_in_clear(dsn: str) -> None:  # noqa: F811
    """SE-22, T-08: the value is in no answer, idempotency record, command
    record, chain entry or error text."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            await _approved_crm(r)
            url = f"{PREFIX}/connections/crm/secrets"
            headers = auth("flow-admin", sub="adm1", key="s-1")
            put = await r.http.post(
                url, json={"name": "password", "value": SECRET}, headers=headers
            )
            assert put.status_code == 200, put.text  # noqa: PLR2004
            assert SECRET not in put.text
            assert (put.json()["name"], put.json()["version"]) == ("password", 1)
            # The same key again: the stored answer, no second effect.
            again = await r.http.post(
                url, json={"name": "password", "value": SECRET}, headers=headers
            )
            assert again.headers["idempotency-replayed"] == "true"
            listed = await r.http.get(url, headers=auth("flow-admin", sub="adm1"))
            assert [s["name"] for s in listed.json()["secrets"]] == ["password"]
            assert SECRET not in listed.text
            assert (await r.http.get(url, headers=auth("flow-author"))).status_code == 403  # noqa: PLR2004
            stored = await r.env.pool.fetch(
                "SELECT fingerprint || coalesce(body::text, '') AS t FROM flow_api.idempotency"
                " UNION ALL SELECT answer::text FROM flow_api.commands"
                " UNION ALL SELECT body FROM flow_gov.chain"
            )
            assert all(SECRET not in row["t"] for row in stored)
            secret = await r.api.control.secrets.read("crm", "password")  # type: ignore[attr-defined]
            assert secret.value == SECRET
            unknown = await r.http.post(
                f"{PREFIX}/connections/none/secrets",
                json={"name": "password", "value": SECRET},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert unknown.status_code == 404  # noqa: PLR2004
            assert SECRET not in unknown.text
            gone = await r.http.post(f"{url}/password/delete", headers=_h("flow-admin", sub="adm1"))
            assert gone.json()["deleted"] is True

    run(body())


ACCOUNT = "0123456789abcdef0123456789abcdef"


def test_registry_link_names_the_creator_and_the_data_owner_of_the_version_in_force(
    dsn: str,  # noqa: F811
) -> None:
    """ADR 0108: the consent rule reads who created the version in force and who
    approved it as data owner, by ``person_id`` (the Keycloak user id, ADR 0069;
    the test tokens carry ``P-<sub>``)."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            store = ConnectionStore(r.env.pool)
            link = {"registry": {"account": ACCOUNT, "person": "P-dob"}}
            bad = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "config": {"registry": {"account": "nope", "person": "dob"}}},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            created = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "config": link},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert created.status_code == 201, created.text  # noqa: PLR2004
            assert await store.registry_link("crm") is None  # proposed: not in force
            await _decide(r, 1, "admin", "adm2", "flow-admin")
            await _decide(r, 1, "data_owner", "dob", "flow-user")
            got = await store.registry_link("crm")
            assert got is not None
            assert (got.account, got.person, got.created_by, got.data_owner, got.version) == (
                ACCOUNT,
                "P-dob",
                "P-adm1",
                "P-dob",
                1,
            )
            assert got.hosts == ("db1.internal:5432",)
            assert got.consented()
            assert "registry" not in await store.config_of("crm")
            # A new version names another person; the admin approver is not the owner.
            await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "config": {"registry": {"account": ACCOUNT, "person": "P-adm2"}}},
                headers=_h("flow-admin", sub="adm1"),
            )
            await _decide(r, 2, "admin", "adm2", "flow-admin")
            await _decide(r, 2, "data_owner", "dob", "flow-user")
            other = await store.registry_link("crm")
            assert other is not None and other.version == 2  # noqa: PLR2004
            assert not other.consented()
            # Without a link the connection stays with the built-in store.
            await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "name": "plain", "data_class": "internal"},
                headers=_h("flow-admin", sub="adm1"),
            )
            done = await r.http.post(
                f"{PREFIX}/connections/plain/versions/1/decision",
                json={"slot": "admin", "decision": "approve", "reason": "checked"},
                headers=_h("flow-admin", sub="adm2"),
            )
            assert done.json()["state"] == "approved", done.text
            assert await store.registry_link("plain") is None
            assert await store.registry_link("none") is None

    run(body())


def test_flow_keeps_no_second_copy_of_a_registry_account(dsn: str) -> None:  # noqa: F811
    """FLO-33-A3 (module part, ADR 0158): a connection linked to the registry
    takes no value into Flow's own store; nothing is stored."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            link = {"registry": {"account": ACCOUNT, "person": "P-dob"}}
            created = await r.http.post(
                PREFIX + "/connections",
                json={**CRM, "config": link},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert created.status_code == 201, created.text  # noqa: PLR2004
            refused = await r.http.post(
                f"{PREFIX}/connections/crm/secrets",
                json={"name": "password", "value": SECRET},
                headers=_h("flow-admin", sub="adm1"),
            )
            assert refused.status_code == 409, refused.text  # noqa: PLR2004
            assert refused.json()["code"] == "FLOW-CONNECTION-REGISTRY-LINKED"
            assert SECRET not in refused.text
            count = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_secrets.secret_values WHERE connection = 'crm'"
            )
            assert count == 0

    run(body())


@pytest.mark.parametrize("mode", FOUR_EYES_MODES)
def test_the_creator_decides_the_admin_slot_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0205: the connection version follows the four-eyes setting."""

    async def body() -> None:
        async with api_rig(dsn, shipped=("sql",)) as r:
            await follow_four_eyes(r, mode)
            created = await r.http.post(
                PREFIX + "/connections", json=CRM, headers=_h("flow-admin", sub="adm1")
            )
            assert created.status_code == 201, created.text  # noqa: PLR2004
            own = await _decide(r, 1, "admin", "adm1", "flow-admin")
            if mode != "off":
                assert own.json()["code"] == "FLOW-CONNECTION-SAME-PERSON", own.text
                return
            assert (own.status_code, own.json()["state"]) == (200, "proposed"), own.text
            done = await _decide(r, 1, "data_owner", "dob", "flow-user")
            assert done.json()["state"] == "approved", done.text
            flags = await r.env.pool.fetch(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb #>> '{detail,selbstfreigabe}'"
                " = 'true'"
            )
            assert len(flags) == 1

    run(body())
