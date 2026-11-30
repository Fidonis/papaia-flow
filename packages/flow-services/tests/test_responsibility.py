"""OPS-24-A2, OPS-24-A3 (GV-18, GV-20; ADR 0167): the deputy of a workflow
and the highest data class of each build role.

The first part needs no database: the rules, the setting and the inventory
item. The API part needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from api_support import ALL, HELLO, ApiRig, api_rig, auth, classed
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.matrix import Action, capable
from papaia_flow_access.model import Principal, RealmRole
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import inventory, responsibility
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.commands import GOVERNED
from papaia_flow_services.connections import UseRights
from papaia_flow_services.inventory import WorkflowFacts
from papaia_flow_services.problems import STATUS, describe
from papaia_flow_services.responsibility import Ceilings, ceilings_from, deputy_problem

TODAY = dt.date(2026, 11, 23)
OWNER = "P-anna"
DEPUTY = "P-bert"
WRITES = ("tool:files/move_file:write",)


# -- without a database ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("owner_active", "deputy", "deputy_active", "reason"),
    [
        (True, "", None, "deputy_missing"),
        (True, OWNER, True, "deputy_is_owner"),
        (True, DEPUTY, False, "deputy_inactive"),
        (True, DEPUTY, None, "deputy_inactive"),
        (False, DEPUTY, True, "owner_inactive"),
        (None, DEPUTY, True, "owner_inactive"),
        (True, DEPUTY, True, ""),
    ],
)
def test_owner_and_deputy_are_two_different_active_persons(
    owner_active: bool | None, deputy: str, deputy_active: bool | None, reason: str
) -> None:
    """GV-18: no deputy, the owner as deputy, or one of both not active is refused."""
    assert deputy_problem(OWNER, owner_active, deputy, deputy_active) == reason


def test_no_role_but_the_build_roles_may_build() -> None:
    """OPS-24-A3: building is a role; nobody builds without being given one."""
    now = dt.datetime(2026, 11, 23, tzinfo=dt.UTC)
    builders = set()
    for role in RealmRole:
        who = Principal(subject="s", person_id="", roles=frozenset({role.value}), service=True)
        if capable(who, Action.EDIT_DRAFT, now):
            builders.add(role.value)
    assert builders == set(responsibility.BUILD_ROLES)
    nobody = Principal(subject="s", person_id="P-s", roles=frozenset())
    assert not capable(nobody, Action.EDIT_DRAFT, now)
    assert Ceilings().of(["flow-user", "flow-reviewer", "flow-operator", "flow-auditor"]) is None


def test_the_ceiling_is_set_per_build_role() -> None:
    """OPS-24-A3: one highest class per build role; above it the role cannot submit."""
    ceilings = ceilings_from("flow-author=internal, flow-admin=special")
    assert dict(ceilings.by_role) == {
        "flow-author": "internal",
        "flow-admin": "special",
        "flow-deployer": "confidential",
    }
    assert ceilings.allows(["flow-author"], "internal")
    assert not ceilings.allows(["flow-author"], "partner_contact")
    assert ceilings.allows(["flow-author", "flow-admin"], "special")
    assert not ceilings.allows(["flow-admin"], "professional_secret")
    assert not ceilings.allows(["flow-user"], "public")
    # A class that is not on the scale is above every ceiling.
    assert not ceilings.allows(["flow-admin"], "secret")
    assert ceilings.highest() == "special"


def test_the_default_ceiling_is_confidential_for_each_build_role() -> None:
    for text in (None, "", " , "):
        ceilings = ceilings_from(text)
        assert set(ceilings.by_role.values()) == {"confidential"}
        assert ceilings.allows(["flow-author"], "confidential")
        assert not ceilings.allows(["flow-author"], "special")


@pytest.mark.parametrize(
    "text",
    [
        "flow-user=internal",
        "flow-author=secret",
        "flow-author",
        "flow-author=internal,flow-author=public",
        "author=internal",
    ],
)
def test_a_setting_that_is_not_understood_refuses_the_start(text: str) -> None:
    with pytest.raises(ValueError, match="FLOW_BUILD_MAX_CLASS"):
        ceilings_from(text)


def _facts(**changes: Any) -> WorkflowFacts:
    base: dict[str, Any] = {
        "workflow": "a5-continuous",
        "status": "active",
        "owner": OWNER,
        "created_on": dt.date(2026, 11, 1),
        "data": {"spec": {"data_class": "internal"}},
        "capabilities": WRITES,
        "version": "1.0",
        "owner_active": True,
        "last_used_on": TODAY,
        "deputy": DEPUTY,
        "deputy_active": True,
    }
    return WorkflowFacts(**(base | changes))


def test_inventory_names_the_deputy_and_marks_a_missing_one() -> None:
    """PLT-67-A1: the inventory carries the deputy; GV-18 marks a missing one."""
    named = inventory.item(_facts(), today=TODAY)
    assert named["deputy_sub"] == DEPUTY
    assert "deputy_missing" not in named["flags"]
    for changes in (
        {"deputy": ""},
        {"deputy_active": False},
        {"deputy_active": None},
        {"deputy": OWNER},
    ):
        got = inventory.item(_facts(**changes), today=TODAY)
        assert "deputy_missing" in got["flags"], changes
    reading = _facts(deputy="", capabilities=("tool:files/list_files:read",))
    assert "deputy_missing" not in inventory.item(reading, today=TODAY)["flags"]
    items = [
        inventory.item(_facts(), today=TODAY),
        inventory.item(_facts(workflow="b", deputy=""), today=TODAY),
    ]
    doc = inventory.document(items, today=TODAY)
    assert inventory.problems(doc) == []


def test_inventory_marks_a_class_above_every_build_role() -> None:
    """GV-16 flag ``class_above_role``: no build role may submit the class any more."""
    special = _facts(data={"spec": {"data_class": "special"}})
    assert "class_above_role" in inventory.item(special, today=TODAY)["flags"]
    wide = ceilings_from("flow-admin=special")
    assert "class_above_role" not in inventory.item(special, today=TODAY, ceilings=wide)["flags"]
    low = ceilings_from("flow-author=public,flow-admin=public,flow-deployer=public")
    flags = inventory.item(_facts(), today=TODAY, ceilings=low)["flags"]
    assert flags == ["class_above_role"]
    doc = inventory.document([inventory.item(special, today=TODAY)], today=TODAY)
    assert inventory.problems(doc) == []


def test_the_operation_and_the_codes_are_declared() -> None:
    op = next(o for o in OPERATIONS if o.name == "set_deputy")
    assert (op.method, op.path, op.action, op.writes) == (
        "PUT",
        "/workflows/{name}/deputy",
        Action.EDIT_DRAFT,
        True,
    )
    assert op.body is not None
    assert op.body["additionalProperties"] is False
    submit = next(o for o in OPERATIONS if o.name == "submit_release")
    assert submit.body is not None
    assert "deputy" in submit.body["properties"]
    # The change is an entry of the governance chain, and so an audit row.
    assert GOVERNED["set_deputy"][0] == "workflow.deputy_set"
    assert STATUS["FLOW-DEPUTY-REQUIRED"] == 422  # noqa: PLR2004
    assert STATUS["FLOW-CLASS-ABOVE-ROLE"] == 403  # noqa: PLR2004
    # GV-18: the text of deputy_required, word for word.
    german = describe("FLOW-DEPUTY-REQUIRED", "de")
    assert " ".join((german["title"], german["cause"], german["next"])) == (
        "Eine Vertretung fehlt. Apps und Abläufe, die schreiben, senden oder löschen, brauchen"
        " eine Vertretung, die bei Ihrer Abwesenheit verantwortlich ist; ohne sie kann nicht"
        " eingereicht werden. Tragen Sie unter „Verantwortung“ eine aktive Person ein, die"
        " nicht Sie selbst sind."
    )


# -- over the API (FLOW_TEST_DSN) -----------------------------------------------------

# A5 moves files (``write``); in the folder the rig binds.
A5 = (
    (Path(__file__).resolve().parents[3] / "deploy/reference/a5-continuous.yaml")
    .read_text(encoding="utf-8")
    .replace("folder: reference", "folder: demo")
)
FILES = {"dev-files": ConnectionBinding("dev-files", "files@1", "provider-files.internal")}


@asynccontextmanager
async def files_rig(url: str) -> AsyncIterator[ApiRig]:
    """The rig with the provider ``files`` and its connection, and three
    persons in the directory: Anna and Bert active, Gerd gone."""
    async with api_rig(url, Environment("dev", connections=dict(FILES)), ("files",)) as r:
        for person, active in (("P-anna", True), ("P-bert", True), ("P-gerd", False)):
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source) VALUES ($1, $1, $1, $2, 'idp')",
                person,
                active,
            )
            # A person the directory knows has the groups the directory names.
            await r.env.pool.execute(
                "INSERT INTO flow_directory.memberships (person_id, group_name) VALUES ($1, $2)",
                person,
                ALL,
            )
        # Authors may use the connection of the files.
        await UseRights(r.env.pool).grant("dev-files", "group", ALL, "dev", actor="rig")
        yield r


async def _send(r: ApiRig, method: str, path: str, body: Any, *roles: str, sub: str) -> Any:
    headers = auth(*roles, sub=sub, key=str(uuid.uuid4()))
    return await r.http.request(method, PREFIX + path, json=body, headers=headers)


async def _draft(r: ApiRig, text: str = A5, sub: str = "anna") -> None:
    body = {"definition": text, "state": "draft"}
    saved = await _send(r, "POST", "/workflows", body, "flow-author", sub=sub)
    assert saved.status_code == 201, saved.text  # noqa: PLR2004


def test_submission_needs_a_deputy_who_is_not_the_owner(dsn: str) -> None:  # noqa: F811
    """PLT-67-A2: no deputy, the owner, an inactive or unknown person: refused."""

    async def body() -> None:
        async with files_rig(dsn) as r:
            await _draft(r)
            for deputy, reason in (
                (None, "deputy_missing"),
                ("P-anna", "deputy_is_owner"),
                ("P-gerd", "deputy_inactive"),
                ("P-nobody", "deputy_inactive"),
            ):
                payload = {"definition": A5} | ({"deputy": deputy} if deputy else {})
                refused = await _send(r, "POST", "/releases", payload, "flow-author", sub="anna")
                assert refused.status_code == 422, refused.text  # noqa: PLR2004
                assert refused.json()["code"] == "FLOW-DEPUTY-REQUIRED"
                assert refused.json()["reason"] == reason
            odd = {"definition": A5, "deputy": "Bert Beispiel"}
            bad = await _send(r, "POST", "/releases", odd, "flow-author", sub="anna")
            assert bad.status_code == 400, bad.text  # noqa: PLR2004
            assert await r.env.val("SELECT count(*) FROM flow_api.releases") == 0

            payload = {"definition": A5, "deputy": "P-bert"}
            sent = await _send(r, "POST", "/releases", payload, "flow-author", sub="anna")
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            stored = "SELECT deputy FROM flow_api.workflow_deputies WHERE workflow = $1"
            assert await r.env.val(stored, "a5-continuous") == "P-bert"
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            entries = [json.loads(c["body"]) for c in chain]
            assert any(e["action"] == "workflow.deputy_set" for e in entries)
            # A workflow that only reads needs no deputy.
            hello = await _send(
                r, "POST", "/releases", {"definition": HELLO}, "flow-author", sub="anna"
            )
            assert hello.status_code == 201, hello.text  # noqa: PLR2004

    run(body())


def test_the_deputy_is_named_per_workflow_and_checked_at_release(dsn: str) -> None:  # noqa: F811
    """GV-18 at the release: a deputy who left stops the activation; the
    inventory shows the deputy and marks the one who left."""

    async def body() -> None:
        async with files_rig(dsn) as r:
            path = "/workflows/a5-continuous/deputy"
            missing = await _send(r, "PUT", path, {"deputy": "P-bert"}, "flow-author", sub="anna")
            assert missing.status_code == 404, missing.text  # noqa: PLR2004
            await _draft(r)
            cases = (
                ({"deputy": "P-anna"}, ("flow-author",), 422),
                ({"deputy": "P-gerd"}, ("flow-author",), 422),
                ({"deputy": "P-bert", "note": "x"}, ("flow-author",), 400),
                ({"deputy": 7}, ("flow-author",), 400),
                ({"deputy": "P-bert"}, ("flow-user",), 403),
            )
            for payload, roles, status in cases:
                got = await _send(r, "PUT", path, payload, *roles, sub="anna")
                assert got.status_code == status, (payload, got.text)
            named = await _send(r, "PUT", path, {"deputy": "P-bert"}, "flow-author", sub="anna")
            assert named.status_code == 200, named.text  # noqa: PLR2004
            assert named.json()["deputy"] == "P-bert"

            sent = await _send(
                r, "POST", "/releases", {"definition": A5}, "flow-author", sub="anna"
            )
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            release = sent.json()
            for slot in release["slots"]:
                approver = {"reviewer": "rev", "data_owner": "dob", "service_account": "sao"}
                decided = await _send(
                    r,
                    "POST",
                    f"/releases/{release['id']}/decision",
                    {"slot": slot, "decision": "approve"},
                    "flow-reviewer",
                    sub=approver[slot],
                )
                assert decided.status_code == 200, decided.text  # noqa: PLR2004
            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET active = false WHERE person_id = 'P-bert'"
            )
            activate = f"/releases/{release['id']}/activate"
            stopped = await _send(r, "POST", activate, None, "flow-operator", sub="otto")
            assert stopped.status_code == 422, stopped.text  # noqa: PLR2004
            assert stopped.json()["reason"] == "deputy_inactive"

            listed = await r.http.get(PREFIX + "/inventory", headers=auth("flow-auditor"))
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            doc = listed.json()
            assert inventory.problems(doc) == []
            a5 = next(i for i in doc["items"] if i["id"] == "flow:workflow:a5-continuous")
            assert a5["owner_sub"] == "P-anna"
            assert a5["deputy_sub"] == "P-bert"
            assert "deputy_missing" in a5["flags"]

            await r.env.pool.execute(
                "UPDATE flow_directory.persons SET active = true WHERE person_id = 'P-bert'"
            )
            done = await _send(r, "POST", activate, None, "flow-operator", sub="otto")
            assert done.status_code == 201, done.text  # noqa: PLR2004

    run(body())


def test_submission_above_the_ceiling_of_the_role_is_refused(dsn: str) -> None:  # noqa: F811
    """PLT-67-A3: per build role a highest data class; above it no submission."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.build_ceilings = ceilings_from("flow-author=internal,flow-admin=confidential")
            partner = classed(HELLO, "partner_contact")
            refused = await _send(
                r, "POST", "/releases", {"definition": partner}, "flow-author", sub="anna"
            )
            assert refused.status_code == 403, refused.text  # noqa: PLR2004
            problem = refused.json()
            assert problem["code"] == "FLOW-CLASS-ABOVE-ROLE"
            assert (problem["data_class"], problem["ceiling"]) == ("partner_contact", "internal")
            # The same definition is within the ceiling of the administrator.
            admin = await _send(
                r, "POST", "/releases", {"definition": partner}, "flow-admin", sub="adm"
            )
            assert admin.status_code == 201, admin.text  # noqa: PLR2004
            # Activating as the editor is held to the ceiling as well.
            applied = await _send(
                r, "POST", "/workflows", {"definition": partner}, "flow-author", sub="anna"
            )
            assert applied.json()["code"] == "FLOW-CLASS-ABOVE-ROLE"
            within = await _send(
                r, "POST", "/releases", {"definition": HELLO}, "flow-author", sub="anna"
            )
            assert within.status_code == 201, within.text  # noqa: PLR2004

    run(body())
