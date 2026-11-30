"""The check of the assignees of an approval against the installation
(FLO-05, FLO-30; addendum to ADR 0077).

An assignee role that is no role of the installation is an error; a group or
a person the directory does not know is an error where the directory is the
source (way a, SCIM); with an external issuer and no directory an unknown
group is a warning that names the group and says that only the token
decides. A step whose assignees can never reach a person is not releasable
where a directory exists. The findings stand at the step, in plain text.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import uuid
from typing import Any

from api_support import ALL, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_definition.codes import SHOWN_CODES
from papaia_flow_definition.strict_yaml import load
from papaia_flow_services import assignee_check, drafts, problems
from papaia_flow_services.api import PREFIX
from papaia_flow_services.directory import Directory, Person

UNKNOWN = "FLOW-APPROVAL-ASSIGNEE-UNKNOWN"
UNCHECKED = "FLOW-APPROVAL-GROUP-UNCHECKED"
NOBODY = "FLOW-APPROVAL-ASSIGNEE-NOBODY"
ROLE_UNCHECKED = "FLOW-APPROVAL-ROLE-UNCHECKED"

DEFINITION = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: check-offer
  folder: sales
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: release
      type: approval@1
      title: Angebot freigeben
      assignees: ASSIGNEES
      outcomes: [approved, rejected]
    - id: done
      type: end@1
      outcome: succeeded
"""


def _text(assignees: str) -> str:
    return DEFINITION.replace("ASSIGNEES", assignees)


async def _issues(r: ApiRig, assignees: str) -> list[dict[str, Any]]:
    return await assignee_check.issues(r.env.pool, load(_text(assignees)).data)


async def _directory(r: ApiRig) -> None:
    await Directory(r.env.pool, "idp").reconcile([
        Person("P-ben", "kc-ben", "ben", True, ("/sales/clerk",), roles=("flow-reviewer",)),
        Person("P-cem", "kc-cem", "cem", True, (), roles=("flow-author",)),
    ])  # fmt: skip


