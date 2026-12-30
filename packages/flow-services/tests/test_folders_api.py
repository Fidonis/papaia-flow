"""Folders as the console offers them (ADR 0210).

* ``GET /folders``: folders to create workflows in or to see, by bindings of
  the person and of their groups, inherited down the tree; never the root
  and never the check folder.
* ``PUT /access/folders/title``: the display name, for the owner of the
  folder only, with one entry ``folder.titled``; the path stays.
* ``metadata.folder`` names a folder that exists; a clone takes the folder
  as move does (``/a/b``) or as the definition does (``a/b``).
* The default folder (ADR 0175) is chosen among the folders to create in,
  group bindings included.

The first part needs no database; the rest needs ``FLOW_TEST_DSN``
(``make test-db``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from api_support import HELLO, ApiRig, add_folders, api_rig, auth
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.service_accounts import ServiceAccountRights

# Cem gets his rights through the group /sales/team only. Dora is the only
# owner of /hr, a user: she sees it but creates nothing. The administrator
# owns the root through the rig's group.
CEM = {"sub": "cem", "groups": ("/sales/team",)}
DORA = {"sub": "dora", "groups": ()}


def _headers(who: dict[str, Any], *roles: str, write: bool = False) -> dict[str, str]:
    return auth(
        *roles, sub=who["sub"], groups=who["groups"], key=str(uuid.uuid4()) if write else None
    )


async def _call(
    r: ApiRig, method: str, path: str, headers: dict[str, str], body: Any = None
) -> tuple[int, Any]:
    resp = await r.http.request(method, PREFIX + path, json=body, headers=headers)
    return resp.status_code, json.loads(resp.text)


def _admin(write: bool = False) -> dict[str, str]:
    return auth("flow-admin", sub="adm", key=str(uuid.uuid4()) if write else None)


async def _folders(r: ApiRig, headers: dict[str, str], purpose: str = "") -> dict[str, Any]:
    query = f"?for={purpose}" if purpose else ""
    status, out = await _call(r, "GET", "/folders" + query, headers)
    assert status == 200, out  # noqa: PLR2004
    return dict(out)


def _paths(out: dict[str, Any]) -> list[str]:
    return [f["path"] for f in out["folders"]]


async def _tree(r: ApiRig) -> None:
    for path in ("/vertrieb", "/vertrieb/angebote", "/hr", "/leer"):
        status, out = await _call(r, "POST", "/access/folders", _admin(write=True), {"path": path})
        assert status == 201, out  # noqa: PLR2004
    access = r.api.access
    # A shared folder has two owners (3.3); Dora owns /hr alone.
    for owner in ("P-o1", "P-o2"):
        await access.bind(SubjectKind.PERSON, owner, "/vertrieb", FolderRole.OWNER, "dev", "t")
    await access.bind(SubjectKind.GROUP, "/sales/team", "/vertrieb", FolderRole.EDITOR, "dev", "t")
    await access.bind(SubjectKind.PERSON, "P-dora", "/hr", FolderRole.OWNER, "dev", "t")
    await ServiceAccountRights(r.env.pool).grant(
        "svc-flow-demo", "use", "group", "/sales/team", "dev", actor="t"
    )


# -- without a database ----------------------------------------------------------------


def test_the_folder_routes_name_an_action_and_only_the_title_writes() -> None:
    ops = {op.name: op for op in OPERATIONS}
    listing, title = ops["list_folders"], ops["set_folder_title"]
    assert (listing.method, listing.path, listing.action) == (
        "GET",
        "/folders",
        Action.VIEW_WORKFLOW,
    )
    assert not listing.writes
    assert (title.method, title.path, title.action) == (
        "PUT",
        "/access/folders/title",
        Action.MANAGE_BINDINGS,
    )
    assert title.writes


# -- with a database -------------------------------------------------------------------


def test_folders_to_create_in_come_from_group_bindings_and_inheritance(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, folders=False) as r:
            await _tree(r)
            cem = _headers(CEM, "flow-author")
            created = await _folders(r, cem, "create")
            # The group binding on /vertrieb reaches the folder below it.
            assert _paths(created) == ["/vertrieb", "/vertrieb/angebote"]
            first = created["folders"][0]
            assert first == {
                "path": "/vertrieb",
                "title": None,
                "parent": "/",
                "depth": 1,
                "may_create": True,
                "may_manage": False,
                "private": False,
            }
            assert created["default_folder"] is None
            assert created["may_create_top"] is False
            # A user sees, but creates nowhere; a person binding alone is private.
            dora = _headers(DORA, "flow-user")
            seen = await _folders(r, dora)
            assert _paths(seen) == ["/hr"]
            assert seen["folders"][0]["may_create"] is False
            assert seen["folders"][0]["private"] is True
            # Dora is not told her own name; the administration is told whose it is.
            assert "holder" not in seen["folders"][0]
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons"
                " (person_id, external_id, user_name, active, source, display_name)"
                " VALUES ('P-dora', 'P-dora', 'dora', true, 'idp', 'Dora Beispiel')"
            )
            hr = {f["path"]: f for f in (await _folders(r, _admin()))["folders"]}["/hr"]
            assert hr["holder"] == {"id": "P-dora", "name": "Dora Beispiel"}
            # A shared folder names no holder.
            assert (
                "holder"
                not in {f["path"]: f for f in (await _folders(r, _admin()))["folders"]}["/vertrieb"]
            )
            assert _paths(await _folders(r, dora, "create")) == []
            status, out = await _call(r, "GET", "/folders?for=edit", dora)
            assert (status, out["code"]) == (400, "FLOW-API-INVALID-REQUEST")

    run(body())


def test_the_root_and_the_check_folder_are_never_listed(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, folders=False) as r:
            await _tree(r)
            admin = await _folders(r, _admin())
            paths = _paths(admin)
            assert "/" not in paths
            assert not [p for p in paths if p.startswith("/pruefordner")]
            assert {"/hr", "/leer", "/vertrieb", "/vertrieb/angebote"} <= set(paths)
            assert admin["may_create_top"] is True
            assert all(f["may_manage"] for f in admin["folders"])

    run(body())


def test_the_default_folder_offers_group_folders_but_never_the_root(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, folders=False) as r:
            await _tree(r)
            cem = _headers(CEM, "flow-author", write=True)
            status, out = await _call(
                r, "PUT", "/me/workflow-settings", cem, {"default_folder": "/vertrieb/angebote"}
            )
            assert status == 200, out  # noqa: PLR2004
            listed = await _folders(r, _headers(CEM, "flow-author"), "create")
            assert listed["default_folder"] == "/vertrieb/angebote"
            for refused in ("/", "/hr", "/pruefordner"):
                status, out = await _call(
                    r,
                    "PUT",
                    "/me/workflow-settings",
                    _headers(CEM, "flow-author", write=True),
                    {"default_folder": refused},
                )
                assert status == 422, (refused, out)  # noqa: PLR2004
            # Without the right any more, the stored value is not named.
            [binding] = [
                b for b in await r.api.access.listing("/vertrieb", "dev") if b["kind"] == "group"
            ]
            await r.api.access.revoke(int(str(binding["id"])), actor="t")
            assert (await _folders(r, _headers(CEM, "flow-author")))["default_folder"] is None

    run(body())


def test_the_title_is_set_by_the_owner_only_and_leaves_an_entry(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, folders=False) as r:
            await _tree(r)
            wanted = {"path": "/vertrieb", "title": "Vertrieb  und   Marketing"}
            # An editor of the folder does not rename it.
            status, out = await _call(
                r,
                "PUT",
                "/access/folders/title",
                _headers(CEM, "flow-author", write=True),
                wanted,
            )
            assert status == 403, out  # noqa: PLR2004
            status, out = await _call(r, "PUT", "/access/folders/title", _admin(True), wanted)
            assert (status, out) == (200, {"path": "/vertrieb", "title": "Vertrieb und Marketing"})
            listed = await _folders(r, _headers(CEM, "flow-author"))
            assert listed["folders"][0]["title"] == "Vertrieb und Marketing"
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            [entry] = [
                b for b in (json.loads(x["body"]) for x in rows) if b["action"] == "folder.titled"
            ]
            assert (entry["object"], entry["actor"]) == ("/vertrieb", "P-adm")
            assert entry["detail"] == {"before": None, "after": "Vertrieb und Marketing"}
            # Back to the segment; the path and its bindings stay.
            status, out = await _call(
                r, "PUT", "/access/folders/title", _admin(True), {"path": "/vertrieb", "title": ""}
            )
            assert (status, out["title"]) == (200, None)
            assert len(await r.api.access.bindings("/vertrieb", "dev")) == 3  # noqa: PLR2004
            for path, statuses in (
                # The check folder keeps its name: refused by the rights or by the store.
                ("/pruefordner", {403, 409}),
                ("/", {400}),
            ):
                status, out = await _call(
                    r, "PUT", "/access/folders/title", _admin(True), {"path": path, "title": "X"}
                )
                assert status in statuses, (path, out)
            # A missing folder: the code of a draft into a missing folder.
            status, out = await _call(
                r, "PUT", "/access/folders/title", _admin(True), {"path": "/nirgends", "title": "X"}
            )
            assert (status, out["code"]) == (422, "FLOW-API-FOLDER-UNKNOWN"), out
            assert (
                await r.env.pool.fetchval(
                    "SELECT title FROM flow_access.folders WHERE path = '/pruefordner'"
                )
                is None
            )
            status, out = await _call(
                r,
                "PUT",
                "/access/folders/title",
                _admin(True),
                {"path": "/hr", "title": "x" * 81},
            )
            assert status == 400, out  # noqa: PLR2004

    run(body())


def test_a_workflow_is_saved_into_an_existing_folder_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, folders=False) as r:
            await _tree(r)
            typo = HELLO.replace("folder: demo", "folder: vertrieb/angbote")
            cem = _headers(CEM, "flow-author", write=True)
            status, out = await _call(
                r, "POST", "/workflows", cem, {"definition": typo, "state": "draft"}
            )
            assert (status, out["code"]) == (422, "FLOW-API-FOLDER-UNKNOWN"), out
            assert await r.api.deployments.history("hello") == []
            # Out of reach, the refusal is the one of the rights: no word on
            # whether the folder exists.
            elsewhere = HELLO.replace("folder: demo", "folder: hr/geheim")
            status, out = await _call(
                r,
                "POST",
                "/workflows",
                _headers(CEM, "flow-author", write=True),
                {"definition": elsewhere, "state": "draft"},
            )
            assert status == 403, out  # noqa: PLR2004
            good = HELLO.replace("folder: demo", "folder: vertrieb/angebote")
            status, out = await _call(
                r,
                "POST",
                "/workflows",
                _headers(CEM, "flow-author", write=True),
                {"definition": good, "state": "draft"},
            )
            assert status == 201, out  # noqa: PLR2004

    run(body())


def test_a_clone_takes_the_folder_in_both_spellings_and_checks_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, folders=False) as r:
            await _tree(r)
            await add_folders(r.env.pool, ("/demo",))  # the folder of the workflow cloned
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.export_key = Ed25519PrivateKey.generate()  # a clone is a signed bundle
            await r.apply()
            for new_name, folder in (("hello-a", "/vertrieb"), ("hello-b", "vertrieb/angebote")):
                status, out = await _call(
                    r,
                    "POST",
                    "/workflows/hello/clone",
                    _admin(True),
                    {"new_name": new_name, "folder": folder},
                )
                assert status == 201, out  # noqa: PLR2004
                [dep] = await r.api.deployments.history(new_name)
                assert dep["folder"] == folder.lstrip("/")
            status, out = await _call(
                r,
                "POST",
                "/workflows/hello/clone",
                _admin(True),
                {"new_name": "hello-c", "folder": "/nirgends"},
            )
            assert (status, out["code"]) == (422, "FLOW-API-FOLDER-UNKNOWN"), out

    run(body())


def test_a_library_row_says_whether_a_version_runs_also_during_a_review(
    dsn: str,  # noqa: F811
) -> None:
    """The note of the move dialog (ADR 0210): the active version keeps
    running while a newer one waits for its review; the status then reads
    in_review, so the row carries ``has_active`` of its own."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            await r.apply(HELLO.replace("name: hello", "name: entwurf"), state="draft")

            async def rows() -> dict[str, dict[str, Any]]:
                status, out = await _call(r, "GET", "/library", _admin())
                assert status == 200, out  # noqa: PLR2004
                return {row["workflow"]: row for row in out["workflows"]}

            listed = await rows()
            assert (listed["hello"]["status"], listed["hello"]["has_active"]) == ("active", True)
            draft = listed["entwurf"]
            assert (draft["status"], draft["has_active"]) == ("draft", False)
            changed = HELLO.replace("duration: 1h", "duration: 2h")
            status, out = await _call(
                r, "POST", "/releases", _admin(write=True), {"definition": changed}
            )
            assert status == 201, out  # noqa: PLR2004
            hello = (await rows())["hello"]
            assert (hello["status"], hello["has_active"]) == ("in_review", True)

    run(body())
