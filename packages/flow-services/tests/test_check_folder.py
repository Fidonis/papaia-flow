"""FLO-20-A3, FL-46: the check folder the library hides (ADR 0176).

The smoke keeps its objects in one marked folder, the „Prüfordner“. The
database holds it fixed: one per installation, never renamed, moved,
deleted, shared or a parent, and no workflow moves in or out. The library,
find, the start page data, the inventory, the counts and the run statistics
leave it out; only the check grant opens it, and only it.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import asyncpg
import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import (
    CHECK_FOLDER,
    FolderRole,
    Share,
    ShareLevel,
    SubjectKind,
)
from papaia_flow_services.access_store import AccessStoreError
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.check_identity import CHECK_GROUP
from papaia_flow_services.service_accounts import ServiceAccountRights

# Two check persons outside the rig's group that owns the root: only the
# check grant decides for them. A holds a grant of its own; B is a check
# person of the smoke (FLOW-087), who carries the group ``/flow-check`` and
# acts by the grant the migration gives that group.
CHECK_A = {"sub": "ca", "groups": ()}
CHECK_B = {"sub": "cb", "groups": (CHECK_GROUP,)}
STRANGER = {"sub": "st", "groups": ()}


def _definition(name: str, folder: str, title: str = "") -> str:
    text = HELLO.replace("name: hello", f"name: {name}\n  title: {title or name}")
    return text.replace("folder: demo", f"folder: {folder}")


def _headers(who: dict[str, Any], *roles: str, write: bool = False) -> dict[str, str]:
    return auth(
        *roles, sub=who["sub"], groups=who["groups"], key=str(uuid.uuid4()) if write else None
    )


async def _call(
    r: ApiRig, method: str, path: str, headers: dict[str, str], body: Any = None
) -> tuple[int, Any]:
    resp = await r.http.request(method, PREFIX + path, json=body, headers=headers)
    return resp.status_code, json.loads(resp.text)


AUTHOR = ("flow-user", "flow-author", "flow-reviewer")


async def _setup(r: ApiRig) -> None:
    """Check person A by a person grant, B as a check person of the smoke
    (listed by the reconciliation, ``flow_directory.check_persons``) by the
    grant of the group ``/flow-check``; a workflow ``visible`` in /a and the
    draft ``smoke-example`` in the check folder, saved by A."""
    env = r.api.environment.name
    if not await r.api.access.exists("/a"):  # a workflow saved there gives it (ADR 0210)
        await r.api.access.create_folder("/a", actor="rig")
    await r.api.access.grant_check(SubjectKind.PERSON, "P-ca", env, actor="rig")
    await r.env.pool.execute(
        "INSERT INTO flow_directory.check_persons (person_id, user_name)"
        " VALUES ('P-cb', 'flow-check-2')"
    )
    rights = ServiceAccountRights(r.env.pool)
    for person in ("P-ca", "P-cb"):
        await rights.grant("svc-flow-demo", "use", "person", person, env, actor="rig")
    await r.apply(_definition("visible", "a", "Rechnung sichtbar"), state="active")
    status, out = await _call(
        r,
        "POST",
        "/workflows",
        _headers(CHECK_A, *AUTHOR, write=True),
        {
            "definition": _definition("smoke-example", "pruefordner", "Rechnung Prüfung"),
            "state": "draft",
        },
    )
    assert status == 201, out  # noqa: PLR2004


async def _library(r: ApiRig, headers: dict[str, str], query: str = "") -> tuple[int, Any]:
    return await _call(r, "GET", "/library" + query, headers)


# -- the database holds the folder fixed ------------------------------------------------


def test_the_migration_creates_one_fixed_check_folder(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            pool = r.env.pool
            rows = await pool.fetch(
                "SELECT path, parent, kind FROM flow_access.folders WHERE kind = 'check'"
            )
            assert [tuple(row) for row in rows] == [(CHECK_FOLDER, "/", "check")]
            # The check group of the smoke holds the check grant everywhere.
            grants = await pool.fetch(
                "SELECT kind, subject, environment FROM flow_access.check_grants"
                " WHERE revoked_at IS NULL ORDER BY environment"
            )
            assert [tuple(g) for g in grants] == [
                ("group", CHECK_GROUP, env) for env in ("dev", "prod", "test")
            ]
            refused = (
                # rename, move, delete
                "UPDATE flow_access.folders SET path = '/other' WHERE kind = 'check'",
                "UPDATE flow_access.folders SET kind = 'regular' WHERE kind = 'check'",
                "DELETE FROM flow_access.folders WHERE kind = 'check'",
                # a second check folder, a folder below it
                "INSERT INTO flow_access.folders (path, parent, created_by, kind)"
                " VALUES ('/zweiter', '/', 't', 'check')",
                "INSERT INTO flow_access.folders (path, parent, created_by)"
                " VALUES ('/pruefordner/unter', '/pruefordner', 't')",
                # shared, bound, designated, delegated
                "INSERT INTO flow_access.shares (folder, kind, subject, level, environment,"
                " created_by) VALUES ('/pruefordner', 'person', 'P-x', 'run', 'dev', 't')",
                "INSERT INTO flow_access.bindings (kind, subject, folder, role, environment,"
                " created_by) VALUES ('person', 'P-x', '/pruefordner', 'owner', 'dev', 't')",
                "INSERT INTO flow_access.designations (kind, person, folder, created_by)"
                " VALUES ('data_owner', 'P-x', '/pruefordner', 't')",
            )
            for statement in refused:
                with pytest.raises(asyncpg.PostgresError):
                    await pool.execute(statement)
            await pool.execute(
                "INSERT INTO flow_access.folders (path, parent, created_by)"
                " VALUES ('/moved', '/', 't')"
            )
            with pytest.raises(asyncpg.PostgresError):
                await pool.execute(
                    "UPDATE flow_access.folders SET parent = '/pruefordner' WHERE path = '/moved'"
                )
            assert (
                await pool.fetchval("SELECT count(*) FROM flow_access.folders WHERE kind = 'check'")
                == 1
            )
            access = r.api.access
            for change in (
                access.create_folder("/pruefordner/unter", actor="t"),
                access.bind(SubjectKind.PERSON, "P-x", CHECK_FOLDER, FolderRole.OWNER, "dev", "t"),
                access.share(
                    Share(SubjectKind.PERSON, "P-x", ShareLevel.RUN, "dev", folder=CHECK_FOLDER),
                    actor="t",
                ),
                access.designate("data_owner", "P-x", CHECK_FOLDER, actor="t"),
            ):
                with pytest.raises(AccessStoreError) as caught:
                    await change
                assert caught.value.code == "check_folder"

    run(body())


def test_no_workflow_moves_into_or_out_of_the_check_folder(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            a = _headers(CHECK_A, *AUTHOR, write=True)
            out_of = {"definition": _definition("smoke-example", "a"), "state": "draft"}
            status, out = await _call(r, "POST", "/workflows", a, out_of)
            assert (status, out["code"]) == (403, "FLOW-ACCESS-CHECK-FOLDER"), out
            status, out = await _call(
                r, "POST", "/workflows/smoke-example/move", a, {"folder": "/a"}
            )
            assert (status, out["code"]) == (403, "FLOW-ACCESS-CHECK-FOLDER"), out
            admin = auth("flow-admin", sub="adm", key=str(uuid.uuid4()))
            into = {"definition": _definition("visible", "pruefordner"), "state": "draft"}
            status, out = await _call(r, "POST", "/workflows", admin, into)
            assert (status, out["code"]) == (403, "FLOW-ACCESS-CHECK-FOLDER"), out
            admin = auth("flow-admin", sub="adm", key=str(uuid.uuid4()))
            status, out = await _call(
                r, "POST", "/workflows/visible/move", admin, {"folder": CHECK_FOLDER}
            )
            assert (status, out["code"]) == (403, "FLOW-ACCESS-CHECK-FOLDER"), out
            # The database refuses it as well, whoever writes.
            with pytest.raises(asyncpg.PostgresError):
                await r.env.pool.execute(
                    "INSERT INTO flow_api.deployments (workflow, folder, state, definition,"
                    " definition_digest, created_by)"
                    " SELECT workflow, 'a', 'draft', definition, definition_digest, created_by"
                    " FROM flow_api.deployments WHERE workflow = 'smoke-example'"
                )
            assert [d["folder"] for d in await r.api.deployments.history("visible")] == ["a"]

    run(body())


# -- rights ------------------------------------------------------------------------


def test_only_the_check_grant_opens_the_check_folder(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            for headers in (
                auth("flow-admin", sub="adm"),
                auth("flow-auditor", sub="aud"),
                _headers(STRANGER, *AUTHOR),
            ):
                status, out = await _call(r, "GET", "/workflows/smoke-example", headers)
                assert (status, out["code"]) == (404, "FLOW-API-NOT-FOUND"), out
            # The grant brings its own roles: a check person carries none.
            for roles in ((), AUTHOR):
                status, out = await _call(
                    r, "GET", "/workflows/smoke-example", _headers(CHECK_B, *roles)
                )
                assert status == 200, out  # noqa: PLR2004
            # Without a realm role only a check identity passes the gate.
            status, out = await _call(r, "GET", "/workflows/smoke-example", _headers(STRANGER))
            assert (status, out["code"]) == (403, "FLOW-API-FORBIDDEN"), out
            # The group grant reaches the check persons only, not a token
            # that names the group.
            status, out = await _call(
                r,
                "GET",
                "/workflows/smoke-example",
                _headers(STRANGER | {"groups": (CHECK_GROUP,)}, *AUTHOR),
            )
            assert (status, out["code"]) == (404, "FLOW-API-NOT-FOUND"), out
            # The check grant gives no right in another folder.
            status, out = await _call(r, "GET", "/workflows/visible", _headers(CHECK_A, *AUTHOR))
            assert (status, out["code"]) == (404, "FLOW-API-NOT-FOUND"), out
            other = {"definition": _definition("elsewhere", "a"), "state": "draft"}
            status, out = await _call(
                r, "POST", "/workflows", _headers(CHECK_A, *AUTHOR, write=True), other
            )
            assert status == 403, out  # noqa: PLR2004
            # Sharing the folder or a workflow in it is refused for everyone.
            for who, share in (
                (CHECK_A, {"workflow": "smoke-example"}),
                (CHECK_A, {"folder": CHECK_FOLDER}),
            ):
                status, out = await _call(
                    r,
                    "POST",
                    "/shares",
                    _headers(who, *AUTHOR, write=True),
                    share | {"kind": "person", "subject": "P-st", "level": "run"},
                )
                assert (status, out["code"]) == (403, "FLOW-ACCESS-CHECK-FOLDER"), out
            # A revoked grant ends the right with the next request.
            await r.api.access.revoke_check(SubjectKind.PERSON, "P-ca", "dev", actor="rig")
            status, _ = await _call(
                r, "GET", "/workflows/smoke-example", _headers(CHECK_A, *AUTHOR)
            )
            assert status == 404  # noqa: PLR2004

    run(body())


def test_every_write_in_the_check_folder_is_audited_with_its_kind(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            bodies = [json.loads(row["body"]) for row in rows]
            entries = [(b["action"], b["object"], b) for b in bodies]
            saved = [e for e in entries if e[1] == "smoke-example"]
            assert saved, entries
            assert all(e[2].get("detail", {}).get("folder_kind") == "check" for e in saved), saved
            grants = [e for e in entries if e[0].startswith("check_grant.")]
            assert [(e[0], e[2]["detail"]["subject"]) for e in grants] == [
                ("check_grant.granted", "P-ca")
            ]
            visible = [e for e in entries if e[1] == "visible"]
            assert visible
            assert all("folder_kind" not in e[2].get("detail", {}) for e in visible)

    run(body())


# -- hidden --------------------------------------------------------------------------


def test_library_find_inventory_and_start_page_leave_the_folder_out(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            for headers in (
                auth("flow-admin", sub="adm"),
                _headers(CHECK_A, *AUTHOR),
                _headers(CHECK_B, *AUTHOR),
            ):
                for query in ("", "?q=rechnung", f"?folder={CHECK_FOLDER}", "?status=draft"):
                    status, out = await _library(r, headers, query)
                    assert status == 200, out  # noqa: PLR2004
                    assert "smoke-example" not in [w["workflow"] for w in out["workflows"]]
                    assert CHECK_FOLDER not in out["folders"]
                status, out = await _call(r, "GET", "/find/workflows?purpose=rechnung", headers)
                assert status == 200, out  # noqa: PLR2004
                assert "smoke-example" not in json.dumps(out)
            status, out = await _call(r, "GET", "/inventory", auth("flow-admin", sub="adm"))
            assert status == 200, out  # noqa: PLR2004
            assert [i["id"] for i in out["items"]] == ["flow:workflow:visible"]
            status, out = await _call(
                r, "GET", "/admin/service-accounts", auth("flow-admin", sub="adm")
            )
            assert status == 200, out  # noqa: PLR2004
            assert "smoke-example" not in json.dumps(out)

    run(body())


def test_only_administrators_list_the_check_folder_on_request(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            status, out = await _library(r, auth("flow-admin", sub="adm"), "?include_check=true")
            assert status == 200, out  # noqa: PLR2004
            item = next(w for w in out["workflows"] if w["workflow"] == "smoke-example")
            assert (item["folder"], item["check"]) == (CHECK_FOLDER, True)
            assert CHECK_FOLDER in out["folders"]
            assert "visible" in [w["workflow"] for w in out["workflows"]]
            status, out = await _library(
                r, auth("flow-admin", sub="adm"), f"?include_check=true&folder={CHECK_FOLDER}"
            )
            assert [w["workflow"] for w in out["workflows"]] == ["smoke-example"]
            # A check person never lists it, not even with the realm role
            # flow-admin: the check identity acts in the check folder only.
            for headers in (
                _headers(CHECK_A, *AUTHOR),
                _headers(CHECK_A, "flow-admin"),
                _headers(CHECK_B, "flow-admin"),
                auth("flow-auditor", sub="aud"),
            ):
                status, out = await _library(r, headers, "?include_check=true")
                assert (status, out["code"]) == (403, "FLOW-ACCESS-NO-ROLE"), out
            status, out = await _library(r, auth("flow-admin", sub="adm"), "?include_check=yes")
            assert (status, out["code"]) == (400, "FLOW-API-INVALID-REQUEST"), out

    run(body())


async def _connection(pool: asyncpg.Pool, name: str, folder: str) -> None:
    await pool.execute(
        "INSERT INTO flow_api.connections (name, version, contract, provider, effect, hosts,"
        " data_class, folder, state, created_by) VALUES ($1, 1, 'crm@1', 'http', 'read',"
        " '{crm.example}', 'internal', $2, 'approved', 'rig')",
        name,
        folder,
    )


def test_counts_leave_the_check_folder_out(dsn: str) -> None:  # noqa: F811
    op = next(op for op in OPERATIONS if op.name == "inventory_counts")
    assert (op.method, op.path, op.writes) == ("GET", "/inventory/counts", False)

    async def body() -> None:
        async with api_rig(dsn) as r:
            pool = r.env.pool
            for pid in ("P-p1", "P-p2"):
                await pool.execute(
                    "INSERT INTO flow_directory.persons (person_id, external_id, user_name,"
                    " active, source) VALUES ($1, $1, $1, true, 'idp')",
                    pid,
                )
            await r.apply(_definition("visible", "a"), state="active")
            await _connection(pool, "crm", "/")
            status, before = await _call(
                r, "GET", "/inventory/counts", auth("flow-admin", sub="adm")
            )
            assert status == 200, before  # noqa: PLR2004
            assert before == {"persons": 2, "workflows": 1, "connections": 1}
            await _setup(r)
            # A connection of the smoke in the check folder does not count.
            await _connection(pool, "smoke-crm", CHECK_FOLDER)
            # A check person in the directory does not count as a person.
            await pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name,"
                " active, source) VALUES ('P-ca', 'P-ca', 'ca', true, 'idp')"
            )
            for headers in (auth("flow-admin", sub="adm"), _headers(CHECK_A, *AUTHOR)):
                status, after = await _call(r, "GET", "/inventory/counts", headers)
                assert (status, after) == (200, before), after
            for headers in (_headers(STRANGER, *AUTHOR), auth("flow-auditor", sub="aud")):
                status, out = await _call(r, "GET", "/inventory/counts", headers)
                assert (status, out["code"]) == (403, "FLOW-ACCESS-NO-ROLE"), out
            status, out = await _call(
                r, "GET", "/inventory/counts?module=x", auth("flow-admin", sub="adm")
            )
            assert status == 400, out  # noqa: PLR2004

    run(body())