def _codes(found: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [(i["code"], i["severity"], i["values"]["name"]) for i in found]


def test_known_assignees_pass_with_a_directory(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _directory(r)
            for assignees in (
                "{roles: [flow-reviewer]}",
                "{groups: [clerk]}",
                "{groups: [/sales/clerk]}",
                "{persons: [P-ben]}",
            ):
                assert await _issues(r, assignees) == [], assignees

    run(body())


def test_an_unknown_role_group_or_person_is_an_error_with_a_directory(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _directory(r)
            found = await _issues(r, "{roles: [einkauf], groups: [/x/y], persons: [P-zoe, P-ben]}")
            assert _codes(found) == [
                (UNKNOWN, "error", "P-zoe"),
                (UNKNOWN, "error", "/x/y"),
                (UNKNOWN, "error", "einkauf"),
            ]
            assert {i["step"] for i in found} == {"release"}
            assert {i["field"] for i in found} == {"assignees"}
            assert [i["values"]["kind"] for i in found] == ["person", "group", "role"]
            # A role is no group: the group flow-reviewer is unknown here.
            (group,) = await _issues(r, "{groups: [flow-reviewer], persons: [P-ben]}")
            assert (group["code"], group["values"]["name"]) == (UNKNOWN, "flow-reviewer")

    run(body())


def test_a_step_that_reaches_nobody_is_not_releasable_with_a_directory(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _directory(r)
            # A role of the installation nobody holds: no unknown name, but nobody.
            found = await _issues(r, "{roles: [flow-auditor]}")
            assert _codes(found) == [(NOBODY, "error", "flow-auditor")]
            # An expression is decided at run time; the check does not guess.
            assert await _issues(r, '{expression: "${trigger.data.who}"}') == []

    run(body())


def test_without_a_directory_an_unknown_group_is_a_warning(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            found = await _issues(r, "{groups: [/sales/clerk], persons: [P-zoe]}")
            # Persons and groups come with the token: only the group is named.
            assert _codes(found) == [(UNCHECKED, "warning", "/sales/clerk")]
            # A role that is no role of the installation stays an error.
            (role,) = await _issues(r, "{roles: [einkauf]}")
            assert (role["code"], role["severity"]) == (UNKNOWN, "error")
            assert await _issues(r, "{roles: [flow-reviewer]}") == []

    run(body())


def test_the_codes_have_plain_texts_in_both_languages() -> None:
    for code in (UNKNOWN, UNCHECKED, NOBODY, ROLE_UNCHECKED):
        assert code in SHOWN_CODES
        for lang in problems.LANGUAGES:
            entry = problems.describe(code, lang)
            assert entry["title"] != code


def test_the_plan_and_the_release_refuse_an_unknown_role(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _directory(r)
            admin = auth("flow-admin", sub="adm", groups=(ALL,), key=str(uuid.uuid4()))
            text = _text("{roles: [einkauf]}")
            planned = await r.http.post(
                PREFIX + "/workflows/plan", json={"definition": text}, headers=admin
            )
            assert planned.status_code == 200, planned.text
            assert planned.json()["ok"] is False
            assert UNKNOWN in [i["code"] for i in planned.json()["issues"]]
            checked = await r.http.post(
                PREFIX + "/workflows/assignees", json={"definition": text}, headers=admin
            )
            assert checked.status_code == 200, checked.text
            assert [i["code"] for i in checked.json()["issues"]] == [UNKNOWN]
            applied = await r.http.post(
                PREFIX + "/workflows", json={"definition": text, "state": "active"}, headers=admin
            )
            assert applied.status_code == 422, applied.text
            assert UNKNOWN in [i["code"] for i in applied.json()["issues"]]
            released = await r.http.post(
                PREFIX + "/releases", json={"definition": text}, headers=admin
            )
            assert released.status_code == 422, released.text
            assert UNKNOWN in [i["code"] for i in released.json()["issues"]]

    run(body())


async def _scim(r: ApiRig) -> None:
    """A SCIM directory: persons and groups, no roles (``roles`` stays NULL)."""
    directory = Directory(r.env.pool, "scim")
    for person in (
        Person("P-ben", "scim-ben", "ben", True, ("/sales/clerk",)),
        Person("P-cem", "scim-cem", "cem", True, ()),
    ):
        await directory.put_person(person, origin="scim", actor="scim-client", groups=True)


def test_a_scim_directory_keeps_a_role_step_releasable(dsn: str) -> None:  # noqa: F811
    """SCIM records no roles: the token's roles decide, so a step for a role
    is a warning that says so, never "reaches nobody" (addendum to ADR 0077)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _scim(r)
            found = await _issues(r, "{roles: [flow-reviewer]}")
            assert _codes(found) == [(ROLE_UNCHECKED, "warning", "flow-reviewer")]
            assert found[0]["path"] == "/spec/steps/0/assignees/roles/0"
            assert assignee_check.errors(found) == []
            # A role that is no role of Flow stays an error; groups and
            # persons are still checked against the directory.
            (role,) = await _issues(r, "{roles: [einkauf]}")
            assert (role["code"], role["severity"]) == (UNKNOWN, "error")
            assert await _issues(r, "{groups: [/sales/clerk]}") == []
            # A step that also names a reachable person: the role still warns.
            mixed = await _issues(r, "{roles: [flow-reviewer], persons: [P-ben]}")
            assert _codes(mixed) == [(ROLE_UNCHECKED, "warning", "flow-reviewer")]
            admin = auth("flow-admin", sub="adm", groups=(ALL,), key=str(uuid.uuid4()))
            released = await r.http.post(
                PREFIX + "/releases",
                json={"definition": _text("{roles: [flow-reviewer]}")},
                headers=admin,
            )
            assert released.status_code == 201, released.text

    run(body())


def test_a_role_recorded_by_the_directory_is_no_role_of_flow(dsn: str) -> None:  # noqa: F811
    """The realm's default composite roles are recorded for every person;
    they are no role of Flow and never name who decides."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            defaults = ("default-roles-flow", "offline_access", "uma_authorization")
            await Directory(r.env.pool, "idp").reconcile([
                Person("P-ben", "kc-ben", "ben", True, (), roles=("flow-reviewer", *defaults)),
            ])  # fmt: skip
            for role in defaults:
                (found,) = await _issues(r, f"{{roles: [{role}]}}")
                assert (found["code"], found["severity"]) == (UNKNOWN, "error"), role
            assert await _issues(r, "{roles: [flow-reviewer]}") == []
            assert assignee_check.unknown_roles(["offline_access", "flow-operator"]) == [
                "offline_access"
            ]

    run(body())


def test_the_editor_check_refuses_a_definition_over_the_draft_limit(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            admin = auth("flow-author", sub="aut", groups=(ALL,), key=str(uuid.uuid4()))
            big = "#" * (drafts.DEFINITION_MAX_BYTES + 1)
            refused = await r.http.post(
                PREFIX + "/workflows/assignees", json={"definition": big}, headers=admin
            )
            assert (refused.status_code, refused.json()["code"]) == (
                400,
                "FLOW-API-INVALID-REQUEST",
            )

    run(body())
