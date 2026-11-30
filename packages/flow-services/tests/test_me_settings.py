"""Personal settings of a person over the module API of the personal area
(contract v2, ADR 0124, ADR 0142): groups with ETag, the collection of
deputies with a fresh sign-in, and what Flow holds about the caller.

Needs ``FLOW_TEST_DSN`` (``make test-db``). A person never reads or changes
the settings or data of another person: the person always comes from the
token.
"""

from __future__ import annotations

import datetime as dt
import json
import time
import uuid
from typing import Any

import httpx
import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from services_support import PSEUDONYMS

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import governance, me_settings
from papaia_flow_services.access_store import AccessStoreError
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.evidence import Retention
from papaia_flow_services.me_settings import DEFAULT_REASON
from papaia_flow_services.retention import RunRetention
from papaia_flow_services.subject_rights import SubjectRights

SETTINGS = PREFIX + "/me/settings"
ITEMS = SETTINGS + "/deputies/items"
PERSONS = SETTINGS + "/deputies/persons"
ANNA = {"sub": "anna"}
# The whole group: a PUT replaces it and names every declared key.
GROUP = {"channels": [], "mute_info": False, "locale": "de", "quiet_hours": False, "digest": "off"}
BEA = {"sub": "bea"}


async def person(
    r: ApiRig, pid: str, name: str, *, active: bool = True, display: str | None = None
) -> None:
    """A person of the directory (ADR 0061) the caller may name as a deputy."""
    await r.env.pool.execute(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source,"
        " display_name) VALUES ($1, $1, $2, $3, 'idp', $4)",
        pid,
        name,
        active,
        display,
    )


async def _people(r: ApiRig) -> None:
    for pid, name, display in (
        ("P-anna", "anna.alt", "Anna Alt"),
        ("P-bea", "bea.berg", "Bea Berg"),
        ("P-xaver", "xaver.ernst", "Xaver Ernst"),
        ("P-zoe", "zoe.zimmer", "Zoe Zimmer"),
        ("P-u-1", "ulla.eins", None),
    ):
        await person(r, pid, name, display=display)


def fresh(**kw: Any) -> dict[str, Any]:
    """A sign-in just now (step-up)."""
    return {**kw, "auth_time": time.time()}


def _day(days: int) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(days=days)).date().isoformat()


async def _channels(r: ApiRig) -> None:
    control = r.api.control
    assert isinstance(control, LocalControl)
    await control.notifications.configure_channel("mail", kind="mail", connection="m")
    await control.notifications.configure_channel(
        "chat", kind="mail", connection="c", enabled=False
    )


async def _bind(r: ApiRig, person: str, folder: str) -> None:
    """The person's own binding; a folder of their own they own alone."""
    access = r.api.access
    role = FolderRole.REVIEWER if folder == "/" else FolderRole.OWNER
    if folder != "/":
        await access.create_folder(folder, actor="t")
    await access.bind(SubjectKind.PERSON, person, folder, role, r.api.environment.name, "t")


async def _get(r: ApiRig, path: str, **who: Any) -> httpx.Response:
    return await r.http.get(path, headers=auth("flow-user", groups=(), **who))


async def _put(r: ApiRig, path: str, body: Any, etag: str | None, **who: Any) -> httpx.Response:
    headers = auth("flow-user", groups=(), key=str(uuid.uuid4()), **who)
    if etag is not None:
        headers["If-Match"] = etag
    return await r.http.put(path, json=body, headers=headers)


async def _post(
    r: ApiRig, path: str, body: Any, *, etag: str | None = None, **who: Any
) -> httpx.Response:
    headers = auth("flow-user", groups=(), key=str(uuid.uuid4()), **who)
    if etag is not None:
        headers["If-Match"] = etag
    return await r.http.post(path, json=body, headers=headers)


async def _item(r: ApiRig, item: str, **who: Any) -> dict[str, Any]:
    items = (await _get(r, ITEMS, **who)).json()["items"]
    found: dict[str, Any] = next(i for i in items if i["id"] == item)
    return found


def _codes(problem: dict[str, Any]) -> list[tuple[str, str]]:
    return sorted((e["pointer"], e["code"]) for e in problem["errors"])


def test_the_operations_of_the_contract_are_described() -> None:
    described = {(op.method, op.path): op for op in OPERATIONS}
    for method, path in (
        ("GET", "/me/settings"),
        ("PUT", "/me/settings/{group}"),
        ("GET", "/me/settings/{group}/items"),
        ("POST", "/me/settings/{group}/items"),
        ("POST", "/me/settings/{group}/items/{item}/{operation}"),
        ("GET", "/me/settings/{group}/persons"),
        ("GET", "/me/data/summary"),
        ("GET", "/me/data/export"),
    ):
        assert (method, path) in described, (method, path)
    # Every write of version 2 carries an idempotency key (contract v2).
    assert described[("PUT", "/me/settings/{group}")].writes
    assert described[("POST", "/me/settings/{group}/items")].writes
    assert described[("POST", "/me/data/notifications/erase")].writes
    assert described[("GET", "/me/data/export")].no_store
    assert described[("GET", "/me/settings/{group}/persons")].query == ("q",)
    assert described[("GET", "/me/settings/{group}/items")].query == ("page_token", "limit", "q")


