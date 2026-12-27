"""Approval tasks of runs, escalation in working time (FA-07, FA-37, SE-18,
SE-28, SE-48, SE-57, T-19, T-26; ADR 0077).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from api_support import ApiRig, api_rig, approvals_of, auth
from engine_support import backdate_wait, dsn, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_services import four_eyes, governance
from papaia_flow_services.api import PREFIX
from papaia_flow_services.platform_catalog import PlatformCatalog
from papaia_flow_services.security_profile import KRITIS, STANDARD

BERLIN = ZoneInfo("Europe/Berlin")
DECIDE = "openid flow:approval.decide"
# The decision client of the bundle (FL-16, FLO-30-A6).
CONSOLE = "flow-console"
CLERKS = ("/flow/all", "/sales/clerk")

OFFER = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: offer
  title: Angebot freigeben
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
      assignees: {groups: [clerk], persons: [P-anna, P-u-1]}
      details: {Kunde: "${trigger.data.kunde}", Stand: fest}
      form:
        schema:
          type: object
          required: [draft]
          properties: {draft: {type: string, maxLength: 40}}
        initial: {draft: "Dear customer"}
      outcomes: [approved, rejected]
      quorum: QUORUM
      due: 2bd
      escalation:
        - {after: 4bh, remind: assignees}
        - {after: 1bd, add: {persons: [P-lead]}}
        - {after: 3bd, then: cancel}
    - id: done
      type: end@1
      outcome: succeeded
"""

CALENDAR = {
    "timezone": "Europe/Berlin",
    "week": {d: ["08:00-17:00"] for d in ("mon", "tue", "wed", "thu", "fri")},
    "holidays": ["2026-12-21"],
}


TASK = "SELECT id, parameter_hash FROM flow_api.approval_tasks"


def berlin(day: int, hour: int) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, tzinfo=BERLIN)


async def _post(r: ApiRig, path: str, body: Any, *roles: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, key=str(uuid.uuid4()), **kw)
    )


async def _waiting_offer(r: ApiRig, quorum: int = 1, text: str = "") -> int:
    """Release and start ``offer``; its wait starts on Friday 2026-12-18 15:00
    (virtual clock: the journal row of the wait is moved there)."""
    set_cal = await _post(
        r, "/calendars", {"folder": "/sales", "calendar": CALENDAR}, "flow-admin", sub="adm"
    )
    assert set_cal.status_code == 200, set_cal.text
    await r.apply((text or OFFER).replace("QUORUM", str(quorum)))
    run_id = await r.start("offer", {"kunde": "Muster GmbH"})  # started by P-u-1
    assert await r.env.layer.claim("w1", 5) == []
    await backdate_wait(r.env.pool, run_id, berlin(18, 15))
    return run_id


def test_a4_reminder_and_both_stages_fall_on_working_time(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r)
            approvals = approvals_of(r)
            moved = await approvals.sync(now=berlin(18, 15))
            assert (moved["tasks"], moved["due_set"]) == (1, 1)
            task = await r.env.pool.fetchrow("SELECT * FROM flow_api.approval_tasks")
            # Friday 15:00 + 2 working days; Monday 21 is a holiday.
            assert task["due_at"] == berlin(23, 15)
            (wait,) = await r.env.layer.waits("approval")
            assert wait.due_at == berlin(23, 15)
            stages = await r.env.pool.fetch(
                "SELECT stage, due_at FROM flow_api.approval_stages ORDER BY stage"
            )
            # 4bh: two hours on Friday, two on Tuesday; 1bd, 3bd keep 15:00.
            assert [s["due_at"] for s in stages] == [berlin(22, 10), berlin(22, 15), berlin(24, 15)]

            assert (await approvals.sync(now=berlin(22, 9)))["stages"] == 0
            assert (await approvals.sync(now=berlin(22, 10)))["stages"] == 1
            reminded = await r.env.pool.fetchval("SELECT reminded_at FROM flow_api.approval_tasks")
            assert reminded == berlin(22, 10)

            lead = auth("flow-user", sub="lead", groups=("/flow/all",))
            before = (await r.http.get(PREFIX + "/me/tasks", headers=lead)).json()["tasks"]
            assert before == []
            assert (await approvals.sync(now=berlin(22, 15)))["stages"] == 1
            after = (await r.http.get(PREFIX + "/me/tasks", headers=lead)).json()["tasks"]
            assert [t["ref"] for t in after] == [{"run_id": run_id, "task": task["id"]}]
            assert dt.datetime.fromisoformat(after[0]["due_at"]) == berlin(23, 15)

            assert (await approvals.sync(now=berlin(24, 15)))["stages"] == 1
            assert (await r.env.layer.run(run_id)).state == "cancelled"
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            assert sum('"approval.escalated"' in c["body"] for c in chain) == 3

    run(body())


