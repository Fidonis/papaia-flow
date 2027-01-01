"""Joiner, mover and leaver (SE-26, P-11, P-08; ADR 0061).

T-15: a lock in the IdP acts on the next request and runs its effects once.
T-63 (part): a SCIM call without a key is refused with 401.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import governance
from papaia_flow_services.api import PREFIX
from papaia_flow_services.directory import (
    SCIM_PREFIX,
    Directory,
    KeycloakDirectory,
    Person,
    ScimKeys,
    scim_app,
    source_of,
    sync_interval,
)
from papaia_flow_services.directory import standing as directory_standing
from papaia_flow_services.oidc import Principal as TokenPrincipal
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring

KEY = "scim-key-0123456789abcdef"
NEXT = "scim-key-next-fedcba9876543210"
GROUP = "/flow/team-a"


def key_file(tmp: Path, *keys: tuple[str, str]) -> Path:
    path = tmp / "scim-keys"
    path.write_text(
        "".join(f"{kid} {hashlib.sha256(k.encode()).hexdigest()}\n" for kid, k in keys), "utf-8"
    )
    return path


def scim_client(directory: Directory, keys: Path) -> httpx.AsyncClient:
    app = scim_app(directory, ScimKeys(keys))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://flow")


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}", "Content-Type": "application/scim+json"}


async def chain(r: ApiRig) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(row["body"]) for row in rows]


async def leo_bindings(r: ApiRig) -> set[str]:
    """Folder roles of Leo, whose token carries no group."""
    token = TokenPrincipal(subject="leo", roles=frozenset({"flow-user"}), person_id="P-leo")
    found = await r.api.access.principal(token, "dev")
    return {f"{b.folder}:{b.role.value}" for b in found.bindings}


async def leo_request(r: ApiRig) -> httpx.Response:
    """A request of Leo with a valid token, not in the group of the rig."""
    return await r.http.get(PREFIX + "/workflows", headers=auth("flow-user", sub="leo", groups=()))


def test_settings() -> None:
    assert source_of({}) is None
    assert source_of({"FLOW_DIRECTORY_SOURCE": "scim"}) == "scim"
    with pytest.raises(ValueError, match="one of"):
        source_of({"FLOW_DIRECTORY_SOURCE": "ldap"})
    assert sync_interval(None) == 300  # noqa: PLR2004
    with pytest.raises(ValueError, match="900"):
        sync_interval("901")  # P-11


def test_scim_needs_a_key_and_keys_rotate(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "scim")
            keys = key_file(tmp_path, ("k1", KEY))
            async with scim_client(directory, keys) as scim:
                url = SCIM_PREFIX + "/Users"
                assert (await scim.get(url)).status_code == 401  # noqa: PLR2004 - T-63
                assert (await scim.get(url, headers=bearer("wrong"))).status_code == 401  # noqa: PLR2004
                assert (await scim.get(url, headers=bearer(KEY))).status_code == 200  # noqa: PLR2004
                # Rotation: both keys during the change, then the old one is gone.
                # A rewrite within the same mtime tick would not be read again.
                later = keys.stat().st_mtime + 1
                key_file(tmp_path, ("k1", KEY), ("k2", NEXT))
                os.utime(keys, (later, later))
                assert (await scim.get(url, headers=bearer(NEXT))).status_code == 200  # noqa: PLR2004
                key_file(tmp_path, ("k2", NEXT))
                os.utime(keys, (later + 1, later + 1))
                assert (await scim.get(url, headers=bearer(KEY))).status_code == 401  # noqa: PLR2004
                assert (await scim.get(url, headers=bearer(NEXT))).status_code == 200  # noqa: PLR2004

    run(body())


def test_joiner_mover_leaver_over_scim(dsn: str, tmp_path: Path) -> None:  # noqa: F811, PLR0915
    async def body() -> None:  # noqa: PLR0915
        async with api_rig(dsn) as r:
            access = r.api.access
            directory = Directory(r.env.pool, "scim")
            await access.bind(SubjectKind.GROUP, GROUP, "/", FolderRole.VIEWER, "dev", "rig")
            async with scim_client(directory, key_file(tmp_path, ("k1", KEY))) as scim:
                # Joiner: user and group membership.
                made = await scim.post(
                    SCIM_PREFIX + "/Users",
                    json={"externalId": "P-leo", "userName": "leo", "active": True},
                    headers=bearer(KEY),
                )
                assert made.status_code == 201, made.text  # noqa: PLR2004
                uid = made.json()["id"]
                dup = await scim.post(
                    SCIM_PREFIX + "/Users",
                    json={"externalId": "P-leo", "userName": "leo2"},
                    headers=bearer(KEY),
                )
                assert dup.status_code == 409  # noqa: PLR2004
                group = await scim.post(
                    SCIM_PREFIX + "/Groups",
                    json={"displayName": GROUP, "members": [{"value": uid}]},
                    headers=bearer(KEY),
                )
                assert group.status_code == 201, group.text  # noqa: PLR2004
                gid = group.json()["id"]
                # The directory is the one source of groups: the token has none.
                assert (await leo_request(r)).status_code == 200  # noqa: PLR2004
                assert await leo_bindings(r) == {"/:viewer"}
                found = await scim.get(
                    SCIM_PREFIX + "/Users",
                    params={"filter": 'userName eq "leo"'},
                    headers=bearer(KEY),
                )
                assert found.json()["Resources"][0]["groups"] == [{"display": GROUP}]

                # Mover: out of the group acts on the next request.
                moved = await scim.patch(
                    SCIM_PREFIX + f"/Groups/{gid}",
                    json={"Operations": [{"op": "remove", "path": f'members[value eq "{uid}"]'}]},
                    headers=bearer(KEY),
                )
                assert moved.json()["members"] == []
                assert await leo_bindings(r) == set()
                again = await scim.patch(
                    SCIM_PREFIX + f"/Groups/{gid}",
                    json={
                        "Operations": [{"op": "add", "path": "members", "value": [{"value": uid}]}]
                    },
                    headers=bearer(KEY),
                )
                assert len(again.json()["members"]) == 1

                # What a leaver leaves behind.
                await access.bind(SubjectKind.PERSON, "P-leo", "/", FolderRole.OWNER, "dev", "rig")
                await access.designate("data_owner", "P-leo", "/", actor="rig")
                await r.env.pool.execute(
                    "INSERT INTO flow_access.delegations (delegator, delegate, folder, environment,"
                    " reason, created_by, until) VALUES ('P-adm', 'P-leo', '/', 'dev', 'leave',"
                    " 'P-adm', clock_timestamp() + interval '5 days')"
                )
                await r.env.pool.execute(
                    "INSERT INTO flow_access.breakglass (person, reason, until)"
                    " VALUES ('P-leo', 'incident', clock_timestamp() + interval '1 hour')"
                )
                await r.env.pool.execute(
                    "INSERT INTO flow_broker.subject_tokens (run_id, person_id, kid, nonce, sealed,"
                    " expires_at, handed_over_at, section_until) VALUES (4711, 'P-leo', 'k1',"
                    " $1, $2, clock_timestamp() + interval '5 minutes', clock_timestamp(),"
                    " clock_timestamp() + interval '5 minutes')",
                    b"n" * 12,
                    b"sealed",
                )
                secrets = BuiltinSecrets(r.env.pool, Keyring({"k1": b"m" * 32}, "k1"))
                await secrets.put("crm", "token", "s3cret", actor="P-leo")

                # Leaver: the lock acts on the next request (P-11) ...
                locked = await scim.patch(
                    SCIM_PREFIX + f"/Users/{uid}",
                    json={
                        "schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
                        "Operations": [{"op": "replace", "path": "active", "value": False}],
                    },
                    headers=bearer(KEY),
                )
                assert locked.json()["active"] is False
                refused = await leo_request(r)
                assert refused.status_code == 401  # noqa: PLR2004
                assert refused.json()["code"] == "FLOW-API-UNAUTHENTICATED"

            # ... and its effects run once (SE-26).
            assert await directory.apply_locks() == 1
            assert await directory.apply_locks() == 0
            assert not await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_broker.subject_tokens WHERE person_id = 'P-leo'"
            )
            assert (
                await r.env.pool.fetchval(
                    "SELECT ended_by FROM flow_access.delegations WHERE delegate = 'P-leo'"
                )
                == "service/flow-control"
            )
            assert await r.env.pool.fetchval(
                "SELECT ended_at IS NOT NULL FROM flow_access.breakglass WHERE person = 'P-leo'"
            )
            tasks = await directory.tasks()
            assert {(t["kind"], t["object_id"]) for t in tasks} == {
                ("hand_over_ownership", "/"),
                ("rotate_secret", "crm/token"),
            }
            entries = await chain(r)
            locks = [e for e in entries if e["action"] == "person.locked"]
            assert [e["object"] for e in locks] == ["P-leo"]
            assert locks[0]["detail"] == {
                "subject_tokens": 1,
                "delegations_ended": 1,
                "breakglass_ended": 1,
                "hand_over_tasks": 1,
                "rotation_tasks": 1,
            }
            assert "person.deactivated" in [e["action"] for e in entries]
            assert "person.groups_changed" in [e["action"] for e in entries]
            # The SIEM export never shows the person id (SE-61).
            exported = governance.pseudonymised(
                json.dumps(locks[0]), governance.Pseudonyms(b"k" * 32)
            )
            assert exported["object"] != "P-leo"
            assert exported["object"].startswith("p-")

            # Follow-up tasks: flow-admin closes them with a note.
            listed = await r.http.get(
                PREFIX + "/access/directory/tasks", headers=auth("flow-admin", sub="adm")
            )
            assert len(listed.json()["tasks"]) == 2  # noqa: PLR2004
            user = await r.http.get(
                PREFIX + "/access/directory/tasks", headers=auth("flow-user", sub="u-2")
            )
            assert user.status_code == 403  # noqa: PLR2004
            task = listed.json()["tasks"][0]["id"]
            done = await r.http.post(
                PREFIX + f"/access/directory/tasks/{task}/done",
                json={"note": "rotated by ops"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert done.status_code == 200, done.text  # noqa: PLR2004
            twice = await r.http.post(
                PREFIX + f"/access/directory/tasks/{task}/done",
                json={"note": "again"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert twice.status_code == 404  # noqa: PLR2004
            assert len(await directory.tasks()) == 1
            assert "directory.task_done" in [e["action"] for e in await chain(r)]

            # Active again: allowed again, a later lock runs its effects again.
            await directory.set_active(uid, True, origin="scim", actor="service/scim:k1")
            assert (await leo_request(r)).status_code == 200  # noqa: PLR2004
            await directory.apply_locks()
            assert (
                await r.env.pool.fetchval(
                    "SELECT locked_at FROM flow_directory.persons WHERE person_id = 'P-leo'"
                )
                is None
            )

    run(body())


def test_reconciliation_locks_what_the_idp_disabled_or_removed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            ann = Person("P-ann", "kc-1", "ann", True, ("/flow/a",))
            bob = Person("P-bob", "kc-2", "bob", True, ("/flow/b",))
            assert not await directory.filled()
            counts = await directory.reconcile([ann, bob])
            assert counts == {"persons": 2, "locked": 0, "check_persons": 0}
            # Mover in the IdP: groups follow the listing.
            moved = Person("P-ann", "kc-1", "ann", True, ("/flow/c",))
            disabled = Person("P-bob", "kc-2", "bob", False, ("/flow/b",))
            await directory.reconcile([moved, disabled])
            assert (await directory.person("kc-1")).groups == ("/flow/c",)  # type: ignore[union-attr]
            assert not (await directory.person("kc-2")).active  # type: ignore[union-attr]
            # Gone in the IdP: locked as well.
            cyn = Person("P-cyn", "kc-3", "cyn", True)
            counts = await directory.reconcile([cyn])
            assert counts == {"persons": 1, "locked": 1, "check_persons": 0}
            assert await directory.apply_locks() == 2  # noqa: PLR2004
            # They stay recorded, so a lost account of the directory is told.
            assert await directory.filled()
            # Groups come from the IdP here: SCIM group writes are refused.
            with pytest.raises(Exception, match="IdP"):
                await directory.put_group(None, "/flow/x", [], actor="t")

    run(body())


def test_reconciliation_of_a_scim_installation_only_locks(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "scim")
            await directory.put_person(
                Person("P-cy", "s-1", "cy", True), origin="scim", actor="service/scim:k1"
            )
            # The IdP does not create persons or groups here ...
            await directory.reconcile(
                [
                    Person("P-cy", "kc-9", "cy", True, ("/flow/z",)),
                    Person("P-new", "kc-8", "new", True),
                ]
            )
            assert await directory.person("kc-8") is None
            assert (await directory.person("s-1")).groups == ()  # type: ignore[union-attr]
            # ... but a person disabled in the IdP is locked although SCIM missed it.
            await directory.reconcile([Person("P-cy", "s-1", "cy", False)])
            assert not (await directory.person("s-1")).active  # type: ignore[union-attr]
            # Only the source activates again.
            await directory.reconcile([Person("P-cy", "s-1", "cy", True)])
            assert not (await directory.person("s-1")).active  # type: ignore[union-attr]

    run(body())


def test_keycloak_listing_reads_users_and_groups() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.headers["authorization"] == "Bearer t-1"
        if request.url.path.endswith("/users"):
            first = int(request.url.params["first"])
            # ADR 0069: person_id is the user id; service accounts are no persons.
            users = [
                {"id": "kc-1", "username": "ann", "enabled": True},
                {"id": "kc-2", "username": "service-account-svc", "enabled": True,
                 "serviceAccountClientId": "c-svc"},
            ]  # fmt: skip
            return httpx.Response(200, json=users if first == 0 else [])
        if request.url.path.endswith("/role-mappings/realm/composite"):
            # The realm roles of the person, also those a composite gives.
            return httpx.Response(200, json=[{"name": "flow-reviewer"}, {"name": "flow-member"}])
        return httpx.Response(200, json=[{"path": "/flow/a", "name": "a"}])

    async def token() -> str:
        return "t-1"

    async def body() -> list[Person]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            reader = KeycloakDirectory(http, "http://kc/admin/realms/r", token, page=2)
            return await reader.listing()

    listed = asyncio.run(body())
    assert listed == [
        Person("kc-1", "kc-1", "ann", True, ("/flow/a",), roles=("flow-member", "flow-reviewer"))
    ]
    assert calls == ["/admin/realms/r/users", "/admin/realms/r/users/kc-1/groups",
                     "/admin/realms/r/users/kc-1/role-mappings/realm/composite",
                     "/admin/realms/r/users"]  # fmt: skip

    def failing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    async def broken() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(failing)) as http:
            await KeycloakDirectory(http, "http://kc/admin/realms/r", token).listing()

    # An incomplete listing raises, so the control loop locks nobody.
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(broken())


def test_the_idp_reconciliation_records_the_realm_roles_of_each_person(dsn: str) -> None:  # noqa: F811
    """Way a: the roles of the bundled provider are kept next to the groups
    (addendum to ADR 0077); a change is a mover event of the chain and acts
    on the next request."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            ann = Person("P-ann", "kc-1", "ann", True, ("/flow/a",), roles=("flow-reviewer",))
            await directory.reconcile([ann])
            found = await directory.person("kc-1")
            assert found is not None
            assert found.roles == ("flow-reviewer",)
            standing = await directory_standing(r.env.pool, "P-ann")
            assert standing is not None
            assert standing.roles == frozenset({"flow-reviewer"})
            await directory.reconcile([replace(ann, roles=("flow-author",))])
            assert (await directory.person("kc-1")).roles == ("flow-author",)  # type: ignore[union-attr]
            changed = [c for c in await chain(r) if c.get("action") == "person.roles_changed"]
            assert [(c["detail"]["added"], c["detail"]["removed"]) for c in changed] == [(1, 1)]
            # Unchanged roles leave no entry.
            await directory.reconcile([replace(ann, roles=("flow-author",))])
            assert (
                len([c for c in await chain(r) if c.get("action") == "person.roles_changed"]) == 1
            )

    run(body())


def test_a_scim_directory_records_no_roles(dsn: str) -> None:  # noqa: F811
    """SCIM pushes users and groups only: the roles of its persons come from
    the token, the directory names none (``None``, not an empty set)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "scim")
            await directory.put_person(
                Person("P-cy", "s-1", "cy", True), origin="scim", actor="service/scim:k1"
            )
            assert (await directory.person("s-1")).roles is None  # type: ignore[union-attr]
            standing = await directory_standing(r.env.pool, "P-cy")
            assert standing is not None
            assert standing.roles is None

    run(body())
