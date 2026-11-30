"""The editor's draft over the API: If-Match, the edit lock and the refusal
of a block the person may not use (FL-04 no. 9 and 14; FLO-04-A4, A8; ADR
0166).

The first part needs no database; the API part needs ``FLOW_TEST_DSN``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import block_catalogue
from papaia_flow_services.api import OPERATIONS, PREFIX

ANNA = "anna"
BEN = "ben"


def leave(title: str = "Urlaubsantrag", name: str = "leave") -> str:
    """A small valid definition; a new title makes a new version."""
    return (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        f"metadata: {{name: {name}, folder: demo, title: {title}}}\n"
        "spec:\n  data_class: internal\n  run_as: {mode: caller}\n"
        "  triggers: [{id: start, type: manual@1}]\n"
        "  steps: [{id: done, type: end@1, outcome: succeeded}]\n"
    )


def as_json(text: str) -> str:
    """The editor sends the definition as JSON text."""
    import yaml  # noqa: PLC0415 - test helper only

    return json.dumps(yaml.safe_load(text))


FILES = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: copy-files, folder: demo}
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers: [{id: start, type: manual@1}]
  steps:
    - id: write
      type: files/write_file@1
      connection: dev-files
      timeout: 30s
      input: {path: "out/a.txt", text: "hello"}
    - id: done
      type: end@1
      outcome: succeeded
"""


def test_the_routes_are_operations_with_their_rights() -> None:
    ops = {op.name: op for op in OPERATIONS}
    assert ops["get_draft"].action == ops["get_workflow"].action
    assert not ops["get_draft"].writes
    for name in ("save_draft", "take_edit_lock", "release_edit_lock"):
        assert ops[name].action == ops["apply_workflow"].action  # edit_draft
        assert ops[name].writes
        body = ops[name].body
        assert body is not None
        assert body["additionalProperties"] is False
    assert (ops["save_draft"].method, ops["save_draft"].path) == ("PUT", "/workflows/{name}/draft")


def test_the_catalogue_locks_the_blocks_of_an_integration_without_a_usable_connection() -> None:
    entries: list[dict[str, Any]] = [
        {"type": "files/write_file@1", "kind": "action", "origin": "provider", "provider": "files"},
        {"type": "files/new_file@1", "kind": "trigger", "origin": "provider", "provider": "files"},
        {
            "type": "crm/note@1",
            "kind": "action",
            "origin": "link",
            "provider": "crm",
            "addon": "K2",
        },
        {"type": "set@1", "kind": "action", "origin": "builtin"},
    ]
    through = {"files": {"dev-files"}, "crm": {"crm-eu", "crm-us"}}
    shown = block_catalogue.for_person(entries, through, lambda c: c == "crm-us")
    locked = {e["type"]: e.get("locked") for e in shown}
    assert locked["files/write_file@1"] == {
        "code": "FLOW-ACCESS-NO-USE-RIGHT",
        "reason": {"de": "Sie dürfen „files“ nicht nutzen.", "en": "You may not use “files”."},
    }
    assert locked["crm/note@1"] is None  # one usable connection is enough
    assert locked["files/new_file@1"] is None  # the release decides about triggers
    assert locked["set@1"] is None
    none = block_catalogue.for_person(entries, through, lambda _c: False)
    assert {e["type"]: e.get("locked", {}).get("reason", {}).get("en") for e in none}[
        "crm/note@1"
    ] == "You may not use “K2”."


# -- over the API ---------------------------------------------------------------------


def _headers(sub: str, extra: dict[str, str] | None = None, *, key: bool = True) -> dict[str, str]:
    return auth("flow-author", sub=sub, key=str(uuid.uuid4()) if key else None) | (extra or {})


async def save(r: ApiRig, sub: str, text: str, name: str = "leave", **tags: str) -> Any:
    return await r.http.put(
        f"{PREFIX}/workflows/{name}/draft",
        json={"definition": text},
        headers=_headers(sub, tags),
    )


