"""Approvals addressed to a role reach the persons of the role (FL-16,
FLO-30, FLO-09; addendum to ADR 0077).

A role names a role of the installation, matched exactly; a group names a
group of the directory. The roles of a person the directory knows come from
the directory (the bundled provider's realm roles, read by the directory
sync); the roles of anybody else come from the signed token. Every list,
read and decision checks the same way, on the server.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import httpx
from api_support import ALL, ApiRig, api_rig, approvals_of, auth, follow_four_eyes
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.directory import Directory, Person

DECIDE = "openid flow:approval.decide"
CONSOLE = "flow-console"
REVIEWER = "flow-reviewer"

WAITING = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: role-offer
  title: Freigabe durch die Prüfung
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
      assignees: ASSIGNEES
      outcomes: [approved, rejected]
      quorum: QUORUM
      ESCALATION
    - id: done
      type: end@1
      outcome: succeeded
"""
NOW = dt.datetime.now(dt.UTC)


def _definition(assignees: str, quorum: int = 1, escalation: str = "") -> str:
    return (
        WAITING.replace("ASSIGNEES", assignees)
        .replace("QUORUM", str(quorum))
        .replace("      ESCALATION\n", escalation)
    )


async def _waiting(r: ApiRig, assignees: str = "{roles: [flow-reviewer]}", **kw: Any) -> int:
    """Release and start ``role-offer`` (started by P-u-1); the task is made."""
    await r.apply(_definition(assignees, **kw))
    run_id = await r.start("role-offer")
    assert await r.env.layer.claim("w1", 5) == []
    await approvals_of(r).sync(now=NOW)
    return run_id


def _who(sub: str, *roles: str, groups: tuple[str, ...] = (ALL,), **kw: Any) -> dict[str, str]:
    return auth("flow-user", *roles, sub=sub, groups=groups, key=str(uuid.uuid4()), **kw)


async def _tasks(r: ApiRig, sub: str, *roles: str, **kw: Any) -> list[dict[str, Any]]:
    answer = await r.http.get(PREFIX + "/me/tasks", headers=_who(sub, *roles, **kw))
    assert answer.status_code == 200, answer.text
    return [t for t in answer.json()["tasks"] if t["kind"] in {"run_approval", "run_form"}]


async def _task(r: ApiRig) -> Any:
    return await r.env.pool.fetchrow(
        "SELECT id, parameter_hash, persons, groups, roles FROM flow_api.approval_tasks"
    )


async def _decide(r: ApiRig, sub: str, *roles: str, **kw: Any) -> httpx.Response:
    task = await _task(r)
    return await r.http.post(
        f"{PREFIX}/approvals/{task['id']}/decision",
        json={"outcome": "approved", "parameter_hash": task["parameter_hash"]},
        headers=_who(sub, *roles, scope=DECIDE, azp=CONSOLE, **kw),
    )


