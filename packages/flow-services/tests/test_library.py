"""FL-03: the library of workflows and sharing (FLO-03-A1 … A5; ADR 0156).

The first part needs no database. The API part needs ``FLOW_TEST_DSN``
(``make test-db``). Its persons are not in the rig's group that owns the
root, so only their own bindings and shares decide.
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import (
    FolderRole,
    Principal,
    Share,
    ShareLevel,
    SubjectKind,
    Target,
)
from papaia_flow_services import library
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.guard import Guard
from papaia_flow_services.library import LibraryError, Query
from papaia_flow_services.problems import ApiError
from papaia_flow_services.service_accounts import ServiceAccountRights

NOW = dt.datetime(2026, 11, 22, 12, tzinfo=dt.UTC)


# -- without a database ----------------------------------------------------------------


def test_library_operations_name_an_action_and_writes_are_bounded() -> None:
    ops = {op.name: op for op in OPERATIONS}
    for name in ("list_library", "list_shares", "create_share", "revoke_share", "move_workflow"):
        assert ops[name].action is not None, name
    assert ops["create_share"].writes
    assert ops["move_workflow"].writes
    assert ops["revoke_share"].writes


def test_query_is_checked_at_the_boundary() -> None:
    assert library.parse_query({}) == Query()
    assert library.parse_query(
        {"q": " Rechnung ", "status": "active", "trigger": "manual", "folder": "/a", "limit": "5"}
    ) == Query("Rechnung", "active", "manual", "/a", 5)
    for bad in (
        {"sort": "title"},
        {"status": "deleted"},
        {"q": "x" * 201},
        {"trigger": "Manual; drop"},
        {"folder": "a"},
        {"limit": "0"},
        {"limit": "501"},
        {"limit": "-1"},
    ):
        with pytest.raises(LibraryError):
            library.parse_query(bad)


@pytest.mark.parametrize(
    ("deployment", "release", "status"),
    [
        ("draft", None, "draft"),
        ("draft", "submitted", "in_review"),
        ("draft", "approved", "approved"),
        ("draft", "rejected", "rejected"),
        ("active", "active", "active"),
        ("active", "submitted", "in_review"),
        ("retired", "superseded", "archived"),
    ],
)
def test_status_labels(deployment: str, release: str | None, status: str) -> None:
    assert library.status_of(deployment, release) == status


def _item(**kw: Any) -> dict[str, Any]:
    dep = {"workflow": "invoice-check", "folder": "finance/in"}
    data = {
        "metadata": {"title": "Rechnung prüfen", "description": "Eingang von Lieferanten"},
        "spec": {"triggers": [{"id": "t", "type": "manual@1"}, {"id": "f", "type": "form@1"}]},
    }
    return library.entry(dep, data, status="active", owner="P-anna", last_run=None) | kw


def test_entry_names_the_columns_of_the_library() -> None:
    assert _item() == {
        "workflow": "invoice-check",
        "title": "Rechnung prüfen",
        "description": "Eingang von Lieferanten",
        "icon": "flow",
        "status": "active",
        "triggers": ["manual@1", "form@1"],
        "last_run": None,
        "owner": "P-anna",
        "folder": "/finance/in",
        "tags": [],
    }


def test_entry_carries_the_symbol_of_the_workflow() -> None:
    dep = {"workflow": "invoice-check", "folder": "finance"}
    data = {"metadata": {"title": "Rechnung prüfen", "icon": "file-text"}, "spec": {}}
    item = library.entry(dep, data, status="draft", owner="P-anna", last_run=None)
    assert item["icon"] == "file-text"


@pytest.mark.parametrize(
    ("query", "hit"),
    [
        (Query(), True),
        (Query(q="RECHNUNG"), True),
        (Query(q="lieferanten"), True),
        (Query(q="Urlaub"), False),
        (Query(status="active"), True),
        (Query(status="draft"), False),
        (Query(trigger="manual"), True),
        (Query(trigger="form@1"), True),
        (Query(trigger="schedule"), False),
        (Query(folder="/finance"), True),
        (Query(folder="/fin"), False),
    ],
)
def test_search_and_filters(query: Query, hit: bool) -> None:
    assert library.matches(_item(), query) is hit


def test_share_body_is_checked_and_unknown_fields_are_refused() -> None:
    share = library.parse_share(
        {"workflow": "x", "kind": "group", "subject": "/sales", "level": "run"}, "dev", NOW
    )
    assert (share.kind, share.level, share.workflow, share.until) == (
        SubjectKind.GROUP,
        ShareLevel.RUN,
        "x",
        None,
    )
    until = library.parse_share(
        {
            "folder": "/a",
            "kind": "person",
            "subject": "P-cem",
            "level": "edit",
            "until": "2026-12-31T23:59:59+01:00",
        },
        "dev",
        NOW,
    ).until
    assert until == dt.datetime(2026, 12, 31, 22, 59, 59, tzinfo=dt.UTC)
    base = {"workflow": "x", "kind": "person", "subject": "P-cem", "level": "run"}
    for bad in (
        base | {"role": "owner"},
        base | {"level": "owner"},
        base | {"kind": "service"},
        base | {"subject": 7},
        base | {"until": "2026-12-31"},
        base | {"until": "tomorrow"},
        base | {"until": "2099-01-01T00:00:00+00:00"},
        base | {"folder": "/a"},
    ):
        with pytest.raises(LibraryError):
            library.parse_share(bad, "dev", NOW)


def test_an_ended_share_answers_with_its_own_code() -> None:
    ended = Share(
        SubjectKind.PERSON,
        "P-cem",
        ShareLevel.RUN,
        "dev",
        workflow="x",
        until=NOW - dt.timedelta(minutes=1),
    )
    cem = Principal(
        subject="cem", person_id="P-cem", roles=frozenset({"flow-user"}), shares=(ended,)
    )
    guard = Guard(cem, "dev", NOW)
    with pytest.raises(ApiError) as caught:
        guard.visible(Action.VIEW_WORKFLOW, Target(folder="/a", environment="dev", workflow="x"))
    assert (caught.value.code, caught.value.status) == ("FLOW-ACCESS-SHARE-EXPIRED", 403)
    # Somebody who never had a share learns nothing.
    stranger = Guard(
        Principal(subject="d", person_id="P-dora", roles=frozenset({"flow-user"})), "dev", NOW
    )
    with pytest.raises(ApiError) as caught:
        stranger.visible(Action.VIEW_WORKFLOW, Target(folder="/a", environment="dev", workflow="x"))
    assert caught.value.code == "FLOW-API-NOT-FOUND"


# -- over the API (FLOW_TEST_DSN) -----------------------------------------------------

ANNA = {"sub": "anna", "groups": ()}
CEM = {"sub": "cem", "groups": ("/sales/team",)}
DORA = {"sub": "dora", "groups": ("/hr",)}


def _definition(name: str, folder: str, title: str, trigger: str = "manual@1") -> str:
    text = HELLO.replace("name: hello", f"name: {name}\n  title: {title}")
    text = text.replace("folder: demo", f"folder: {folder}")
    return text.replace("type: manual@1", f"type: {trigger}")


def _headers(who: dict[str, Any], *roles: str, write: bool = False) -> dict[str, str]:
    return auth(
        *roles, sub=who["sub"], groups=who["groups"], key=str(uuid.uuid4()) if write else None
    )


async def _call(
    r: ApiRig, method: str, path: str, headers: dict[str, str], body: Any = None
) -> tuple[int, Any]:
    resp = await r.http.request(method, PREFIX + path, json=body, headers=headers)
    return resp.status_code, json.loads(resp.text)


async def _admin(r: ApiRig, path: str, body: Any) -> Any:
    status, out = await _call(
        r, "POST", path, auth("flow-admin", sub="adm", key=str(uuid.uuid4())), body
    )
    assert status in {200, 201}, out
    return out


async def _library(r: ApiRig, who: dict[str, Any], query: str = "", *roles: str) -> list[str]:
    status, out = await _call(
        r, "GET", "/library" + query, _headers(who, *(roles or ("flow-user",)))
    )
    assert status == 200, out  # noqa: PLR2004
    return sorted(w["workflow"] for w in out["workflows"])


async def _setup(r: ApiRig) -> None:
    """Folders a, b, c; Anna owns a and b; c has two other owners. Thirty
    drafts, ten per folder; x is active in a."""
    for path in ("/a", "/b", "/c"):
        await _admin(r, "/access/folders", {"path": path})
    access = r.api.access
    for folder in ("/a", "/b"):
        await access.bind(SubjectKind.PERSON, "P-anna", folder, FolderRole.OWNER, "dev", "rig")
    # Anna may name the service account of the test workflows (ADR 0152).
    await ServiceAccountRights(r.env.pool).grant(
        "svc-flow-demo", "use", "person", "P-anna", "dev", actor="rig"
    )
    for owner in ("P-o1", "P-o2"):
        await access.bind(SubjectKind.PERSON, owner, "/c", FolderRole.OWNER, "dev", "rig")
    for folder in ("a", "b", "c"):
        for i in range(10):
            title = f"Rechnung {folder}{i}" if i % 2 else f"Urlaub {folder}{i}"
            trigger = "form@1" if i == 3 else "manual@1"  # noqa: PLR2004
            text = _definition(f"{folder}-{i}", folder, title, trigger)
            await r.apply(text, state="draft")
    await r.apply(_definition("x", "a", "Auftrag X"), state="active")


def test_library_shows_only_the_folders_of_the_person(dsn: str) -> None:  # noqa: F811
    """FLO-03-A1."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            seen = await _library(r, ANNA, "", "flow-author")
            assert len(seen) == 21  # noqa: PLR2004 - ten in a, ten in b, and x
            assert not [w for w in seen if w.startswith("c-")]
            status, out = await _call(r, "GET", "/library", _headers(ANNA, "flow-author"))
            item = next(w for w in out["workflows"] if w["workflow"] == "x")
            assert {k: item[k] for k in ("status", "owner", "folder", "triggers")} == {
                "status": "active",
                "owner": "P-adm",
                "folder": "/a",
                "triggers": ["manual@1"],
            }
            assert "last_run" in item
            # The owner by the display name of the directory only: never the user
            # name, never a display name holding a mail address.
            assert item["owner_name"] == ""
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source, display_name) VALUES ('P-adm', 'P-adm', 'admin@example.test', true,"
                " 'idp', 'admin@example.test')"
            )
            status, out = await _call(r, "GET", "/library", _headers(ANNA, "flow-author"))
            item = next(w for w in out["workflows"] if w["workflow"] == "x")
            assert item["owner_name"] == ""
            assert "admin@example.test" not in json.dumps(out)
            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET display_name = 'Ada Admin'"
                " WHERE person_id = 'P-adm'"
            )
            status, out = await _call(r, "GET", "/library", _headers(ANNA, "flow-author"))
            item = next(w for w in out["workflows"] if w["workflow"] == "x")
            assert (item["owner"], item["owner_name"]) == ("P-adm", "Ada Admin")
            assert out["folders"] == ["/a", "/b"]
            hits = await _library(r, ANNA, "?q=rechnung&status=draft&folder=/a", "flow-author")
            assert hits == ["a-1", "a-3", "a-5", "a-7", "a-9"]
            assert await _library(r, ANNA, "?trigger=form", "flow-author") == ["a-3", "b-3"]
            status, out = await _call(
                r, "GET", "/library?sort=title", _headers(ANNA, "flow-author")
            )
            assert (status, out["code"]) == (400, "FLOW-API-INVALID-REQUEST")

    run(body())


