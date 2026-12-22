"""The group "Abläufe" of the personal area, the one deputy record of the
suite and the format of the own export (FL-28; FLO-41-A1, A4, A5; PLT-57;
ME-10-A5; ADR 0175).

* The group ``workflows`` holds the start page greeting and the default
  folder of a person; a change in the personal area is read in Flow and a
  change in Flow shows in the personal area.
* The deputy of a person is one record held by Flow (N-08): the personal
  area names it with a start and an end, Flow's task list shows the
  delegator's approvals to the deputy within that period only, and Studio
  reads the record over ``GET /api/v1/deputies/{sub}``.
* The own export is valid against the JSON Schema in ``contract/``.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from jsonschema import Draft202012Validator
from services_support import PSEUDONYMS

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import me_settings
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl

ROOT = Path(__file__).resolve().parents[3]
EXPORT_SCHEMA = ROOT / "contract" / "flow-personal-export.v1.schema.json"
SETTINGS = PREFIX + "/me/settings"
WORKFLOWS = SETTINGS + "/workflows"
OWN = PREFIX + "/me/workflow-settings"
ITEMS = SETTINGS + "/deputies/items"
TASKS = PREFIX + "/me/tasks"
DEPUTIES = PREFIX + "/deputies/"
ANNA, XAVER, ZOE = {"sub": "anna"}, {"sub": "xaver"}, {"sub": "zoe"}
DIGEST = "sha256:" + "a" * 64


def _fresh(**who: Any) -> dict[str, Any]:
    return {**who, "auth_time": time.time()}


def _day(days: int) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(days=days)).date().isoformat()


USER: tuple[str, ...] = ("flow-user",)
# The default folder is one the person may create workflows in (ADR 0210).
AUTHOR = ("flow-user", "flow-author")
ANNA_AUTHOR: dict[str, Any] = {**ANNA, "roles": AUTHOR}


def _roles(who: dict[str, Any]) -> tuple[str, ...]:
    """The realm roles of ``who`` (key ``roles``), the rest stays the token's claims."""
    return tuple(who.pop("roles", USER))


async def _get(r: ApiRig, path: str, **who: Any) -> httpx.Response:
    return await r.http.get(path, headers=auth(*_roles(who), groups=(), **who))


async def _send(
    r: ApiRig, method: str, path: str, body: Any, *, etag: str | None = None, **who: Any
) -> httpx.Response:
    headers = auth(*_roles(who), groups=(), key=str(uuid.uuid4()), **who)
    if etag is not None:
        headers["If-Match"] = etag
    return await r.http.request(method, path, json=body, headers=headers)


async def _people(r: ApiRig) -> None:
    for pid, name in (("P-anna", "Anna Alt"), ("P-xaver", "Xaver Ernst"), ("P-zoe", "Zoe Z")):
        await r.env.pool.execute(
            "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
            " source, display_name) VALUES ($1, $1, $1, true, 'idp', $2)",
            pid,
            name,
        )


async def _owner(r: ApiRig, person: str, folder: str) -> None:
    await r.api.access.create_folder(folder, actor="t")
    await r.api.access.bind(
        SubjectKind.PERSON, person, folder, FolderRole.OWNER, r.api.environment.name, "t"
    )


async def _chain(r: ApiRig, action: str) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [b for b in (json.loads(x["body"]) for x in rows) if b["action"] == action]