def test_a_role_task_reaches_every_person_of_the_role_and_nobody_else(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting(r)
            task = await _task(r)
            # Stored apart: the role is no group (no silent move of kinds).
            assert (task["persons"], task["groups"], task["roles"]) == ([], [], [REVIEWER])
            for sub in ("ben", "dana"):
                (listed,) = await _tasks(r, sub, REVIEWER)
                assert listed["ref"] == {"run_id": run_id, "task": task["id"]}
            # An author, also in a group named like the role, sees nothing.
            groups = (ALL, "/flow-reviewer", "flow-reviewer")
            assert await _tasks(r, "cem", "flow-author", groups=groups) == []
            shown = await r.http.get(
                f"{PREFIX}/approvals/{task['id']}",
                headers=_who("cem", "flow-author", groups=groups),
            )
            assert (shown.status_code, shown.json()["code"]) == (403, "FLOW-APPROVAL-NOT-ASSIGNED")
            refused = await _decide(r, "cem", "flow-author", groups=groups)
            assert (refused.status_code, refused.json()["code"]) == (
                403,
                "FLOW-APPROVAL-NOT-ASSIGNED",
            )
            # Eva holds the role but no role on the folder: the task is hers
            # and listed, and the page says why it does not open.
            (hers,) = await _tasks(r, "eva", REVIEWER, groups=())
            assert hers["ref"]["task"] == task["id"]
            closed = await r.http.get(
                f"{PREFIX}/approvals/{task['id']}", headers=_who("eva", REVIEWER, groups=())
            )
            assert (closed.status_code, closed.json()["code"]) == (
                403,
                "FLOW-APPROVAL-FOLDER-ROLE",
            )
            seen = await r.http.get(
                f"{PREFIX}/approvals/{task['id']}", headers=_who("ben", REVIEWER)
            )
            assert seen.status_code == 200, seen.text
            done = await _decide(r, "ben", REVIEWER)
            assert done.json()["decided"] is True, done.text
            assert (await r.env.layer.run(run_id)).state == "succeeded"
            # The decision row names how the person was an assignee.
            (vote,) = await r.env.pool.fetch(
                "SELECT person, assigned_as FROM flow_api.approval_votes"
            )
            assert (vote["person"], vote["assigned_as"]) == ("P-ben", "role")

    run(body())


def test_a_group_task_is_not_opened_by_a_role_of_the_same_name(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _waiting(r, "{groups: [flow-reviewer]}")
            task = await _task(r)
            assert (task["groups"], task["roles"]) == (["flow-reviewer"], [])
            assert await _tasks(r, "ben", REVIEWER) == []
            assert len(await _tasks(r, "gina", groups=(ALL, "/teams/flow-reviewer"))) == 1
            refused = await _decide(r, "ben", REVIEWER)
            assert refused.json()["code"] == "FLOW-APPROVAL-NOT-ASSIGNED"
            done = await _decide(r, "gina", groups=(ALL, "/teams/flow-reviewer"))
            assert done.json()["decided"] is True, done.text
            assigned = await r.env.pool.fetchval("SELECT assigned_as FROM flow_api.approval_votes")
            assert assigned == "group"

    run(body())


def test_the_starter_with_the_role_is_refused_also_as_admin(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting(r)
            for roles in ((REVIEWER,), (REVIEWER, "flow-admin")):
                own = await _decide(r, "u-1", *roles)
                assert (own.status_code, own.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
            # The starter's own list does not offer it either.
            assert await _tasks(r, "u-1", REVIEWER) == []
            assert (await r.env.layer.run(run_id)).state == "waiting"

    run(body())


def test_a_quorum_of_two_from_a_role_counts_a_person_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting(r, quorum=2)
            first = await _decide(r, "ben", REVIEWER)
            assert first.json()["votes"] == 1, first.text
            again = await _decide(r, "ben", REVIEWER)
            assert again.json()["code"] == "FLOW-APPROVAL-ALREADY-DECIDED"
            assert (await r.env.layer.run(run_id)).state == "waiting"
            second = await _decide(r, "dana", REVIEWER)
            assert (second.json()["votes"], second.json()["decided"]) == (2, True)
            assert (await r.env.layer.run(run_id)).state == "succeeded"

    run(body())


def test_an_escalation_stage_that_adds_a_role_shows_the_task_to_its_persons(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            escalation = "      escalation:\n        - {after: 1h, add: {roles: [flow-admin]}}\n"
            await _waiting(r, "{persons: [P-lead]}", escalation=escalation)
            assert await _tasks(r, "olga", "flow-admin") == []
            assert (await approvals_of(r).sync(now=NOW + dt.timedelta(hours=2)))["stages"] == 1
            (listed,) = await _tasks(r, "olga", "flow-admin")
            assert listed["title"]["de"].startswith("Eskaliert: ")
            assert (await _task(r))["roles"] == ["flow-admin"]
            done = await _decide(r, "olga", "flow-admin")
            assert done.json()["decided"] is True, done.text

    run(body())


def test_the_directory_decides_the_roles_of_a_person_it_knows(dsn: str) -> None:  # noqa: F811
    """With the bundled provider the directory sync records the realm roles
    of every person; a role removed there takes the open tasks of the role
    from the person at the next sync, whatever the token still says."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            ben = Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=(REVIEWER,))
            dana = Person("P-dana", "kc-dana", "dana", True, (ALL,), roles=(REVIEWER,))
            cem = Person("P-cem", "kc-cem", "cem", True, (ALL,), roles=("flow-author",))
            await directory.reconcile([ben, dana, cem])
            await _waiting(r)
            # Cem's token claims the role; the directory says he does not hold it.
            assert await _tasks(r, "cem", REVIEWER) == []
            assert (await _decide(r, "cem", REVIEWER)).json()["code"] == (
                "FLOW-APPROVAL-NOT-ASSIGNED"
            )
            # Ben's token carries no role here; the directory names it.
            assert len(await _tasks(r, "ben")) == 1
            # The role is removed at the provider: gone after the next sync.
            await directory.reconcile([Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=()),
                                       dana, cem])  # fmt: skip
            assert await _tasks(r, "ben", REVIEWER) == []
            # Locked: refused, nothing is shown.
            await directory.reconcile([dana, cem])
            locked = await r.http.get(PREFIX + "/me/tasks", headers=_who("ben", REVIEWER))
            assert (locked.status_code, locked.json()["detail"]) == (401, "person_locked")
            assert len(await _tasks(r, "dana")) == 1

    run(body())


def test_a_deputy_sees_and_decides_the_role_task_of_the_delegator(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            await directory.reconcile([
                Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=(REVIEWER,)),
                Person("P-xaver", "kc-xaver", "xaver", True, (ALL,), roles=("flow-member",)),
            ])  # fmt: skip
            await _waiting(r)
            await r.api.access.bind(
                SubjectKind.PERSON, "P-ben", "/", FolderRole.VIEWER, r.api.environment.name, "t"
            )
            until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=14)).isoformat()
            made = await r.http.post(
                PREFIX + "/access/delegations",
                json={"delegate": "P-xaver", "folder": "/", "until": until, "reason": "Urlaub"},
                headers=_who("ben"),
            )
            assert made.status_code == 201, made.text
            (listed,) = await _tasks(r, "xaver")
            assert listed["ref"]["on_behalf_of"] == "P-ben"
            task = await _task(r)
            done = await r.http.post(
                f"{PREFIX}/approvals/{task['id']}/decision",
                json={"outcome": "approved", "parameter_hash": task["parameter_hash"],
                      "on_behalf_of": "P-ben"},
                headers=_who("xaver", scope=DECIDE, azp=CONSOLE),
            )  # fmt: skip
            assert done.json()["decided"] is True, done.text

    run(body())


def test_the_notice_of_a_role_task_goes_to_the_persons_of_the_role(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            directory = Directory(r.env.pool, "idp")
            await directory.reconcile([
                Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=(REVIEWER,)),
                Person("P-dana", "kc-dana", "dana", True, (ALL,), roles=(REVIEWER,)),
                Person("P-cem", "kc-cem", "cem", True, (ALL, "/flow-reviewer"),
                       roles=("flow-author",)),
                Person("P-u-1", "kc-u-1", "u-1", True, (ALL,), roles=(REVIEWER,)),
            ])  # fmt: skip
            await _waiting(r)
            rows = await r.env.pool.fetch(
                "SELECT DISTINCT d.person_id FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " WHERE n.kind = 'approval' ORDER BY 1"
            )
            # The starter holds the role but never decides the own run.
            assert [x["person_id"] for x in rows] == ["P-ben", "P-dana"]

    run(body())


def test_four_eyes_off_asks_the_starter_and_counts_them_for_the_reach(dsn: str) -> None:  # noqa: F811
    """ADR 0205: while four eyes are off the starter may decide the own run,
    so the starter is told about the task, sees it and keeps it reachable;
    switched on, the starter no longer counts and the task is marked."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await follow_four_eyes(r, "off")
            directory = Directory(r.env.pool, "idp")
            ben = Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=(REVIEWER,))
            starter = Person("P-u-1", "kc-u-1", "u-1", True, (ALL,), roles=(REVIEWER,))
            await directory.reconcile([ben, starter])
            await _waiting(r)
            rows = await r.env.pool.fetch(
                "SELECT DISTINCT d.person_id FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " WHERE n.kind = 'approval' ORDER BY 1"
            )
            assert [x["person_id"] for x in rows] == ["P-ben", "P-u-1"]
            assert len(await _tasks(r, "u-1", REVIEWER)) == 1
            # Ben loses the role: the starter still reaches the task.
            await directory.reconcile([Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=()),
                                       starter])  # fmt: skip
            assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 0
            await follow_four_eyes(r, "on")
            assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 1
            assert await _tasks(r, "u-1", REVIEWER) == []

    run(body())


def test_a_task_nobody_can_reach_is_named_on_the_run_and_told(dsn: str) -> None:  # noqa: F811
    """All persons of the role are removed later: the run page names the
    reason in plain text and the persons responsible for the workflow are
    told; the task does not silently wait."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "idp")
            ben = Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=(REVIEWER,))
            adm = Person("P-adm", "kc-adm", "adm", True, (ALL,), roles=("flow-admin",))
            await directory.reconcile([ben, adm])
            run_id = await _waiting(r)
            assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 0
            await directory.reconcile([Person("P-ben", "kc-ben", "ben", True, (ALL,), roles=()),
                                       adm])  # fmt: skip
            assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 1
            # Told once, not again on the next round.
            assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 0
            shown = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=_who("adm", "flow-admin"))
            assert shown.status_code == 200, shown.text
            (blocked,) = shown.json()["unreachable_approvals"]
            assert blocked["step"] == "release"
            assert blocked["roles"] == [REVIEWER]
            told = await r.env.pool.fetch(
                "SELECT d.person_id FROM flow_api.notification_deliveries d"
                " JOIN flow_api.notifications n ON n.id = d.notification_id"
                " WHERE n.kind = 'unreachable' AND d.channel = 'tasklist'"
            )
            # The submitter of the release (adm activated it in the rig).
            assert {t["person_id"] for t in told} == {"P-adm"}
            # The role is back: the reason goes.
            await directory.reconcile([ben, adm])
            await approvals_of(r).sync(now=NOW)
            again = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=_who("adm", "flow-admin"))
            assert again.json()["unreachable_approvals"] == []

    run(body())


def test_way_b_the_roles_claim_of_the_token_decides_without_a_directory(dsn: str) -> None:  # noqa: F811
    """An external issuer and no directory (way b, SA-12): the signed token's
    roles claim names the roles; once the role is removed at the provider and
    the person signs in again, the task is gone."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _waiting(r)
            assert len(await _tasks(r, "ben", REVIEWER)) == 1
            assert await _tasks(r, "ben", "flow-member") == []
            refused = await _decide(r, "ben", "flow-member")
            assert refused.json()["code"] == "FLOW-APPROVAL-NOT-ASSIGNED"
            done = await _decide(r, "ben", REVIEWER)
            assert done.json()["decided"] is True, done.text

    run(body())


async def _marked(r: ApiRig) -> tuple[list[Any], list[str], list[Any]]:
    """Marked tasks, chain rows ``approval.unreachable`` and its notices."""
    marked = await r.env.pool.fetch(
        "SELECT id FROM flow_api.approval_tasks WHERE unreachable_at IS NOT NULL"
    )
    chain = [
        c["body"]
        for c in await r.env.pool.fetch("SELECT body FROM flow_gov.chain")
        if '"approval.unreachable"' in c["body"]
    ]
    told = await r.env.pool.fetch(
        "SELECT id FROM flow_api.notifications WHERE kind = 'unreachable'"
    )
    return marked, chain, told


def test_a_role_task_in_a_scim_directory_is_reachable_through_the_token(dsn: str) -> None:  # noqa: F811
    """SCIM records no roles (``roles`` NULL: not recorded, not "none"): the
    token's roles decide, so a role task is neither marked unreachable nor
    announced to persons whose roles nobody knows; no false alarm either."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            directory = Directory(r.env.pool, "scim")
            for person in (
                Person("P-ben", "scim-ben", "ben", True, (ALL,)),
                Person("P-adm", "scim-adm", "adm", True, (ALL,)),
                Person("P-u-1", "scim-u-1", "u-1", True, (ALL,)),
            ):
                await directory.put_person(person, origin="scim", actor="scim-client", groups=True)
            run_id = await _waiting(r)
            for _ in range(2):
                assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 0
            assert await _marked(r) == ([], [], [])
            shown = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=_who("adm", "flow-admin"))
            assert shown.json()["unreachable_approvals"] == []
            # The notice of the new task: the directory cannot name the persons
            # of the role, so nobody is told by name (no widening) and the
            # starter gets no "nobody reached" alarm; the warning says why.
            (notice,) = await r.env.pool.fetch(
                "SELECT id, kind, recipients, undeliverable, warnings"
                " FROM flow_api.notifications WHERE approval_task IS NOT NULL"
            )
            assert (notice["kind"], notice["recipients"], notice["undeliverable"]) == (
                "approval",
                0,
                False,
            )
            assert {"code": "roles_unchecked", "count": 1} in notice["warnings"]
            assert await r.env.pool.fetch("SELECT 1 FROM flow_api.notification_deliveries") == []
            # The person of the role finds and decides the task through the token.
            assert len(await _tasks(r, "ben", REVIEWER)) == 1
            assert await _tasks(r, "ben", "flow-member") == []
            done = await _decide(r, "ben", REVIEWER)
            assert done.json()["decided"] is True, done.text

    run(body())


def test_a_task_of_the_check_group_is_never_marked_unreachable(dsn: str) -> None:  # noqa: F811
    """The check identities of the smoke test reach ``/flow-check`` through
    their token and are never persons of the directory (ADR 0176): the
    smoke example's approval raises no alarm in an installation with a
    directory."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await Directory(r.env.pool, "idp").reconcile([
                Person("P-adm", "kc-adm", "adm", True, (ALL,), roles=("flow-admin",)),
            ])  # fmt: skip
            run_id = await _waiting(r, "{groups: [/flow-check]}")
            for _ in range(2):
                assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 0
            assert await _marked(r) == ([], [], [])
            shown = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=_who("adm", "flow-admin"))
            assert shown.json()["unreachable_approvals"] == []

    run(body())