def test_shared_workflow_runs_but_does_not_open_for_editing(dsn: str) -> None:  # noqa: F811
    """FLO-03-A2, and the test of the ticket: visible to the group member only."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            assert await _library(r, CEM) == []
            share = {"workflow": "x", "kind": "group", "subject": "/sales/team", "level": "run"}
            status, out = await _call(
                r, "POST", "/shares", _headers(ANNA, "flow-author", write=True), share
            )
            assert status == 201, out  # noqa: PLR2004
            assert await _library(r, CEM) == ["x"]
            assert await _library(r, DORA) == []
            status, out = await _call(
                r, "POST", "/runs", _headers(CEM, "flow-user", write=True), {"workflow": "x"}
            )
            assert status == 201, out  # noqa: PLR2004
            draft = {"definition": _definition("x", "a", "Auftrag X geändert"), "state": "draft"}
            for roles in (("flow-user",), ("flow-user", "flow-author")):
                status, out = await _call(
                    r, "POST", "/workflows", _headers(CEM, *roles, write=True), draft
                )
                assert status == 403, out  # noqa: PLR2004
            rows = await r.env.pool.fetch(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb ->> 'action' = 'share.created'"
            )
            entry = json.loads(rows[0]["body"])
            assert (len(rows), entry["object"], entry["actor"], entry["detail"]["level"]) == (
                1,
                "x",
                "P-anna",
                "run",
            )

    run(body())


def test_a_share_with_a_group_nobody_is_known_in_says_so(dsn: str) -> None:  # noqa: F811
    """A share with a group stands, and the answer says when the directory
    knows no member of it; a directory without persons says nothing."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            await r.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/c", FolderRole.EDITOR, "dev", "rig"
            )

            async def shared(group: str) -> dict[str, object]:
                share = {"folder": "/c", "kind": "group", "subject": group, "level": "run"}
                fresh = _headers(ANNA, "flow-author", write=True)
                status, out = await _call(r, "POST", "/shares", fresh, share)
                assert status == 201, out  # noqa: PLR2004
                return dict(out)

            await r.env.sql("DELETE FROM flow_directory.memberships")
            await r.env.sql("DELETE FROM flow_directory.persons")
            assert "nobody_known" not in await shared("/sales/empty")
            await r.env.sql(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source) VALUES ('P-lea', 'P-lea', 'P-lea', true, 'idp')"
                " ON CONFLICT DO NOTHING"
            )
            # Persons, but no group at all: the hint is as true.
            assert (await shared("/sales/leads"))["nobody_known"] is True
            await r.env.sql(
                "INSERT INTO flow_directory.memberships (person_id, group_name)"
                " VALUES ('P-lea', '/sales/leads')"
            )
            assert "nobody_known" not in await shared("/sales/leads")
            assert (await shared("/sales/typo"))["nobody_known"] is True

    run(body())