async def lock(r: ApiRig, sub: str, name: str = "leave", release: bool = False) -> Any:
    path = f"{PREFIX}/workflows/{name}/edit-lock" + ("/release" if release else "")
    return await r.http.post(path, json={}, headers=_headers(sub))


async def read(r: ApiRig, sub: str, name: str = "leave") -> Any:
    return await r.http.get(f"{PREFIX}/workflows/{name}/draft", headers=_headers(sub, key=False))


async def chain(r: ApiRig) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(row["body"]) for row in rows]


def test_two_sessions_save_under_if_match_and_the_lock(dsn: str) -> None:  # noqa: F811
    """FLO-04-A8 and FL-04 no. 14: the lock names the editing person, a stale
    revision is a conflict, nothing is overwritten silently."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            # Anna creates the workflow in the editor: no revision yet.
            missing = await save(r, ANNA, as_json(leave()))
            assert (missing.status_code, missing.json()["code"]) == (
                428,
                "FLOW-DRAFT-PRECONDITION-REQUIRED",
            )
            created = await save(r, ANNA, as_json(leave()), **{"If-None-Match": "*"})
            assert created.status_code == 200, created.text
            first = created.json()["revision"]
            assert created.json()["etag"] == f'"{first}"'
            # Creating it again is a conflict: it exists now.
            again = await save(r, ANNA, as_json(leave()), **{"If-None-Match": "*"})
            assert (again.status_code, again.json()["code"]) == (412, "FLOW-DRAFT-CONFLICT")

            opened = await read(r, ANNA)
            assert opened.status_code == 200, opened.text
            draft = opened.json()
            assert (draft["revision"], draft["state"], draft["folder"]) == (first, "draft", "demo")
            assert draft["document"]["metadata"]["title"] == "Urlaubsantrag"
            assert draft["lock"]["mine"] is True  # the first save took it

            # Ben opens it while Anna edits: read only, named.
            seen = await read(r, BEN)
            assert (seen.json()["lock"]["mine"], seen.json()["lock"]["holder"]) == (False, "P-anna")
            refused = await lock(r, BEN)
            assert (refused.status_code, refused.json()["code"]) == (409, "FLOW-DRAFT-LOCKED")
            assert refused.json()["holder"] == "P-anna"
            blocked = await save(r, BEN, as_json(leave("Ben")), **{"If-Match": f'"{first}"'})
            assert (blocked.status_code, blocked.json()["code"]) == (409, "FLOW-DRAFT-LOCKED")
            # Not on the other draft route either.
            other = await r.http.post(
                PREFIX + "/workflows",
                json={"definition": leave("Ben"), "state": "draft"},
                headers=_headers(BEN),
            )
            assert (other.status_code, other.json()["code"]) == (409, "FLOW-DRAFT-LOCKED")

            # Anna saves under her revision; a malformed tag is refused.
            bad = await save(r, ANNA, as_json(leave("A2")), **{"If-Match": first})
            assert (bad.status_code, bad.json()["code"]) == (400, "FLOW-API-INVALID-REQUEST")
            saved = await save(r, ANNA, as_json(leave("A2")), **{"If-Match": f'"{first}"'})
            assert saved.status_code == 200, saved.text
            second = saved.json()["revision"]
            assert int(second) > int(first)

            # Anna leaves; Ben takes over and saves on the newest revision.
            left = await lock(r, ANNA, release=True)
            assert left.json()["released"] is True
            taken = await lock(r, BEN)
            assert taken.status_code == 200, taken.text
            assert taken.json()["lock"] == {**taken.json()["lock"], "mine": True, "holder": "P-ben"}
            renewed = await lock(r, BEN)
            assert renewed.status_code == 200, renewed.text
            by_ben = await save(r, BEN, as_json(leave("B3")), **{"If-Match": f'"{second}"'})
            assert by_ben.status_code == 200, by_ben.text
            await lock(r, BEN, release=True)

            # Anna's window still holds revision 2: a conflict naming Ben.
            stale = await save(r, ANNA, as_json(leave("A4")), **{"If-Match": f'"{second}"'})
            assert (stale.status_code, stale.json()["code"]) == (412, "FLOW-DRAFT-CONFLICT")
            assert (stale.json()["by"], stale.json()["revision"]) == (
                "P-ben",
                by_ben.json()["revision"],
            )
            stored = await read(r, ANNA)
            assert stored.json()["document"]["metadata"]["title"] == "B3"

            # One entry in the chain per write; a renewal writes none.
            actions = [(e["action"], e["actor"]) for e in await chain(r) if e["object"] == "leave"]
            assert actions == [
                ("workflow.draft_saved", "P-anna"),
                ("workflow.draft_saved", "P-anna"),
                ("workflow.edit_unlocked", "P-anna"),
                ("workflow.edit_locked", "P-ben"),
                ("workflow.draft_saved", "P-ben"),
                ("workflow.edit_unlocked", "P-ben"),
            ]

    run(body())


def test_bad_requests_and_foreign_eyes_are_refused(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            created = await save(r, ANNA, leave(), **{"If-None-Match": "*"})
            tag = {"If-Match": created.json()["etag"]}
            unknown = await r.http.put(
                f"{PREFIX}/workflows/leave/draft",
                json={"definition": leave("X"), "state": "active"},
                headers=_headers(ANNA) | tag,
            )
            assert (unknown.status_code, unknown.json()["code"]) == (
                400,
                "FLOW-API-INVALID-REQUEST",
            )
            renamed = await save(r, ANNA, leave(name="other"), **tag)
            assert renamed.json()["code"] == "FLOW-API-INVALID-REQUEST"
            invalid = await save(r, ANNA, leave().replace("end@1", "nothing@1"), **tag)
            assert (invalid.status_code, invalid.json()["code"]) == (
                422,
                "FLOW-API-DEFINITION-INVALID",
            )
            no_lock = await lock(r, ANNA, name="nothing-here")
            assert no_lock.status_code == 404  # noqa: PLR2004
            reader = await r.http.get(
                f"{PREFIX}/workflows/leave/draft", headers=auth("flow-user", sub="cem", groups=())
            )
            assert reader.status_code in {403, 404}, reader.text
            service = await r.http.post(
                f"{PREFIX}/workflows/leave/edit-lock",
                json={},
                headers=auth("flow-author", sub="svc", person="", key=str(uuid.uuid4())),
            )
            assert service.status_code in {401, 403}, service.text
            drafts = await r.env.pool.fetchval("SELECT count(*) FROM flow_api.deployments")
            assert drafts == 1

    run(body())


def test_a_block_the_person_may_not_use_is_refused_and_shown_locked(dsn: str) -> None:  # noqa: F811
    """FLO-04-A4: the catalogue locks the blocks with the reason; the API
    refuses a draft with such a block with 403."""

    async def body() -> None:
        files = {"dev-files": ConnectionBinding("dev-files", "files@1", provider="files")}
        environment = Environment("dev", connections=files)
        async with api_rig(dsn, environment, shipped=("files",)) as r:
            listed = await r.http.get(PREFIX + "/catalogue", headers=_headers(BEN, key=False))
            entries = {e["type"]: e for e in listed.json()["entries"]}
            assert entries["files/write_file@1"]["locked"]["code"] == "FLOW-ACCESS-NO-USE-RIGHT"
            assert "locked" not in entries["set@1"]

            refused = await save(r, BEN, FILES, name="copy-files", **{"If-None-Match": "*"})
            assert (refused.status_code, refused.json()["code"]) == (
                403,
                "FLOW-ACCESS-NO-USE-RIGHT",
            )
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.deployments") == 0

            await r.env.pool.execute(
                "INSERT INTO flow_access.use_rights (connection, kind, subject, environment,"
                " created_by) VALUES ('dev-files', 'person', 'P-ben', 'dev', 'P-adm')"
            )
            listed = await r.http.get(PREFIX + "/catalogue", headers=_headers(BEN, key=False))
            entries = {e["type"]: e for e in listed.json()["entries"]}
            assert "locked" not in entries["files/write_file@1"]
            allowed = await save(r, BEN, FILES, name="copy-files", **{"If-None-Match": "*"})
            assert allowed.status_code == 200, allowed.text

    run(body())