def test_a_person_reads_the_groups_with_values_tags_and_narrowed_options(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _channels(r)
            await _bind(r, "P-anna", "/sales")
            await r.api.access.create_folder("/hr", actor="t")
            await r.api.access.designate("data_owner", "P-anna", "/hr", actor="t")
            got = await _get(r, SETTINGS, **ANNA)
            assert got.status_code == 200, got.text
            doc = got.json()
            assert (doc["contract"], doc["module"]) == (2, "papaia-flow")
            group = doc["groups"]["notifications"]
            assert group["values"] == {
                "channels": ["mail"],
                "mute_info": False,
                "locale": "de",
                "quiet_hours": False,
                "digest": "off",
            }
            assert group["etag"].startswith('"') and group["etag"].endswith('"')
            # Only channels the installation has switched on are offered, with titles.
            assert group["runtime"] == {
                "options": {
                    "channels": [
                        {"value": "mail", "title": {"de": "E-Mail: mail", "en": "Mail: mail"}}
                    ]
                }
            }
            deputies = doc["groups"]["deputies"]
            # A collection carries its tag and count; its items are read separately.
            assert set(deputies) == {"etag", "count", "runtime"}
            assert deputies["count"] == 0
            # Only folders the person may delegate: own bindings, designations.
            assert deputies["runtime"]["options"] == {
                "folder": [
                    {"value": "/hr", "title": {"de": "/hr", "en": "/hr"}},
                    {"value": "/sales", "title": {"de": "/sales", "en": "/sales"}},
                ]
            }
            assert deputies["runtime"]["bounds"]["until"]["max_days"] == 90  # noqa: PLR2004
            assert got.headers["cache-control"] == "no-store"
            # The bound is the configured deputy period of the installation (ADR 0126).
            r.api.access.deputy_max_days = 1095
            wider = (await _get(r, SETTINGS, **ANNA)).json()["groups"]["deputies"]
            assert wider["runtime"]["bounds"]["until"]["max_days"] == 1095  # noqa: PLR2004

    run(body())


def test_a_group_is_replaced_only_under_its_current_tag(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _channels(r)
            group = SETTINGS + "/notifications"
            etag = (await _get(r, SETTINGS, **ANNA)).json()["groups"]["notifications"]["etag"]
            wanted = {**GROUP, "quiet_hours": True, "digest": "daily"}
            missing = await _put(r, group, wanted, None, **ANNA)
            assert (missing.status_code, missing.json()["code"]) == (428, "precondition_required")
            assert missing.json()["module_code"] == "FLOW-ME-SETTINGS-PRECONDITION-REQUIRED"
            # Every write follows a read: "*" is not a tag that was read.
            star = await _put(r, group, wanted, "*", **ANNA)
            assert (star.status_code, star.json()["etag"]) == (412, etag)
            done = await _put(r, group, wanted, etag, **ANNA)
            assert done.status_code == 200, done.text
            saved = done.json()
            assert saved["values"] == {
                "channels": [],
                "mute_info": False,
                "locale": "de",
                "quiet_hours": True,
                "digest": "daily",
            }
            assert saved["etag"] != etag
            assert done.headers["etag"] == saved["etag"]
            # A second window with the old tag loses nothing: 412.
            stale = await _put(r, group, GROUP, etag, **ANNA)
            assert stale.status_code == 412, stale.text
            assert stale.json()["module_code"] == "FLOW-ME-SETTINGS-STALE"
            assert stale.json()["code"] == "stale"
            assert stale.json()["etag"] == saved["etag"]
            # The route of the preferences shares the tag (ADR 0113 route).
            prefs = PREFIX + "/me/notification-preferences"
            old = await _get(r, prefs, **ANNA)
            assert old.headers["etag"] == saved["etag"]
            assert old.json()["digest"] == "daily"
            late = await _put(r, prefs, {"digest": "off"}, etag, **ANNA)
            assert (late.status_code, late.json()["code"]) == (412, "FLOW-ME-SETTINGS-STALE")
            # Without If-Match the route still replaces, as before.
            plain = await _put(r, prefs, {"digest": "off"}, None, **ANNA)
            assert plain.status_code == 200, plain.text
            assert plain.headers["etag"] != saved["etag"]

    run(body())


def test_every_invalid_field_is_named_with_a_pointer(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _channels(r)
            group = SETTINGS + "/notifications"
            wrong = {
                "channels": ["mail", "mail", "chat", 3],
                "quiet_hours": "yes",
                "digest": "weekly",
                "locale": "fr",
                "person": "P-bea",
            }
            etag = (await _get(r, SETTINGS, **ANNA)).json()["groups"]["notifications"]["etag"]
            answer = await _put(r, group, wrong, etag, **ANNA)
            assert answer.status_code == 422, answer.text
            problem = answer.json()
            assert problem["module_code"] == "FLOW-ME-SETTINGS-INVALID"
            assert problem["code"] == "invalid"
            # The contract's codes, Flow's own as module_code.
            assert _codes(problem) == [
                ("/channels/1", "duplicate"),
                ("/channels/2", "not_an_option"),
                ("/channels/3", "wrong_type"),
                ("/digest", "not_an_option"),
                ("/locale", "not_an_option"),
                ("/mute_info", "required"),
                ("/person", "unknown_key"),
                ("/quiet_hours", "wrong_type"),
            ]
            assert {e.get("module_code") for e in problem["errors"]} == {
                None,
                "not_offered",
                "invalid_type",
                "unknown_field",
            }
            unknown = await _put(r, SETTINGS + "/elsewhere", {}, etag, **ANNA)
            assert (unknown.status_code, unknown.json()["code"]) == (404, "unknown_group")
            assert unknown.json()["module_code"] == "FLOW-API-NOT-FOUND"
            collection = await _put(r, SETTINGS + "/deputies", {}, etag, **ANNA)
            assert collection.status_code == 405  # noqa: PLR2004
            assert collection.json()["module_code"] == "FLOW-ME-SETTINGS-COLLECTION"
            assert collection.json()["code"] == "not_allowed_now"
            # Nothing was stored.
            values = (await _get(r, SETTINGS, **ANNA)).json()["groups"]["notifications"]
            assert values["values"]["digest"] == "off"

    run(body())


async def _change_under_its_tag(r: ApiRig, created: dict[str, Any]) -> None:
    """Renew and end an item of Anna's under its tag (contract 3.3, 3.6)."""
    path = f"{ITEMS}/{created['id']}"
    tag = created["etag"]
    untagged = await _post(r, path + "/renew", {"until": _day(30)}, **fresh(**ANNA))
    assert (untagged.status_code, untagged.json()["code"]) == (
        428,
        "precondition_required",
    )
    old = await _post(r, path + "/renew", {"until": _day(30)}, etag='"x"', **fresh(**ANNA))
    assert (old.status_code, old.json()["etag"]) == (412, tag)
    by_deputy = await _post(r, path + "/renew", {"until": _day(30)}, etag=tag, **fresh(sub="xaver"))
    assert by_deputy.json()["module_code"] == "FLOW-API-DELEGATION-REFUSED", by_deputy.text
    assert (by_deputy.status_code, by_deputy.json()["code"]) == (409, "not_allowed_now")
    no_step = await _post(r, path + "/renew", {"until": _day(30)}, etag=tag, **ANNA)
    assert no_step.json()["code"] == "step_up_required"
    renewed = await _post(r, path + "/renew", {"until": _day(30)}, etag=tag, **fresh(**ANNA))
    assert renewed.status_code == 201, renewed.text
    assert renewed.json()["operation_id"].startswith("op-")
    new = renewed.json()["item"]
    assert renewed.headers["location"] == f"{ITEMS}/{new['id']}"
    assert new["id"] != created["id"]
    assert new["fields"]["until"] == _day(30)
    what = await _post(r, f"{ITEMS}/{new['id']}/forward", {}, etag=new["etag"], **ANNA)
    assert (what.status_code, what.json()["code"]) == (404, "unknown_operation")
    gone = await _post(r, f"{ITEMS}/999999/end", {}, etag=new["etag"], **ANNA)
    assert (gone.status_code, gone.json()["code"]) == (404, "unknown_item")
    # Ending narrows the reach: no fresh sign-in needed.
    ended = await _post(r, f"{ITEMS}/{new['id']}/end", {}, etag=new["etag"], **ANNA)
    assert ended.status_code == 200, ended.text
    assert (ended.json()["item"]["id"], ended.json()["item"]["state"]) == (new["id"], "ended")
    assert ended.json()["item"]["operations"] == []
    assert (await _get(r, ITEMS, **ANNA)).json()["items"] == []


def test_a_deputy_is_named_ended_and_renewed_by_the_person_with_a_fresh_sign_in(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _bind(r, "P-anna", "/sales")
            item = {"delegate": "P-xaver", "folder": "/sales", "until": _day(14)}
            stale = await _post(r, ITEMS, item, **ANNA, auth_time=time.time() - 3600)
            assert stale.status_code == 403, stale.text
            problem = stale.json()
            assert problem["module_code"] == "FLOW-ME-STEP-UP-REQUIRED"
            assert problem["code"] == "step_up_required"
            assert problem["max_age"] == 300  # noqa: PLR2004
            none = await _post(r, ITEMS, item, **ANNA)
            assert none.json()["code"] == "step_up_required"
            bad = await _post(
                r,
                ITEMS,
                {"delegate": "", "folder": "/hr", "until": _day(91), "x": 1},
                **fresh(**ANNA),
            )
            assert bad.status_code == 422, bad.text
            assert _codes(bad.json()) == [
                ("/delegate", "required"),
                ("/folder", "not_an_option"),
                ("/until", "invalid_date"),
                ("/x", "unknown_key"),
            ]
            # Only a person Flow offers may be named: in the directory, active, not oneself.
            for who in ("P-nobody", "P-anna"):
                refused = await _post(r, ITEMS, {**item, "delegate": who}, **fresh(**ANNA))
                assert _codes(refused.json()) == [("/delegate", "unknown_person")], who
            key = str(uuid.uuid4())
            made = await r.http.post(
                ITEMS, json=item, headers=auth("flow-user", groups=(), key=key, **fresh(**ANNA))
            )
            assert made.status_code == 201, made.text
            assert made.json()["operation_id"].startswith("op-")
            created = made.json()["item"]
            # Contract 3.3: the new item's address; the same on a replay of the key.
            assert made.headers["location"] == f"{ITEMS}/{created['id']}"
            again = await r.http.post(
                ITEMS, json=item, headers=auth("flow-user", groups=(), key=key, **fresh(**ANNA))
            )
            assert again.headers["idempotency-replayed"] == "true"
            assert again.headers["location"] == made.headers["location"]
            assert isinstance(created["id"], str)
            assert created["fields"] == {
                "delegate": {"id": "P-xaver", "display": "Xaver Ernst"},
                "folder": "/sales",
                "from": _day(0),
                "until": _day(14),
                "reason": "personal settings",
            }
            assert created["state"] == "active"
            assert created["operations"] == ["end", "renew"]
            assert created["etag"].startswith('"')
            listed = (await _get(r, ITEMS, **ANNA)).json()
            assert listed["items"] == [created]
            assert listed["next_page_token"] is None
            assert (
                listed["etag"]
                == (await _get(r, SETTINGS, **ANNA)).json()["groups"]["deputies"]["etag"]
            )
            # The deputy sees it as their own standing in, and may only end it.
            theirs = (await _get(r, ITEMS, sub="xaver")).json()["items"]
            assert [(i["id"], i["operations"]) for i in theirs] == [(created["id"], ["end"])]
            await _change_under_its_tag(r, created)
            chain = await r.env.pool.fetch(
                "SELECT body::jsonb->>'action' AS a FROM flow_gov.chain ORDER BY seq"
            )
            actions = [c["a"] for c in chain]
            assert "delegation.created" in actions
            assert "delegation.ended" in actions

    run(body())


def test_a_person_finds_only_persons_flow_lets_them_name(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await person(r, "P-xenia", "xenia.weg", active=False)
            await person(r, "P-xa-locked", "xavier.gesperrt")
            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET locked_at = clock_timestamp()"
                " WHERE person_id = 'P-xa-locked'"
            )
            for i in range(25):
                await person(r, f"P-many-{i:02}", f"many.{i:02}", display=f"Many {i:02}")
            # Never shown or found by a mail address, also not as a display name.
            await person(r, "P-eva-0001", "eva@example.org")
            await person(r, "P-fritz", "fritz", display="fritz@example.org")
            found = await _get(r, PERSONS + "?q=XA", **ANNA)
            assert found.status_code == 200, found.text
            assert found.headers["cache-control"] == "no-store"
            # Active persons only, never the caller, only id and a display name.
            # The name with a part of the login the administrator gave (ADR 0124).
            xaver = {"id": "P-xaver", "display": "Xaver Ernst (xa…st)"}
            assert found.json() == {"persons": [xaver]}
            # Found by the display name, not by the login.
            assert (await _get(r, PERSONS + "?q=ernst", **ANNA)).json()["persons"] == [xaver]
            assert (await _get(r, PERSONS + "?q=xaver.", **ANNA)).json()["persons"] == []
            for q in ("eva", "example", "fritz"):
                assert (await _get(r, PERSONS + f"?q={q}", **ANNA)).json()["persons"] == [], q
            # Without a display name: a neutral label with the short id.
            assert (await _get(r, PERSONS + "?q=person p-u", **ANNA)).json()["persons"] == []
            assert me_settings.display_of(None, "P-u-1") == "Person P-u-1"
            assert me_settings.display_of("eva@example.org", "4c0a5b1e-00") == "Person 4c0a5b1e"
            assert me_settings.display_of("  Xaver\x00 Ernst ", "P-x") == "Xaver Ernst"
            mine = (await _get(r, PERSONS + "?q=anna", **ANNA)).json()["persons"]
            assert mine == []
            many = (await _get(r, PERSONS + "?q=many", **ANNA)).json()["persons"]
            assert [p["display"] for p in many] == [f"Many {i:02} (ma…{i:02})" for i in range(20)]
            for q in ("", "x", " x ", "x" * 65):
                short = await _get(r, PERSONS + f"?q={q}", **ANNA)
                assert (short.status_code, short.json()["code"]) == (
                    400,
                    "malformed_request",
                ), q
            other = await _get(r, SETTINGS + "/notifications/persons?q=xa", **ANNA)
            assert (other.status_code, other.json()["code"]) == (404, "unknown_group")
            # Bounded per person: 30 searches a minute.
            answers = [(await _get(r, PERSONS + "?q=zo", **BEA)).status_code for _ in range(30)]
            assert set(answers) == {200}
            limited = await _get(r, PERSONS + "?q=zo", **BEA)
            assert (limited.status_code, limited.json()["code"]) == (429, "rate_limited")
            assert int(limited.headers["retry-after"]) >= 1
            # The bound is a shared bucket of the database (ADR 0117), not a counter
            # of one process: every flow-api instance charges the same one.
            tokens = await r.env.pool.fetchval(
                "SELECT tokens FROM flow_api.rate_buckets WHERE subject = $1",
                "person-search:P-bea",
            )
            assert tokens is not None and tokens < 1
            # Another person is not bound by Bea's searches.
            assert (await _get(r, PERSONS + "?q=zo", **ANNA)).status_code == 200  # noqa: PLR2004

    run(body())


def test_a_person_never_reads_or_changes_another_persons_settings_or_deputies(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _channels(r)
            await _bind(r, "P-anna", "/sales")
            etag = (await _get(r, SETTINGS, **ANNA)).json()["groups"]["notifications"]["etag"]
            daily = {**GROUP, "digest": "daily"}
            done = await _put(r, SETTINGS + "/notifications", daily, etag, **ANNA)
            assert done.status_code == 200, done.text
            made = await _post(
                r,
                ITEMS,
                {"delegate": "P-xaver", "folder": "/sales", "until": _day(7)},
                **fresh(**ANNA),
            )
            item = made.json()["item"]["id"]
            item_tag = made.json()["item"]["etag"]
            # Bea asks for Anna by every means a request offers: nothing.
            seen = await _get(r, SETTINGS + "?person=P-anna&person_id=P-anna", **BEA)
            group = seen.json()["groups"]["notifications"]
            assert group["values"]["digest"] == "off"
            assert group["etag"] != done.json()["etag"]
            assert seen.json()["groups"]["deputies"]["count"] == 0
            assert (await _get(r, ITEMS + "?person=P-anna", **BEA)).json()["items"] == []
            for operation, payload in (("end", {}), ("renew", {"until": _day(5)})):
                tried = await _post(
                    r, f"{ITEMS}/{item}/{operation}", payload, etag=item_tag, **fresh(**BEA)
                )
                assert (tried.status_code, tried.json()["code"]) == (404, "unknown_item")
            # A delegator named in the body is refused, never taken.
            foreign = await _post(
                r,
                ITEMS,
                {"delegate": "P-bea", "folder": "/sales", "until": _day(7), "delegator": "P-anna"},
                **fresh(**BEA),
            )
            assert foreign.status_code == 422, foreign.text
            # Anna's settings and deputy are unchanged.
            mine = (await _get(r, SETTINGS, **ANNA)).json()["groups"]
            assert mine["notifications"]["values"]["digest"] == "daily"
            assert mine["deputies"]["count"] == 1
            assert [i["id"] for i in (await _get(r, ITEMS, **ANNA)).json()["items"]] == [item]
            # A service identity has no personal settings.
            service = await r.http.get(SETTINGS, headers=auth("flow-user", sub="svc", person=""))
            assert (service.status_code, service.json()["code"]) == (403, "forbidden")

    run(body())


def _titled(doc: dict[str, Any]) -> None:
    """Every category has a title, purpose and retention in both languages."""
    for category in doc["categories"]:
        for part in ("title", "purpose", "retention"):
            assert set(category[part]) == {"de", "en"}, category
        assert category["title"]["en"] != category["id"], category
    assert doc["contract"] == 2  # noqa: PLR2004


def test_the_person_sees_a_summary_and_exports_only_own_data(dsn: str) -> None:  # noqa: F811, PLR0915
    async def body() -> None:  # noqa: PLR0915 - one recording of the person's data
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.pseudonyms = PSEUDONYMS
            await _channels(r)
            await r.apply()
            run_id = await r.start()  # started by P-u-1
            # The directory after the start: its groups would decide the start.
            await _people(r)
            await _bind(r, "P-u-1", "/sales")
            await _bind(r, "P-bea", "/")
            await control.notifications.set_preferences("P-u-1", {"digest": "daily"})
            await control.notifications.set_preferences("P-bea", {"locale": "en"})
            me = {"sub": "u-1"}
            await _post(
                r,
                ITEMS,
                {"delegate": "P-xaver", "folder": "/sales", "until": _day(7)},
                **fresh(**me),
            )
            await _post(
                r, ITEMS, {"delegate": "P-zoe", "folder": "/", "until": _day(7)}, **fresh(**BEA)
            )
            summary = await _get(r, PREFIX + "/me/data/summary", **me)
            assert summary.status_code == 200, summary.text
            doc = summary.json()
            counts = {c["id"]: c["count"] for c in doc["categories"]}
            _titled(doc)
            assert counts["runs"] == 1
            assert counts["deputies"] == 1
            assert counts["settings"] == 1
            # A summary names categories and counts, never content.
            text = summary.text
            assert "P-xaver" not in text and "daily" not in text
            assert summary.headers["cache-control"] == "no-store"

            # The export carries content of the class personal: a fresh sign-in.
            late = await _get(r, PREFIX + "/me/data/export", **me)
            assert (late.status_code, late.json()["code"]) == (403, "step_up_required")
            export = await _get(r, PREFIX + "/me/data/export", **fresh(**me))
            assert export.status_code == 200, export.text
            assert export.headers["cache-control"] == "no-store"
            assert "attachment" in export.headers["content-disposition"]
            data = json.loads(export.content)
            assert data["format"] == me_settings.EXPORT_FORMAT
            assert data["person_id"] == "P-u-1"
            assert [x["run_id"] for x in data["runs"]] == [run_id]
            # Runs are listed, their payload goes through a request (DS-09).
            assert "input" not in data["runs"][0]
            assert [d["delegate"] for d in data["delegations"]] == ["P-xaver"]
            # Reasons may speak of others: the export keeps the row, not the text.
            assert "reason" not in data["delegations"][0]
            assert DEFAULT_REASON not in export.text
            assert [s["digest"] for s in data["notification_settings"]] == ["daily"]
            assert "governance" not in data
            assert "P-bea" not in export.text and "P-zoe" not in export.text
            assert data["through_request"]
            theirs = (await _get(r, PREFIX + "/me/data/export", **fresh(**BEA))).content
            theirs = json.loads(theirs)
            assert theirs["person_id"] == "P-bea"
            assert theirs["runs"] == []
            assert [d["delegate"] for d in theirs["delegations"]] == ["P-zoe"]
            service = await r.http.get(
                PREFIX + "/me/data/export", headers=auth("flow-user", sub="svc", person="")
            )
            assert service.status_code == 403  # noqa: PLR2004

    run(body())


def test_early_refusals_of_the_settings_routes_carry_the_contract_code(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _bind(r, "P-anna", "/sales")
            nobody = await r.http.get(SETTINGS)
            assert (nobody.status_code, nobody.json()["code"]) == (401, "unauthorized")
            summary = await r.http.get(PREFIX + "/me/data/summary")
            assert summary.json()["code"] == "unauthorized"
            headers = auth("flow-user", groups=(), sub="anna")
            group = SETTINGS + "/notifications"
            broken = await r.http.put(group, content=b"{not json", headers=headers)
            assert (broken.status_code, broken.json()["code"]) == (
                400,
                "malformed_request",
            )
            listed = await r.http.put(group, json=[1], headers=headers)
            assert listed.json()["code"] == "malformed_request"
            item = {"delegate": "P-xaver", "folder": "/sales", "until": _day(14)}
            keyless = await r.http.post(
                ITEMS, json=item, headers=auth("flow-user", groups=(), **fresh(**ANNA))
            )
            assert (keyless.status_code, keyless.json()["module_code"]) == (
                400,
                "FLOW-API-IDEMPOTENCY-KEY-REQUIRED",
            )
            assert keyless.json()["code"] == "malformed_request"
            key = str(uuid.uuid4())
            first = await r.http.post(
                ITEMS, json=item, headers=auth("flow-user", groups=(), key=key, **fresh(**ANNA))
            )
            assert first.status_code == 201, first.text
            reused = await r.http.post(
                ITEMS,
                json={**item, "until": _day(3)},
                headers=auth("flow-user", groups=(), key=key, **fresh(**ANNA)),
            )
            assert reused.json()["module_code"] == "FLOW-API-IDEMPOTENCY-KEY-REUSED"
            # Contract 3.4: the same key with another request is a conflict.
            assert (reused.status_code, reused.json()["code"]) == (409, "conflict")
            # Other routes answer as before, without a code of the contract.
            other = await r.http.get(PREFIX + "/workflows")
            assert other.status_code == 401
            assert "contract_code" not in other.json()

    run(body())


def test_the_periods_come_from_the_retention_settings_of_the_installation() -> None:
    env = {
        "FLOW_RUN_PAYLOAD_DAYS": "3",
        "FLOW_RUN_FAILED_PAYLOAD_DAYS": "10",
        "FLOW_RUN_METADATA_DAYS": "30",
        "FLOW_EVIDENCE_YEARS": "6",
        "FLOW_EVIDENCE_PLAIN_YEARS": "2",
        "PAPAIA_DEPUTY_MAX_DAYS": "21",
    }
    assert me_settings.periods_from(env) == me_settings.Periods(
        RunRetention(3, 10, 30), Retention(6, 2), 21
    )
    assert me_settings.periods_from({}) == me_settings.Periods()
    # A value out of range stops the start, as for the purge itself.
    with pytest.raises(ValueError, match="FLOW_RUN_PAYLOAD_DAYS"):
        me_settings.periods_from({"FLOW_RUN_PAYLOAD_DAYS": "31"})


def test_every_category_states_purpose_and_the_retention_in_force() -> None:
    periods = me_settings.Periods(RunRetention(3, 10, 30), Retention(6, 2), 21)
    doc = me_settings.summary_of({}, 100, periods)
    _titled(doc)
    kept = {c["id"]: c["retention"] for c in doc["categories"]}
    purpose = {c["id"]: c["purpose"] for c in doc["categories"]}
    assert set(kept) == set(me_settings.CATEGORIES)
    for cid, text in kept.items():
        assert all(text.values()) and all(purpose[cid].values()), cid
    assert "3 Tage" in kept["runs"]["de"] and "10 Tage" in kept["runs"]["de"]
    assert "30 days" in kept["runs"]["en"]
    assert "6 Jahre" in kept["decisions"]["de"] and "after 2 years" in kept["decisions"]["en"]
    assert "21 Tage" in kept["deputies"]["de"] and "21 days" in kept["deputies"]["en"]
    assert "30 Tage" in kept["notifications"]["de"]
    assert "90 Tagen" in kept["records"]["de"] and "3 years" in kept["records"]["en"]
    # Another installation, another text: nothing is fixed in the code.
    other = me_settings.summary_of({}, 100, me_settings.Periods(RunRetention(1, 1, 1)))
    runs = next(c for c in other["categories"] if c["id"] == "runs")["retention"]
    assert "1 Tag " in runs["de"] and "1 day " in runs["en"]
    plain = me_settings.summary_of({}, 100, me_settings.Periods(evidence=Retention(1, 0)))
    decisions = next(c for c in plain["categories"] if c["id"] == "decisions")["retention"]
    assert decisions["en"] == "1 year as evidence, with a pseudonym instead of your name."


def test_the_summary_over_the_api_names_the_periods_of_the_installation(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.pseudonyms = PSEUDONYMS
            control.me_periods = me_settings.Periods(RunRetention(3, 10, 30), Retention(6, 2), 21)
            summary = await _get(r, PREFIX + "/me/data/summary", **ANNA)
            assert summary.status_code == 200, summary.text
            doc = summary.json()
            _titled(doc)
            kept = {c["id"]: c["retention"]["de"] for c in doc["categories"]}
            assert "3 Tage" in kept["runs"] and "21 Tage" in kept["deputies"]

    run(body())


async def _exported(r: ApiRig, person: str) -> list[dict[str, Any]]:
    """The entries ``person.data_exported`` of ``person`` on the chain."""
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [b for b in bodies if b["action"] == "person.data_exported" and b["object"] == person]


def test_the_own_data_is_bounded_per_person_and_chained_once_a_day(
    dsn: str,  # noqa: F811
    monkeypatch: Any,
) -> None:
    async def scan(*_args: Any) -> Any:
        raise AssertionError("the governance chain is not read for a person")

    # The chain is never scanned for a person: it is not indexed by person
    # and the self-service answer leaves it out anyway.
    monkeypatch.setattr(SubjectRights, "_chain_of", scan)

    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.pseudonyms = PSEUDONYMS
            await _people(r)
            me = {"sub": "u-1"}
            paths = (PREFIX + "/me/data/export", PREFIX + "/me/data/summary")
            # Summary and export draw from one shared bucket per person.
            for n in range(me_settings.DATA_BURST):
                answer = await _get(r, paths[n % 2], **fresh(**me))
                assert answer.status_code == 200, answer.text  # noqa: PLR2004
            for path in paths:
                limited = await _get(r, path, **fresh(**me))
                assert (limited.status_code, limited.json()["code"]) == (
                    429,
                    "rate_limited",
                )
                assert int(limited.headers["retry-after"]) >= 1
            tokens = await r.env.pool.fetchval(
                "SELECT tokens FROM flow_api.rate_buckets WHERE subject = $1",
                "person-data:P-u-1",
            )
            assert tokens is not None and tokens < 1
            # Another person is not bound by it.
            assert (await _get(r, paths[0], **fresh(**BEA))).status_code == 200  # noqa: PLR2004
            # Five exports leave one entry of the day, not one per export.
            [entry] = await _exported(r, "P-u-1")
            assert entry["actor"] == "P-u-1"
            assert entry["detail"] == {"phase": "done", "once_per": "day"}
            assert len(await _exported(r, "P-bea")) == 1

    run(body())


def test_two_persons_of_the_same_name_are_told_apart_by_what_the_administrator_gave(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            # A person who gave themselves the name of a colleague.
            await person(r, "P-mallory", "mallory.x", display="Xaver Ernst")
            # A login that is a mail address is never shown, not even in part.
            await person(r, "P-0a1b2c3d4e", "x.ernst@example.org", display="Xaver Ernst")
            found = (await _get(r, PERSONS + "?q=xaver", **ANNA)).json()["persons"]
            assert sorted((p["id"], p["display"]) for p in found) == [
                ("P-0a1b2c3d4e", "Xaver Ernst (#P-0a1b2c)"),
                ("P-mallory", "Xaver Ernst (ma….x)"),
                ("P-xaver", "Xaver Ernst (xa…st)"),
            ]
            assert "example" not in json.dumps(found)
            # Every display stays within the bound of the contract.
            await person(r, "P-long", "l" * 40, display="Xaver " + "L" * 120)
            found = (await _get(r, PERSONS + "?q=xaver", **ANNA)).json()["persons"]
            assert all(len(p["display"]) <= me_settings.DISPLAY_MAX for p in found)
            assert me_settings.login_hint("ab", "P-1") == "a…"
            assert me_settings.login_hint("abcd", "P-1") == "a…d"
            assert me_settings.login_hint("", "P-12345678901") == "#P-123456"

    run(body())


def test_the_own_export_leaves_out_texts_that_may_speak_of_others(monkeypatch: Any) -> None:
    # Titles of approval tasks and reasons of hand-overs and delegations
    # were written for the run or by others, under rights of that time; the
    # export counts the rows and leaves the texts to the officer's request.
    rows: dict[str, list[dict[str, Any]]] = {
        "approval_tasks": [{"id": 1, "title": "Pay Bea's invoice", "state": "open"}],
        "delegations": [{"id": 2, "delegate": "P-x", "reason": "Bea is ill"}],
        "handovers": [{"id": 3, "to_person": "P-u-1", "reason": "Bea left"}],
        "approval_votes": [{"task_id": 1}],
    }

    async def of_person(_self: Any, _person: str, *, chain: bool = True) -> dict[str, Any]:
        assert chain is False
        return {k: [dict(v) for v in vs] for k, vs in rows.items()}

    class Layer:
        async def find_runs(self, **_kw: Any) -> list[Any]:
            return []

    class Pool:
        async def fetch(self, *_args: Any) -> list[Any]:
            return []

    monkeypatch.setattr(SubjectRights, "_of_person", of_person)
    subjects = SubjectRights(Pool(), Layer(), PSEUDONYMS)  # type: ignore[arg-type]
    data = run(subjects.self_export("P-u-1"))
    assert data["approval_tasks"] == [{"id": 1, "state": "open"}]
    assert data["delegations"] == [{"id": 2, "delegate": "P-x"}]
    assert data["handovers"] == [{"id": 3, "to_person": "P-u-1"}]
    assert "Bea" not in json.dumps(data)
    counts = {c["id"]: c["count"] for c in me_settings.summary_of(data, 1000)["categories"]}
    # Tasks and votes are decisions; delegations and hand-overs are deputies.
    assert (counts["decisions"], counts["deputies"]) == (2, 2)


def test_of_two_changes_under_one_tag_the_second_gets_412(
    dsn: str,  # noqa: F811
    monkeypatch: Any,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _people(r)
            await _bind(r, "P-anna", "/sales")
            item = {"delegate": "P-xaver", "folder": "/sales", "until": _day(14)}
            made = (await _post(r, ITEMS, item, **fresh(**ANNA))).json()["item"]
            path = f"{ITEMS}/{made['id']}"
            # Both requests read the item before either wrote: the check of
            # the tag before the store passes for both.
            before = await r.api.access.delegation(int(made["id"]))
            assert before is not None
            seen = dict(before)

            async def snapshot(*_args: Any) -> dict[str, Any]:
                return seen

            monkeypatch.setattr(me_settings, "_own_item", snapshot)
            first = await _post(
                r, path + "/renew", {"until": _day(20)}, etag=made["etag"], **fresh(**ANNA)
            )
            assert first.status_code == 201, first.text
            for operation, payload in (("renew", {"until": _day(30)}), ("end", {})):
                second = await _post(
                    r, f"{path}/{operation}", payload, etag=made["etag"], **fresh(**ANNA)
                )
                assert second.status_code == 412, (operation, second.text)
                assert second.json()["code"] == "stale"
            # Only the first change took place: one renewal, nothing ended twice.
            rows = await r.env.pool.fetch(
                "SELECT id, renews, ended_at IS NULL AS active FROM flow_access.delegations"
                " ORDER BY id"
            )
            assert [(x["renews"], x["active"]) for x in rows] == [
                (None, False),
                (int(made["id"]), True),
            ]
            # The store refuses a stale tag itself, whoever calls it.
            with pytest.raises(AccessStoreError, match="stale"):
                await r.api.access.end_delegation(
                    int(made["id"]), actor="P-anna", check=lambda _row: False
                )

    run(body())


def test_with_the_preference_from_the_core_flow_has_no_channel_choice_of_its_own(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-38-A5 (ADR 0153): with ``FLOW_PREFS_URL`` the channel, the quiet
    hours, the digest and the muting of information notices are set in My
    area of the platform only. Flow offers none of them and refuses a write
    of them on both routes; only the language of its notifications stays."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _channels(r)
            await _bind(r, "P-anna", "/sales")
            control = r.api.control
            assert isinstance(control, LocalControl)
            # flow-api and flow-control both know that the core decides.
            r.api.core_preference = True
            control.notifications.core_preference = True
            doc = (await _get(r, SETTINGS, **ANNA)).json()
            # The group with the channel choice is left out (contract: a group
            # the person may not use); the deputies and the workflows stay.
            assert set(doc["groups"]) == {"deputies", "workflows"}
            group = SETTINGS + "/notifications"
            refused = await _put(r, group, GROUP, "*", **ANNA)
            assert (refused.status_code, refused.json()["code"]) == (404, "unknown_group")
            prefs = PREFIX + "/me/notification-preferences"
            shown = (await _get(r, prefs, **ANNA)).json()
            assert not {"channels", "mute_info", "quiet_hours", "digest", "available"} & set(shown)
            assert shown["locale"] == "de"
            assert shown["set_in_core"] == ["channels", "mute_info", "quiet_hours", "digest"]
            for key, value in (
                ("channels", ["mail"]),
                ("mute_info", True),
                ("quiet_hours", True),
                ("digest", "daily"),
            ):
                answer = await _put(r, prefs, {"locale": "en", key: value}, None, **ANNA)
                assert answer.status_code == 400, (key, answer.text)
                assert answer.json()["code"] == "FLOW-API-INVALID-REQUEST"
            # Nothing of the refused writes was stored.
            stored = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_api.notification_preferences"
            )
            assert stored == 0
            # The language is Flow's own and is still kept.
            english = await _put(r, prefs, {"locale": "en"}, None, **ANNA)
            assert english.status_code == 200, english.text
            assert english.json()["locale"] == "en"
            row = await r.env.pool.fetchrow(
                "SELECT channels, mute_info, quiet_hours, digest, locale"
                " FROM flow_api.notification_preferences"
            )
            assert dict(row) == {
                "channels": None,
                "mute_info": False,
                "quiet_hours": False,
                "digest": "off",
                "locale": "en",
            }

    run(body())