def test_nobody_grants_review_without_holding_it(dsn: str) -> None:  # noqa: F811
    """FLO-03-A3."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            await r.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/c", FolderRole.EDITOR, "dev", "rig"
            )
            share = {"folder": "/c", "kind": "person", "subject": "P-cem", "level": "review"}
            headers = _headers(ANNA, "flow-author", write=True) | {"Accept-Language": "de"}
            status, out = await _call(r, "POST", "/shares", headers, share)
            assert (status, out["code"]) == (403, "FLOW-ACCESS-SHARE-BEYOND-OWN")
            assert "Sie können kein Recht vergeben, das Sie selbst nicht haben." in json.dumps(
                out, ensure_ascii=False
            )
            share["level"] = "edit"
            status, out = await _call(
                r, "POST", "/shares", _headers(ANNA, "flow-author", write=True), share
            )
            assert status == 201, out  # noqa: PLR2004

    run(body())


def test_ended_share_refuses_the_start_and_leaves_the_library(dsn: str) -> None:  # noqa: F811
    """FLO-03-A4: the end of the share passed by the clock of the rig."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=1)).isoformat()
            share = {"workflow": "x", "kind": "person", "subject": "P-cem", "level": "run"}
            share["until"] = until
            status, out = await _call(
                r, "POST", "/shares", _headers(ANNA, "flow-author", write=True), share
            )
            assert status == 201, out  # noqa: PLR2004
            assert await _library(r, CEM) == ["x"]
            await r.env.pool.execute(
                "UPDATE flow_access.shares SET until = clock_timestamp() - interval '1 second'"
            )
            status, out = await _call(
                r, "POST", "/runs", _headers(CEM, "flow-user", write=True), {"workflow": "x"}
            )
            assert (status, out["code"]) == (403, "FLOW-ACCESS-SHARE-EXPIRED")
            assert await _library(r, CEM) == []

    run(body())