def test_the_page_names_the_step_by_its_title_with_the_values_of_the_run(dsn: str) -> None:  # noqa: F811
    """The title of an approval step says what is asked, also with a value of
    the run in it; the person decides on what they read (SE-48)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            titled = OFFER.replace(
                "      type: approval@1\n",
                '      type: approval@1\n      title: "Angebot für ${trigger.data.kunde}"\n',
            )
            assert titled != OFFER
            await _waiting_offer(r, text=titled)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(TASK)
            anna: dict[str, Any] = {"sub": "anna", "person": "P-anna", "groups": ("/flow/all",)}
            shown = await r.http.get(
                PREFIX + f"/approvals/{task['id']}", headers=auth("flow-user", **anna)
            )
            assert shown.json()["title"] == "Angebot für Muster GmbH"
            assert shown.json()["parameters"]["title"] == "Angebot für Muster GmbH"

    run(body())


def test_decision_rules_of_se48_and_t26(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r, quorum=2)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(
                "SELECT id, parameter_hash FROM flow_api.approval_tasks"
            )
            path = f"/approvals/{task['id']}"
            decision = path + "/decision"
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}

            anna: dict[str, Any] = {"sub": "anna", "person": "P-anna", "groups": ("/flow/all",)}
            shown = await r.http.get(PREFIX + path, headers=auth("flow-user", **anna))
            assert shown.json()["parameters"]["form"]["initial"] == {"draft": "Dear customer"}
            # What is decided on, as the author named it, values inserted.
            details = shown.json()["parameters"]["details"]
            assert details == {"Kunde": "Muster GmbH", "Stand": "fest"}
            # The title of the workflow from its definition (FLOW-051).
            assert shown.json()["workflow_title"] == "Angebot freigeben"
            # Who asks and since when, also for a step without details.
            assert shown.json()["since"].startswith("2026-12-18T")
            assert "started_by_name" in shown.json()
            assert shown.json()["parameter_hash"] == task["parameter_hash"]
            stranger = auth("flow-user", sub="zoe", groups=("/flow/all",))
            # Not assigned: 403, the same as for a task that does not exist (FLO-09-A2).
            assert (await r.http.get(PREFIX + path, headers=stranger)).status_code == 403
            # A token with the decision scope decides and does nothing else.
            deciding = auth(
                "flow-user", sub="zoe", groups=("/flow/all",), scope=DECIDE, azp=CONSOLE
            )
            refused = await r.http.get(PREFIX + path, headers=deciding)
            assert (refused.status_code, refused.json()["code"]) == (
                403,
                "FLOW-APPROVAL-SCOPE-DECISION-ONLY",
            )

            # T-19 / SE-48 (b): a token without the scope never decides.
            no_scope = await _post(r, decision, vote, "flow-user", azp=CONSOLE, **anna)
            assert no_scope.json()["code"] == "FLOW-APPROVAL-SCOPE-REQUIRED"
            # FLO-30-A6: a client that is no decision client never decides,
            # whatever scope its token carries; the run waits on.
            for client in ("librechat", "assist-gate", "papaia-studio-gateway", None):
                other = await _post(
                    r, decision, vote, "flow-user", scope=DECIDE, azp=client, **anna
                )
                assert (other.status_code, other.json()["code"]) == (
                    403,
                    "FLOW-APPROVAL-CLIENT-REFUSED",
                )
            assert (await r.env.layer.run(run_id)).state == "waiting"
            # T-26: the person saw other parameters.
            stale = await _post(
                r, decision, {**vote, "parameter_hash": "sha256:" + "0" * 64},
                "flow-user", scope=DECIDE, azp=CONSOLE, **anna,
            )  # fmt: skip
            assert stale.json()["code"] == "FLOW-APPROVAL-STALE"
            # Separation of duties: the starter P-u-1 is named, but never decides.
            own = await _post(r, decision, vote, "flow-user", sub="u-1", scope=DECIDE, azp=CONSOLE)
            assert (own.status_code, own.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
            bad_form = await _post(
                r, decision, {**vote, "form": {"draft": "x" * 41}},
                "flow-user", scope=DECIDE, azp=CONSOLE, **anna,
            )  # fmt: skip
            assert bad_form.json()["code"] == "FLOW-API-INVALID-REQUEST"

            first = await _post(r, decision, vote, "flow-user", scope=DECIDE, azp=CONSOLE, **anna)
            assert first.json() == {
                "task": task["id"], "outcome": "approved", "votes": 1, "quorum": 2,
                "decided": False, "selbstfreigabe": False,
            }  # fmt: skip
            again = await _post(r, decision, vote, "flow-user", scope=DECIDE, azp=CONSOLE, **anna)
            assert again.json()["code"] == "FLOW-APPROVAL-ALREADY-DECIDED"
            assert (await r.env.layer.run(run_id)).state == "waiting"

            # A clerk by group, with an edited draft, completes the quorum.
            clerk = await _post(
                r, decision, {**vote, "form": {"draft": "Dear Ms Huber"}},
                "flow-user", sub="c-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert clerk.json()["decided"] is True, clerk.text
            view = await r.env.layer.run(run_id)
            assert view.state == "succeeded"
            assert view.steps[0].output == {
                "decision": "approved",
                "form": {"draft": "Dear Ms Huber"},
                "decided_by": ["P-anna", "P-c-1"],
            }
            # SE-57: one evidence row per vote, bound to digest and parameters.
            evidence = await r.env.pool.fetch(
                "SELECT business_key, slot, decision, person, parameter_hash"
                " FROM flow_gov.approval_evidence WHERE slot LIKE 'task:%' ORDER BY seq"
            )
            assert [(e["person"], e["decision"]) for e in evidence] == [
                ("P-anna", "approved"),
                ("P-c-1", "approved"),
            ]
            assert {e["business_key"] for e in evidence} == {f"run/{run_id}"}
            assert {e["parameter_hash"] for e in evidence} == {task["parameter_hash"]}
            # The form is run data and no longer kept with the votes.
            forms = await r.env.pool.fetch("SELECT form FROM flow_api.approval_votes")
            assert {f["form"] for f in forms} == {None}

    run(body())


def test_deputy_decides_for_an_assignee(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(
                "SELECT id, parameter_hash FROM flow_api.approval_tasks"
            )
            await r.api.access.bind(
                SubjectKind.PERSON, "P-anna", "/", FolderRole.VIEWER, r.api.environment.name, "t"
            )
            until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=14)).isoformat()
            made = await _post(
                r, "/access/delegations",
                {"delegate": "P-xaver", "folder": "/", "until": until, "reason": "holiday"},
                "flow-user", sub="anna", person="P-anna",
            )  # fmt: skip
            assert made.status_code == 201, made.text
            vote = {
                "outcome": "approved",
                "parameter_hash": task["parameter_hash"],
                "on_behalf_of": "P-anna",
            }
            done = await _post(
                r, f"/approvals/{task['id']}/decision", vote,
                "flow-user", sub="xaver", groups=("/flow/all",), scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert done.json()["decided"] is True, done.text
            (row,) = await r.env.pool.fetch(
                "SELECT person, deputy FROM flow_gov.approval_evidence WHERE slot LIKE 'task:%'"
            )
            assert (row["person"], row["deputy"]) == ("P-anna", "P-xaver")
            assert (await r.env.layer.run(run_id)).state == "succeeded"

    run(body())


async def _delegate(r: ApiRig, delegator: str, delegate: str) -> None:
    """``delegator`` (sub without the ``P-``) names ``delegate`` as deputy (SE-28)."""
    await r.api.access.bind(
        SubjectKind.PERSON, f"P-{delegator}", "/", FolderRole.VIEWER, r.api.environment.name, "t"
    )
    until = (dt.datetime.now(dt.UTC) + dt.timedelta(days=14)).isoformat()
    made = await _post(
        r, "/access/delegations",
        {"delegate": delegate, "folder": "/", "until": until, "reason": "holiday"},
        "flow-user", sub=delegator,
    )  # fmt: skip
    assert made.status_code == 201, made.text


async def _follow(r: ApiRig, setting: four_eyes.Setting, profile: str = STANDARD) -> None:
    """The profile of the deciding installation (activation under kritis
    asks for a change note, which is not the point here) and the setting
    flow-control follows and records for flow-api."""
    r.api.control.security_profile = profile  # type: ignore[attr-defined]
    r.api.control.releases.four_eyes = setting  # type: ignore[attr-defined]
    await four_eyes.record(r.env.pool, on=setting.on())


async def _own_tasks(r: ApiRig, sub: str) -> list[Any]:
    answer = await r.http.get(
        PREFIX + "/me/tasks", headers=auth("flow-user", sub=sub, groups=CLERKS)
    )
    assert answer.status_code == 200, answer.text
    return [t["ref"] for t in answer.json()["tasks"] if t["id"].startswith("flow:approval:")]


async def _decided_entries(r: ApiRig) -> list[dict[str, Any]]:
    """The outcome entries of ``approval.decided`` in the chain."""
    entries, _ = await governance.load(r.env.pool)
    bodies = [json.loads(e.body) for e in entries]
    return [
        b["detail"]
        for b in bodies
        if b["action"] == "approval.decided" and b["detail"].get("phase") == "done"
    ]


@pytest.mark.parametrize(
    ("profile", "setting"), [(STANDARD, True), (KRITIS, False), (KRITIS, True)]
)
def test_self_approval_is_refused_while_four_eyes_are_on(
    dsn: str,  # noqa: F811
    profile: str,
    setting: bool,
) -> None:
    """FLO-30-A1/A2 with E-18 (ADR 0205): under ``kritis`` four eyes are
    always on, under ``standard`` they follow ``approvals.four_eyes``. While
    on, nobody who caused the run decides its approval: not as
    administrator, not through a deputy, and the task is not listed."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r)  # started by P-u-1, who is assigned
            followed = four_eyes.Setting(kritis=profile == KRITIS, catalog=lambda: setting)
            await _follow(r, followed, profile)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(TASK)
            decision = f"/approvals/{task['id']}/decision"
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}
            assert await _own_tasks(r, "u-1") == []

            # A1: the initiator, also a clerk and an administrator.
            for roles in (("flow-user",), ("flow-admin",)):
                own = await _post(
                    r, decision, vote, *roles, sub="u-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE
                )
                assert (own.status_code, own.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
                assert own.json()["title"] == "You do not approve your own run."
            # A2 (a): the deputy inherits the exclusion of the initiator.
            await _delegate(r, "u-1", "P-xaver")
            deputy = await _post(
                r, decision, {**vote, "on_behalf_of": "P-u-1"},
                "flow-user", sub="xaver", groups=("/flow/all",), scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert (deputy.status_code, deputy.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
            # The run still waits; no vote and no evidence was written.
            assert (await r.env.layer.run(run_id)).state == "waiting"
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.approval_votes") == 0
            # A2 (b): another clerk decides in their own name; the evidence names them.
            clerk = await _post(
                r, decision, vote, "flow-user", sub="c-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE
            )
            assert clerk.json()["decided"] is True, clerk.text
            assert clerk.json()["selbstfreigabe"] is False
            persons = await r.env.pool.fetch(
                "SELECT person, deputy FROM flow_gov.approval_evidence WHERE slot LIKE 'task:%'"
            )
            assert [(p["person"], p["deputy"]) for p in persons] == [("P-c-1", None)]
            assert (await r.env.layer.run(run_id)).state == "succeeded"
            assert [d.get("selbstfreigabe") for d in await _decided_entries(r)] == [None]

    run(body())


def test_four_eyes_off_lets_the_starter_approve_the_own_run(dsn: str) -> None:  # noqa: F811
    """ADR 0205: while ``approvals.four_eyes`` is off the person who started
    the run sees its task and decides it, in their own name or through a
    deputy; the answer, the chain entry and so the platform row carry
    ``selbstfreigabe: true``. One vote per person stays (FLO-30-A3)."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r, quorum=2)  # started by P-u-1
            await _follow(r, four_eyes.Setting(catalog=lambda: False))
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(TASK)
            decision = f"/approvals/{task['id']}/decision"
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}
            assert await _own_tasks(r, "u-1") == [{"run_id": run_id, "task": task["id"]}]

            # The deputy of the starter fills the starter's slot: a self-approval.
            await _delegate(r, "u-1", "P-xaver")
            deputy = await _post(
                r, decision, {**vote, "on_behalf_of": "P-u-1"},
                "flow-user", sub="xaver", groups=("/flow/all",), scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert deputy.status_code == 200, deputy.text
            assert (deputy.json()["votes"], deputy.json()["selbstfreigabe"]) == (1, True)
            # The starter's slot is filled; the starter votes no more.
            again = await _post(
                r, decision, vote, "flow-admin", sub="u-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE
            )
            assert again.json()["code"] == "FLOW-APPROVAL-ALREADY-DECIDED", again.text
            # Another clerk completes the quorum; no self-approval.
            clerk = await _post(
                r, decision, vote, "flow-user", sub="c-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE
            )
            assert (clerk.json()["decided"], clerk.json()["selbstfreigabe"]) == (True, False)
            assert (await r.env.layer.run(run_id)).state == "succeeded"
            flags = [d.get("selbstfreigabe") for d in await _decided_entries(r)]
            assert flags == [True, None]

            # A second run: the starter decides alone.
            second = await r.start("offer", {"kunde": "Muster GmbH"})
            assert await r.env.layer.claim("w1", 5) == []
            await approvals_of(r).sync(now=berlin(18, 15))
            own_task = await r.env.pool.fetchrow(TASK + " WHERE run_id = $1", second)
            vote = {"outcome": "approved", "parameter_hash": own_task["parameter_hash"]}
            path = f"/approvals/{own_task['id']}/decision"
            for sub in ("u-1", "c-1"):
                answer = await _post(
                    r, path, vote, "flow-user", sub=sub, groups=CLERKS, scope=DECIDE, azp=CONSOLE
                )
                assert answer.status_code == 200, answer.text
            assert answer.json()["decided"] is True
            assert [d.get("selbstfreigabe") for d in await _decided_entries(r)][-2:] == [True, None]

    run(body())


@pytest.mark.parametrize("reader", ["missing catalog", "failing catalog"])
def test_an_unreadable_setting_counts_as_on(
    dsn: str,  # noqa: F811
    reader: str,
    tmp_path: Path,
) -> None:
    """Fail closed (ADR 0205): a platform catalog that was never valid, or a
    setting whose reading fails, refuses the starter like four eyes on;
    flow-api, with nothing recorded, does not list the own task."""

    def failing() -> bool:
        raise OSError("catalog unreadable")

    catalog = (
        PlatformCatalog(tmp_path / "missing.json").four_eyes
        if reader == "missing catalog"
        else failing
    )

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _waiting_offer(r)  # started by P-u-1
            r.api.control.releases.four_eyes = four_eyes.Setting(catalog=catalog)  # type: ignore[attr-defined]
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.four_eyes") == 0
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(TASK)
            assert await _own_tasks(r, "u-1") == []
            own = await _post(
                r, f"/approvals/{task['id']}/decision",
                {"outcome": "approved", "parameter_hash": task["parameter_hash"]},
                "flow-admin", sub="u-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert (own.status_code, own.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.approval_votes") == 0

    run(body())


def test_a3_one_person_votes_once_also_as_deputy(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r, quorum=2)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(TASK)
            decision = f"/approvals/{task['id']}/decision"
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}
            await _delegate(r, "anna", "P-c-1")
            # The clerk votes for Anna, then tries again in their own name.
            first = await _post(
                r, decision, {**vote, "on_behalf_of": "P-anna"},
                "flow-user", sub="c-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert first.json()["votes"] == 1, first.text
            again = await _post(
                r, decision, vote, "flow-user", sub="c-1", groups=CLERKS, scope=DECIDE, azp=CONSOLE
            )
            assert again.json()["code"] == "FLOW-APPROVAL-ALREADY-DECIDED"
            # Anna herself is counted already through her deputy.
            anna = await _post(
                r,
                decision,
                vote,
                "flow-user",
                sub="anna",
                groups=("/flow/all",),
                scope=DECIDE,
                azp=CONSOLE,
            )
            assert anna.json()["code"] == "FLOW-APPROVAL-ALREADY-DECIDED"
            assert (await r.env.layer.run(run_id)).state == "waiting"
            second = await _post(
                r, decision, vote, "flow-user", sub="c-2", groups=CLERKS, scope=DECIDE, azp=CONSOLE
            )
            assert second.json()["decided"] is True, second.text

    run(body())


CHECKED = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: checked
  folder: sales
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: gate
      type: validate@1
      input: {amount: 5000}
      schema: {type: object, required: [amount]}
      rules: ["${input.amount < 1000}"]
      on_reject: approval
      review: {assignees: {persons: [P-anna]}, due: 2bd}
    - id: done
      type: end@1
      outcome: succeeded
"""


def test_a_rejected_checked_pass_is_decided_by_its_review(dsn: str) -> None:  # noqa: F811
    # AR-67, ADR 0094: the review of a rejected value is a task the named
    # person can decide; approve lets the run go on, reject fails it.
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(CHECKED)
            anna: dict[str, Any] = {
                "sub": "anna",
                "person": "P-anna",
                "scope": DECIDE,
                "azp": CONSOLE,
            }
            states = []
            for outcome in ("approve", "reject"):
                run_id = await r.start("checked")
                assert await r.env.layer.claim("w1", 5) == []
                assert (await r.env.layer.run(run_id)).state == "waiting"
                await approvals_of(r).sync()
                task = await r.env.pool.fetchrow(
                    "SELECT id, parameter_hash, outcomes, persons FROM flow_api.approval_tasks"
                    " WHERE run_id = $1",
                    run_id,
                )
                assert task is not None
                assert (list(task["outcomes"]), list(task["persons"])) == (
                    ["approve", "reject"],
                    ["P-anna"],
                )
                vote = {"outcome": outcome, "parameter_hash": task["parameter_hash"]}
                if outcome == "reject":
                    vote["comment"] = "Betrag zu hoch"
                answer = await _post(
                    r, f"/approvals/{task['id']}/decision", vote, "flow-user", **anna
                )
                assert answer.json()["decided"] is True, answer.text
                states.append((await r.env.layer.run(run_id)).state)
            assert states == ["succeeded", "failed"]

    run(body())


def test_a1_a_comment_is_kept_with_the_decision_and_shown_in_the_run_view(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-09-A1: Ben approves with a comment and the run continues. The
    comment is kept with the vote (the data class of the run), shown in the
    run view to whoever sees the run's payload, never put into the run's
    output (so no later step hands it to a model) and only as its SHA-256 in
    the chain of the audit."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _waiting_offer(r)
            await approvals_of(r).sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow(TASK)
            decision = f"/approvals/{task['id']}/decision"
            vote = {"outcome": "approved", "parameter_hash": task["parameter_hash"]}
            # Ben decides through the decision client of the bundle (FLO-30-A6).
            ben: dict[str, Any] = {
                "sub": "ben",
                "groups": CLERKS,
                "scope": DECIDE,
                "azp": CONSOLE,
            }

            unknown = await _post(r, decision, {**vote, "note": "x"}, "flow-user", **ben)
            assert unknown.json()["code"] == "FLOW-API-INVALID-REQUEST"
            too_long = await _post(r, decision, {**vote, "comment": "x" * 1001}, "flow-user", **ben)
            assert too_long.json()["code"] == "FLOW-API-INVALID-REQUEST"
            control = await _post(r, decision, {**vote, "comment": "a\x1bb"}, "flow-user", **ben)
            assert control.json()["code"] == "FLOW-API-INVALID-REQUEST"
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.approval_votes") == 0

            done = await _post(
                r, decision, {**vote, "comment": "Passt so, bitte bestellen."}, "flow-user", **ben
            )
            assert done.json()["decided"] is True, done.text
            view = await r.env.layer.run(run_id)
            assert view.state == "succeeded"
            # The comment is not run data a later step could pass on.
            assert view.steps[0].output == {
                "decision": "approved",
                "form": {"draft": "Dear customer"},
                "decided_by": ["P-ben"],
            }
            stored = await r.env.pool.fetchval("SELECT comment FROM flow_api.approval_votes")
            assert stored == "Passt so, bitte bestellen."

            # The starter sees the run's payload and with it the comment.
            own = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-user"))).json()
            assert own["payload_view"] == "full"
            (shown,) = own["decisions"]
            assert shown["step"] == "release"
            assert (shown["person"], shown["outcome"]) == ("P-ben", "approved")
            assert shown["comment"] == "Passt so, bitte bestellen."
            assert shown["decided_at"]
            # Metadata only: who decided what, the comment withheld.
            meta = (
                await r.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-auditor"))
            ).json()
            assert meta["payload_view"] == "withheld"
            assert [(d["person"], d["outcome"]) for d in meta["decisions"]] == [
                ("P-ben", "approved")
            ]
            assert meta["decisions"][0]["comment"] is None
            assert meta["decisions"][0]["has_comment"] is True

            # The audit chain names that a comment was given, never its text.
            chain = [c["body"] for c in await r.env.pool.fetch("SELECT body FROM flow_gov.chain")]
            decided = [b for b in chain if '"approval.decided"' in b and '"done"' in b]
            assert len(decided) == 1
            assert '"comment_sha256": "sha256:' in decided[0]
            assert not any("Passt so" in b for b in chain)

    run(body())


def test_a4_an_overdue_task_is_escalated_to_the_escalation_person(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-09-A4 with the test clock of the approvals loop: once the stage
    that adds P-lead fires, P-lead finds the task labelled escalated with the
    original due date; the original assignees see it as before."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await _waiting_offer(r)
            approvals = approvals_of(r)
            await approvals.sync(now=berlin(18, 15))
            task = await r.env.pool.fetchrow("SELECT id, due_at FROM flow_api.approval_tasks")
            lead = auth("flow-user", sub="lead", groups=("/flow/all",))
            anna = auth("flow-user", sub="anna", groups=("/flow/all",))
            assert (await r.http.get(PREFIX + "/me/tasks", headers=lead)).json()["tasks"] == []
            assert (await approvals.sync(now=berlin(22, 15)))["stages"] == 2

            (item,) = (await r.http.get(PREFIX + "/me/tasks", headers=lead)).json()["tasks"]
            # ``offer`` asks for a form with the approval: a form to fill in.
            assert item["title"]["de"] == "Eskaliert: Formular im Ablauf „offer“ ausfüllen"
            assert item["title"]["en"] == "Escalated: fill in the form in workflow “offer”"
            assert dt.datetime.fromisoformat(item["due_at"]) == task["due_at"] == berlin(23, 15)
            shown = (await r.http.get(f"{PREFIX}/approvals/{task['id']}", headers=lead)).json()
            assert shown["escalated"] is True
            assert dt.datetime.fromisoformat(shown["due_at"]) == berlin(23, 15)

            (own,) = (await r.http.get(PREFIX + "/me/tasks", headers=anna)).json()["tasks"]
            assert own["title"]["de"] == "Formular im Ablauf „offer“ ausfüllen"
            plain = (await r.http.get(f"{PREFIX}/approvals/{task['id']}", headers=anna)).json()
            assert plain["escalated"] is False

            # Reading a task is not delegable (only deciding is, SE-28): the
            # badge always names the caller, whose own groups are used. A
            # deputy of P-lead outside the task does not see it at all.
            await _delegate(r, "lead", "P-xaver")
            xaver = auth("flow-user", sub="xaver", groups=("/flow/all",))
            foreign = await r.http.get(f"{PREFIX}/approvals/{task['id']}", headers=xaver)
            assert (foreign.status_code, foreign.json()["code"]) == (
                403,
                "FLOW-APPROVAL-NOT-ASSIGNED",
            )

    run(body())