def _codes(problem: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted((e["pointer"], e["code"]) for e in problem["errors"])


def test_the_new_routes_are_described() -> None:
    described = {(op.method, op.path): op for op in OPERATIONS}
    assert ("GET", "/me/workflow-settings") in described
    assert described[("PUT", "/me/workflow-settings")].writes
    assert ("GET", "/deputies/{sub}") in described
    assert "workflows" in me_settings.GROUPS


def test_the_group_workflows_is_changed_in_me_and_read_in_flow_and_back(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _owner(r, "P-anna", "/sales")
            await _owner(r, "P-zoe", "/hr")
            read = await _get(r, SETTINGS, **ANNA_AUTHOR)
            assert read.status_code == 200, read.text
            group = read.json()["groups"]["workflows"]
            assert group["values"] == {"greeting": True, "default_folder": None}
            # Only folders the person may create workflows in are offered.
            assert group["runtime"]["options"]["default_folder"] == [
                {"value": "/sales", "title": {"de": "/sales", "en": "/sales"}}
            ]
            missing = await _send(r, "PUT", WORKFLOWS, {"greeting": False}, **ANNA_AUTHOR)
            assert (missing.status_code, missing.json()["code"]) == (428, "precondition_required")
            bad = await _send(
                r,
                "PUT",
                WORKFLOWS,
                {"greeting": "no", "default_folder": "/hr", "x": 1},
                etag=group["etag"],
                **ANNA_AUTHOR,
            )
            assert bad.status_code == 422, bad.text
            assert _codes(bad.json()) == [
                ("/default_folder", "not_an_option"),
                ("/greeting", "wrong_type"),
                ("/x", "unknown_key"),
            ]
            wanted = {"greeting": False, "default_folder": "/sales"}
            done = await _send(r, "PUT", WORKFLOWS, wanted, etag=group["etag"], **ANNA_AUTHOR)
            assert done.status_code == 200, done.text
            result = done.json()
            assert result["values"] == wanted
            assert result["operation_id"].startswith("op-")
            assert done.headers["etag"] == result["etag"] != group["etag"]
            [entry] = await _chain(r, "me.settings_replaced")
            assert (entry["object"], entry["actor"]) == ("workflows", "P-anna")
            assert entry["detail"]["keys"] == ["default_folder", "greeting"]
            assert "/sales" not in json.dumps(entry)
            # The old tag is stale now.
            stale = await _send(r, "PUT", WORKFLOWS, wanted, etag=group["etag"], **ANNA_AUTHOR)
            assert (stale.status_code, stale.json()["code"]) == (412, "stale")
            # Flow reads what was set in the personal area ...
            seen = await _get(r, OWN, **ANNA_AUTHOR)
            assert seen.status_code == 200, seen.text
            assert seen.json() == wanted
            # ... and a change in Flow shows in the personal area.
            changed = await _send(r, "PUT", OWN, {"greeting": True}, **ANNA_AUTHOR)
            assert changed.status_code == 200, changed.text
            assert changed.json() == {"greeting": True, "default_folder": "/sales"}
            again = (await _get(r, SETTINGS, **ANNA_AUTHOR)).json()["groups"]["workflows"]
            assert again["values"] == {"greeting": True, "default_folder": "/sales"}
            assert again["etag"] != result["etag"]
            assert len(await _chain(r, "me.settings_replaced")) == 2  # noqa: PLR2004
            refused = await _send(r, "PUT", OWN, {"default_folder": "/hr"}, **ANNA_AUTHOR)
            assert refused.status_code == 422, refused.text
            unknown = await _send(r, "PUT", OWN, {"person": "P-zoe"}, **ANNA_AUTHOR)
            assert unknown.status_code == 422, unknown.text
            # Another person reads only their own values (FLO-41-A4).
            theirs = (await _get(r, OWN, **ZOE)).json()
            assert theirs == {"greeting": True, "default_folder": None}
            service = await r.http.get(OWN, headers=auth("flow-user", sub="svc", person=""))
            assert service.status_code == 403  # noqa: PLR2004

    run(body())


async def _task(r: ApiRig, folder: str, assignee: str = "P-anna", run_id: int = 1) -> int:
    task_id: int = await r.env.pool.fetchval(
        "INSERT INTO flow_api.approval_tasks (run_id, position, step, workflow, folder,"
        " deployment_digest, started_by, parameter_hash, persons, groups, outcomes, quorum,"
        " since) VALUES ($1, 0, 'approve', 'order', $2, $3, 'P-cem', $3, ARRAY[$4],"
        " ARRAY[]::text[], ARRAY['approve'], 1, clock_timestamp()) RETURNING id",
        run_id,
        folder,
        DIGEST,
        assignee,
    )
    return task_id


async def _task_ids(r: ApiRig, **who: Any) -> dict[str, dict[str, Any]]:
    got = await _get(r, TASKS, **who)
    assert got.status_code == 200, got.text
    return {t["id"]: t for t in got.json()["tasks"]}


async def _shift(r: ApiRig, days: int) -> None:
    """Move every delegation ``days`` into the past (the clock of the test)."""
    await r.env.pool.execute(
        "UPDATE flow_access.delegations SET created_at = created_at - make_interval(days => $1),"
        " valid_from = valid_from - make_interval(days => $1),"
        " until = until - make_interval(days => $1)",
        days,
    )


def test_the_deputy_sees_the_task_within_the_period_and_not_outside(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _owner(r, "P-anna", "/sales")
            task = await _task(r, "/sales")
            other = await _task(r, "/hr", run_id=2)
            item = {"delegate": "P-xaver", "folder": "/sales", "from": _day(2), "until": _day(5)}
            made = await _send(r, "POST", ITEMS, item, **_fresh(**ANNA))
            assert made.status_code == 201, made.text
            assert made.json()["item"]["fields"]["from"] == _day(2)
            # Before the period: the deputy sees nothing of Anna.
            assert f"flow:approval:{task}" not in await _task_ids(r, **XAVER)
            await _shift(r, 3)
            within = await _task_ids(r, **XAVER)
            mine = within[f"flow:approval:{task}"]
            assert mine["ref"]["on_behalf_of"] == "P-anna"
            assert mine["title"]["de"].startswith("Vertretung: ")
            # Only the delegated folder; another person sees nothing.
            assert f"flow:approval:{other}" not in within
            assert f"flow:approval:{task}" not in await _task_ids(r, **ZOE)
            # Anna keeps her own task as before.
            assert f"flow:approval:{task}" in await _task_ids(r, **ANNA)
            await _shift(r, 3)
            # After the period: gone again.
            assert f"flow:approval:{task}" not in await _task_ids(r, **XAVER)

    run(body())


def test_a_start_is_checked_when_a_deputy_is_named(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _owner(r, "P-anna", "/sales")
            for start, code in (
                (_day(-1), "invalid_date"),
                (_day(9), "invalid_date"),
                ("soon", "invalid_date"),
                (7, "wrong_type"),
            ):
                item = {"delegate": "P-xaver", "folder": "/sales", "from": start, "until": _day(5)}
                bad = await _send(r, "POST", ITEMS, item, **_fresh(**ANNA))
                assert bad.status_code == 422, (start, bad.text)
                assert _codes(bad.json()) == [("/from", code)], start
            plain = {"delegate": "P-xaver", "folder": "/sales", "until": _day(5)}
            made = await _send(r, "POST", ITEMS, plain, **_fresh(**ANNA))
            assert made.status_code == 201, made.text
            # Without a start it is in force from now; the item names today.
            assert made.json()["item"]["fields"]["from"] == _day(0)

    run(body())


def test_studio_reads_the_one_deputy_record_through_flow(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _owner(r, "P-anna", "/sales")
            gone = await _get(r, DEPUTIES + "P-anna", **XAVER)
            assert (gone.status_code, gone.json()["code"]) == (404, "FLOW-API-NOT-FOUND")
            item = {"delegate": "P-xaver", "folder": "/sales", "from": _day(1), "until": _day(5)}
            made = await _send(r, "POST", ITEMS, item, **_fresh(**ANNA))
            assert made.status_code == 201, made.text
            # Named but not yet in force: not a deputy today.
            assert (await _get(r, DEPUTIES + "P-anna", **XAVER)).status_code == 404  # noqa: PLR2004
            await _shift(r, 2)
            for who in (XAVER, ANNA):
                got = await _get(r, DEPUTIES + "P-anna", **who)
                assert got.status_code == 200, got.text
                assert set(got.json()) == {"deputy_sub", "until"}
                assert got.json()["deputy_sub"] == "P-xaver"
                assert got.headers["cache-control"] == "no-store"
            # A third person learns nothing, not even that a record exists.
            assert (await _get(r, DEPUTIES + "P-anna", **ZOE)).status_code == 404  # noqa: PLR2004
            bad = await _get(r, DEPUTIES + "P%20anna", **XAVER)
            assert bad.status_code == 404  # noqa: PLR2004
            service = await r.http.get(
                DEPUTIES + "P-anna", headers=auth("flow-user", sub="svc", person="")
            )
            assert service.status_code == 403  # noqa: PLR2004
            reads = await _chain(r, "deputy.read")
            assert [(e["object"], e["actor"]) for e in reads] == [
                ("P-anna", "P-xaver"),
                ("P-anna", "P-anna"),
            ]

    run(body())


def test_the_own_export_is_valid_against_the_schema_in_the_repository(dsn: str) -> None:  # noqa: F811
    schema = json.loads(EXPORT_SCHEMA.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)

    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.pseudonyms = PSEUDONYMS
            await control.notifications.configure_channel("mail", kind="mail", connection="m")
            await r.apply()
            await r.start()  # started by P-u-1
            await _people(r)
            await _owner(r, "P-u-1", "/sales")
            await control.notifications.set_preferences("P-u-1", {"digest": "daily"})
            me = {"sub": "u-1"}
            voted = await _task(r, "/sales", assignee="P-u-1")
            await _task(r, "/sales", assignee="P-u-1", run_id=3)
            await r.env.pool.execute(
                "INSERT INTO flow_api.approval_votes (task_id, person, outcome, form, comment)"
                " VALUES ($1, 'P-u-1', 'approve', '{\"ok\": true}'::jsonb, 'fine')",
                voted,
            )
            note = await r.env.pool.fetchval(
                "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow,"
                " folder, data_class, urgency, subject, recipients, created_at) VALUES ('k-1',"
                " 'step', 1, 'tell', 'hello', 'demo', 'internal', 'info', 'Hallo', 1,"
                " clock_timestamp()) RETURNING id"
            )
            await r.env.pool.execute(
                "INSERT INTO flow_api.notification_deliveries (notification_id, person_id,"
                " channel, mode, state, not_before, created_at, updated_at) VALUES ($1,"
                " 'P-u-1', 'mail', 'full', 'sent', clock_timestamp(), clock_timestamp(),"
                " clock_timestamp())",
                note,
            )
            wanted = {"greeting": False, "default_folder": "/sales"}
            await _send(r, "PUT", OWN, wanted, roles=AUTHOR, **me)
            made = await _send(
                r,
                "POST",
                ITEMS,
                {"delegate": "P-xaver", "folder": "/sales", "until": _day(7)},
                **_fresh(**me),
            )
            assert made.status_code == 201, made.text
            export = await _get(r, PREFIX + "/me/data/export", **_fresh(**me))
            assert export.status_code == 200, export.text
            data = json.loads(export.content)
            errors = sorted(e.message for e in validator.iter_errors(data))
            assert errors == []
            assert data["workflow_settings"] == [{"greeting": False, "default_folder": "/sales"}]
            assert data["delegations"][0]["valid_from"]
            for part in ("runs", "approval_tasks", "approval_votes", "notifications"):
                assert data[part], part
            assert data["notification_settings"]
            # Strict: a part the schema does not describe is refused.
            assert list(validator.iter_errors({**data, "extra": []}))
            # The settings count under the declared category.
            summary = (await _get(r, PREFIX + "/me/data/summary", **me)).json()
            counts = {c["id"]: c["count"] for c in summary["categories"]}
            assert counts["settings"] == 2  # noqa: PLR2004

    run(body())