def test_duplicate_move_and_archive(dsn: str) -> None:  # noqa: F811
    """FLO-03-A5."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.export_key = Ed25519PrivateKey.generate()  # a clone is a signed bundle
            anna = _headers(ANNA, "flow-author", write=True)
            status, out = await _call(r, "POST", "/workflows/x/clone", anna, {"new_name": "x-copy"})
            assert status == 201, out  # noqa: PLR2004
            copy = await r.api.deployments.history("x-copy")
            assert [d["state"] for d in copy] == ["draft"]
            # Move a-0 from a to b; Dora gets the rights of b by a binding of b
            # (a shared folder has two owners, 3.3).
            await r.api.access.bind(
                SubjectKind.PERSON, "P-o3", "/b", FolderRole.OWNER, "dev", "rig"
            )
            await r.api.access.bind(
                SubjectKind.PERSON, "P-dora", "/b", FolderRole.VIEWER, "dev", "rig"
            )
            assert "a-0" not in await _library(r, DORA)
            status, out = await _call(
                r,
                "POST",
                "/workflows/a-0/move",
                _headers(ANNA, "flow-author", write=True),
                {"folder": "/b"},
            )
            assert (status, out.get("folder")) == (201, "b"), out
            assert "a-0" in await _library(r, DORA)
            # Nobody moves into a folder without their own right to edit there.
            status, out = await _call(
                r,
                "POST",
                "/workflows/a-1/move",
                _headers(ANNA, "flow-author", write=True),
                {"folder": "/c/none"},
            )
            assert status == 404, out  # noqa: PLR2004
            await _admin(r, "/access/folders", {"path": "/d"})
            status, out = await _call(
                r,
                "POST",
                "/workflows/a-1/move",
                _headers(ANNA, "flow-author", write=True),
                {"folder": "/d"},
            )
            assert (status, out["code"]) == (403, "FLOW-ACCESS-NO-BINDING")
            # A share of the workflow never moves it out of the owner's folder:
            # Cem holds "edit" on a-2 and is editor of /d, but not of /a.
            share = {"workflow": "a-2", "kind": "person", "subject": "P-cem", "level": "edit"}
            status, out = await _call(
                r, "POST", "/shares", _headers(ANNA, "flow-author", write=True), share
            )
            assert status == 201, out  # noqa: PLR2004
            for subject, role in (
                ("P-o4", FolderRole.OWNER),
                ("P-o5", FolderRole.OWNER),
                ("P-cem", FolderRole.EDITOR),
            ):
                await r.api.access.bind(SubjectKind.PERSON, subject, "/d", role, "dev", "rig")
            await ServiceAccountRights(r.env.pool).grant(
                "svc-flow-demo", "use", "person", "P-cem", "dev", actor="rig"
            )
            status, out = await _call(
                r,
                "POST",
                "/workflows/a-2/move",
                _headers(CEM, "flow-author", write=True),
                {"folder": "/d"},
            )
            assert (status, out["code"]) == (403, "FLOW-ACCESS-NO-BINDING")
            assert [d["folder"] for d in await r.api.deployments.history("a-2")] == ["a"]
            # Archive: retired, no run starts any more.
            await r.api.access.bind(
                SubjectKind.PERSON, "P-op", "/", FolderRole.RUNNER, "dev", "rig"
            )
            status, out = await _call(
                r,
                "POST",
                "/workflows/x/retire",
                auth("flow-operator", sub="op", groups=(), key=str(uuid.uuid4())),
                {"reason": "replaced"},
            )
            assert status == 200, out  # noqa: PLR2004
            status, out = await _call(
                r,
                "POST",
                "/runs",
                auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
                {"workflow": "x"},
            )
            assert out["code"] == "FLOW-API-NOT-ACTIVE", out

    run(body())


def test_a_share_never_saves_a_draft_into_another_folder(dsn: str) -> None:  # noqa: F811
    """ADR 0156, points 3 and 8: a draft save that names another folder is a
    move; a share of the workflow counts only while the folder stays."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _setup(r)
            await _admin(r, "/access/folders", {"path": "/d"})
            # Cem holds "edit" on a-2 (in /a) and is editor of /d, not of /a.
            share = {"workflow": "a-2", "kind": "person", "subject": "P-cem", "level": "edit"}
            status, out = await _call(
                r, "POST", "/shares", _headers(ANNA, "flow-author", write=True), share
            )
            assert status == 201, out  # noqa: PLR2004
            for subject, role in (
                ("P-o4", FolderRole.OWNER),
                ("P-o5", FolderRole.OWNER),
                ("P-cem", FolderRole.EDITOR),
            ):
                await r.api.access.bind(SubjectKind.PERSON, subject, "/d", role, "dev", "rig")
            await ServiceAccountRights(r.env.pool).grant(
                "svc-flow-demo", "use", "person", "P-cem", "dev", actor="rig"
            )
            cem = _headers(CEM, "flow-author", write=True)
            moved = {"definition": _definition("a-2", "d", "Urlaub a2"), "state": "draft"}
            status, out = await _call(r, "POST", "/workflows", cem, moved)
            assert (status, out["code"]) == (403, "FLOW-ACCESS-NO-BINDING")
            assert [d["folder"] for d in await r.api.deployments.history("a-2")] == ["a"]
            # In the folder it lives in, the share lets Cem save the draft.
            kept = {"definition": _definition("a-2", "a", "Urlaub a2 neu"), "state": "draft"}
            status, out = await _call(
                r, "POST", "/workflows", _headers(CEM, "flow-author", write=True), kept
            )
            assert (status, out.get("folder")) == (201, "a"), out
            folders = [d["folder"] for d in await r.api.deployments.history("a-2")]
            assert folders == ["a", "a"]

    run(body())


def test_the_labels_of_a_workflow_are_its_tags_and_filter_the_library() -> None:
    """Tags (#63): a label without a value is a tag, one with a value names both."""
    dep = {"workflow": "invoice-check", "folder": "finance/in"}
    data = {"metadata": {"labels": {"Finanzen": "", "team": "Einkauf", "eilig": "true"}}}
    item = library.entry(dep, data, status="active", owner="P-anna", last_run=None)
    assert item["tags"] == ["eilig", "Finanzen", "team: Einkauf"]
    assert library.matches(item, library.parse_query({"tag": "finanzen"}))
    assert library.matches(item, library.parse_query({"tag": "team: einkauf"}))
    assert not library.matches(item, library.parse_query({"tag": "team"}))
    assert not library.matches(_item(), library.parse_query({"tag": "finanzen"}))
    with pytest.raises(LibraryError):
        library.parse_query({"tag": "x" * 101})