def test_many_open_tasks_are_marked_in_one_round(dsn: str) -> None:  # noqa: F811
    """The reach of all open tasks is one query per round: a task nobody
    can decide is marked, the others in the same round are not."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await Directory(r.env.pool, "idp").reconcile([
                Person("P-ben", "kc-ben", "ben", True, ("/sales/clerk",), roles=(REVIEWER,)),
                Person("P-adm", "kc-adm", "adm", True, (ALL,), roles=("flow-admin",)),
            ])  # fmt: skip
            await _waiting(r)
            await r.start("role-offer")
            assert await r.env.layer.claim("w1", 5) == []
            await approvals_of(r).sync(now=NOW)
            # One task, then the person loses the role: only that one is marked.
            await r.env.pool.execute(
                "UPDATE flow_api.approval_tasks SET roles = '{}', groups = '{clerk}'"
                " WHERE id = (SELECT min(id) FROM flow_api.approval_tasks)"
            )
            await Directory(r.env.pool, "idp").reconcile([
                Person("P-ben", "kc-ben", "ben", True, ("/sales/clerk",), roles=()),
                Person("P-adm", "kc-adm", "adm", True, (ALL,), roles=("flow-admin",)),
            ])  # fmt: skip
            assert (await approvals_of(r).sync(now=NOW))["unreachable"] == 1
            marked, _chain, _told = await _marked(r)
            last = await r.env.pool.fetchval("SELECT max(id) FROM flow_api.approval_tasks")
            assert [m["id"] for m in marked] == [last]

    run(body())
