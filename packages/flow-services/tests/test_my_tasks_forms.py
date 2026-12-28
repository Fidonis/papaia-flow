"""'Meine Aufgaben' as a task source and built-in forms (FL-08, FL-09, FL-23;
FLO-09, FLO-10, PLT-81).

The format tests run everywhere; the API tests need ``FLOW_TEST_DSN``
(``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from api_support import ApiRig, api_rig, approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from papaia_kit import tasks as pk_tasks

from papaia_flow_services import forms
from papaia_flow_services.api import PREFIX
from papaia_flow_services.tasks import approval_item, ordered, release_item, run_item, summary

DECIDE = "openid flow:approval.decide"
# The decision client of the bundle (FL-16, FLO-30-A6).
CONSOLE = "flow-console"
NOW = dt.datetime(2026, 12, 1, 12, tzinfo=dt.UTC)

# Five fields of FLO-10-A1: text, number, date, choice, and a required field.
REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["subject", "amount"],
    "additionalProperties": False,
    "properties": {
        "subject": {"type": "string", "title": "Betreff", "maxLength": 80},
        "amount": {"type": "number", "title": "Betrag", "minimum": 1, "maximum": 5000},
        "day": {"type": "string", "format": "date", "title": "Datum"},
        "kind": {"enum": ["travel", "training"], "title": "Art"},
        "urgent": {"type": "boolean", "title": "Eilig"},
    },
}

TRAVEL = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: travel-request
  folder: demo
  title: "Travel request"
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: request
      type: form@1
      title: "Request a trip"
      input_schema:
        type: object
        required: [subject, amount]
        additionalProperties: false
        properties:
          subject: {type: string, title: Betreff, maxLength: 80}
          amount: {type: number, title: Betrag, minimum: 1, maximum: 5000}
          day: {type: string, format: date, title: Datum}
          kind: {enum: [travel, training], title: Art}
          urgent: {type: boolean, title: Eilig}
  steps:
    - id: pause
      type: wait@1
      duration: 1h
    - id: done
      type: end@1
      outcome: succeeded
"""

# An approval that waits for Ben alone (FLO-09-A1/A2) and one with a form
# step that Ben fills in (FLO-10-A4).
APPROVE_FOR_BEN = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: purchase
  folder: demo
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: release
      type: approval@1
      assignees: {persons: [P-ben]}
      FORM
      outcomes: [approved, rejected]
    - id: done
      type: end@1
      outcome: succeeded
"""
FORM_STEP = (
    "form: {schema: {type: object, required: [cost_centre],"
    " properties: {cost_centre: {type: string, maxLength: 10}}}}"
)


# -- the item format is the platform's (papaia.task-item/1) ---------------------------


def _run(run_id: int = 7) -> Any:
    return SimpleNamespace(
        run_id=run_id,
        workflow="invoices",
        folder="finance",
        started_at=dt.datetime(2026, 11, 18, 9, tzinfo=dt.UTC),
    )


def _approval(**kw: Any) -> dict[str, Any]:
    base = {
        "id": 12,
        "run_id": 7,
        "workflow": "purchase",
        "folder": "demo",
        "since": dt.datetime(2026, 11, 30, 8, tzinfo=dt.UTC),
        "due_at": dt.datetime(2026, 12, 1, 8, tzinfo=dt.UTC),
    }
    return base | kw


def _items() -> list[Any]:
    release = {
        "id": 3, "workflow": "invoices", "folder": "finance", "environment": "prod",
        "state": "submitted", "slots": ["reviewer"], "review_due": None,
        "risk_level": "H", "created_at": "2026-11-18T08:00:00+00:00",
    }  # fmt: skip
    return [
        run_item(_run(), "run_review"),
        run_item(_run(8), "run_reauth"),
        approval_item(_approval()),
        approval_item(_approval(id=13, due_at=None), form=True),
        release_item(release, "reviewer"),
    ]


def test_every_kind_of_item_passes_the_platform_schema() -> None:
    body = {"format": pk_tasks.FORMAT, "tasks": ordered(_items())}
    checked = pk_tasks.check_task_list(body, source="flow")
    assert {t["kind"] for t in checked} == {
        "run_review", "run_reauth", "run_approval", "run_form", "release_slot",
    }  # fmt: skip


def test_a_form_step_is_a_task_to_fill_in() -> None:
    item = approval_item(_approval(), form=True).as_dict()
    assert item["kind"] == "run_form"
    assert item["title"]["de"] == "Formular im Ablauf „purchase“ ausfüllen"
    assert item["href"] == "/tasks/approvals/12"


def test_a_studio_app_step_opens_in_studio_and_names_the_app() -> None:
    """FL-24, FLO-37-A3: the task of a step served by a Studio app lists in
    Flow and in Studio and opens the app there (target studio:task)."""
    item = approval_item(_approval(), app_ref="leave-app").as_dict()
    assert item["kind"] == "studio_app"
    assert item["open_in"] == {"module": "studio", "target": "task", "id": "flow:task:12"}
    assert item["app_ref"] == "leave-app"
    assert item["href"] == "/tasks/approvals/12"
    pk_tasks.check_task_list({"format": pk_tasks.FORMAT, "tasks": [item]}, source="flow")
    plain = approval_item(_approval()).as_dict()
    assert "open_in" not in plain and "app_ref" not in plain


def test_summary_counts_open_and_overdue_and_changes_with_the_list() -> None:
    items = ordered(_items())
    first = summary(items, NOW)
    assert pk_tasks.check_summary(first) == pk_tasks.Summary(5, 1, first["revision"])
    assert summary(items, NOW) == first
    fewer = summary(items[1:], NOW)
    assert (fewer["open"], fewer["revision"] != first["revision"]) == (4, True)
    assert summary([], NOW) == {"open": 0, "overdue": 0, "revision": summary([], NOW)["revision"]}


# -- forms: fields and field errors (FL-09) -------------------------------------------


def test_form_fields_follow_the_input_schema() -> None:
    fields = forms.fields(REQUEST_SCHEMA)
    assert [(f["name"], f["kind"], f["required"]) for f in fields] == [
        ("subject", "text", True),
        ("amount", "number", True),
        ("day", "date", False),
        ("kind", "choice", False),
        ("urgent", "boolean", False),
    ]
    assert fields[0]["label"] == "Betreff"
    assert fields[1] | {} == fields[1] and (fields[1]["min"], fields[1]["max"]) == (1, 5000)
    assert fields[3]["options"] == ["travel", "training"]


def test_a_start_by_hand_is_listed_as_a_form_to_start_over_runs() -> None:
    """A workflow started by hand has no other way to start in the console:
    its start fields are listed with the forms, marked ``start: manual``."""
    data = {
        "metadata": {"name": "leave", "title": "Urlaubsantrag"},
        "spec": {"triggers": [{"id": "start", "type": "manual@1", "input_schema": REQUEST_SCHEMA}]},
    }
    described = forms.describe(data, digest="sha256:x")
    assert described is not None
    assert (described["start"], described["workflow"], described["title"]) == (
        "manual",
        "leave",
        "Urlaubsantrag",
    )
    assert [f["name"] for f in described["fields"]][:2] == ["subject", "amount"]
    form = {"metadata": {"name": "f"}, "spec": {"triggers": [{"id": "f", "type": "form@1"}]}}
    assert forms.describe(form, digest="sha256:y")["start"] == "form"  # type: ignore[index]
    timed = {"metadata": {"name": "t"}, "spec": {"triggers": [{"id": "t", "type": "schedule@1"}]}}
    assert forms.describe(timed, digest="sha256:z") is None


def test_empty_required_field_and_number_out_of_range_are_named_at_the_field() -> None:
    errors = forms.field_errors(REQUEST_SCHEMA, {"subject": "", "amount": 9000})
    assert errors == [
        {"field": "subject", "rule": "required"},
        {"field": "amount", "rule": "range", "min": 1, "max": 5000},
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"subject": "a", "amount": 2, "day": "2026-02-30"}, [{"field": "day", "rule": "date"}]),
        ({"subject": "a", "amount": 2, "kind": "x"}, [{"field": "kind", "rule": "choice"}]),
        ({"subject": "a", "amount": "2"}, [{"field": "amount", "rule": "type"}]),
        ({"subject": "a", "amount": True}, [{"field": "amount", "rule": "type"}]),
        ({"subject": "a" * 81, "amount": 2}, [{"field": "subject", "rule": "length", "max": 80}]),
        ({"subject": "a", "amount": 2, "urgent": "yes"}, [{"field": "urgent", "rule": "type"}]),
        ({"subject": "a", "amount": 2, "extra": 1}, [{"field": "extra", "rule": "unknown"}]),
        ({"subject": "a", "amount": 2, "<b>": 1}, [{"field": "", "rule": "unknown"}]),
        ({"amount": 2}, [{"field": "subject", "rule": "required"}]),
    ],
)
def test_field_errors_name_place_and_rule_never_the_value(
    value: dict[str, Any], expected: list[dict[str, Any]]
) -> None:
    assert forms.field_errors(REQUEST_SCHEMA, value) == expected


def test_a_valid_submission_has_no_errors() -> None:
    value = {"subject": "Messe", "amount": 120.5, "day": "2026-12-03", "kind": "travel"}
    assert forms.field_errors(REQUEST_SCHEMA, value) == []
    assert forms.field_errors(REQUEST_SCHEMA, []) == [{"field": "", "rule": "type"}]


# -- GET /me/tasks: Ben's task appears; Carla sees none (FLO-09-A1/A2) -----------------


async def _post(r: ApiRig, path: str, body: Any, *roles: str, **kw: Any) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, key=str(uuid.uuid4()), **kw)
    )


async def _ids(r: ApiRig, sub: str) -> list[str]:
    answer = await r.http.get(PREFIX + "/me/tasks", headers=auth("flow-user", sub=sub))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    checked = pk_tasks.check_task_list(answer.json(), source="flow")
    return [t["id"] for t in checked]


async def _waiting_for_ben(r: ApiRig, form: str = "") -> dict[str, Any]:
    await r.apply(APPROVE_FOR_BEN.replace("FORM", form))
    run_id = await r.start("purchase")
    assert await r.env.layer.claim("w1", 5) == []
    await approvals_of(r).sync(now=dt.datetime.now(dt.UTC))
    task = await r.env.pool.fetchrow("SELECT id, parameter_hash FROM flow_api.approval_tasks")
    return {"run_id": run_id, "id": task["id"], "hash": task["parameter_hash"]}


def test_a_named_person_opens_and_decides_without_a_role_on_the_folder(dsn: str) -> None:  # noqa: F811
    """ADR 0077, addendum of 2026-12-26: the task that names Ben is his,
    also when no binding reaches the folder for him."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            task = await _waiting_for_ben(r)
            path = f"/approvals/{task['id']}"
            alone = auth("flow-user", sub="ben", groups=())
            listed = await r.http.get(PREFIX + "/me/tasks", headers=alone)
            assert [t["id"] for t in listed.json()["tasks"]] == [f"flow:approval:{task['id']}"]
            shown = await r.http.get(PREFIX + path, headers=alone)
            assert shown.status_code == 200, shown.text  # noqa: PLR2004
            # The folder itself stays closed to him.
            library = await r.http.get(PREFIX + "/workflows", headers=alone)
            assert "purchase" not in library.text
            # Carla, not named and without a binding, learns nothing.
            other = await r.http.get(
                PREFIX + path, headers=auth("flow-user", sub="carla", groups=())
            )
            assert (other.status_code, other.json()["code"]) == (403, "FLOW-APPROVAL-NOT-ASSIGNED")
            vote = {"outcome": "approved", "parameter_hash": task["hash"]}
            done = await _post(
                r, path + "/decision", vote, "flow-user",
                sub="ben", groups=(), scope=DECIDE, azp=CONSOLE,
            )  # fmt: skip
            assert done.status_code == 200, done.text  # noqa: PLR2004

    run(body())


@pytest.mark.parametrize(
    ("named", "mine", "status"),
    [
        ("/dispo/clerk", ("/dispo/clerk",), 200),
        # The last segment matches several groups: the folder decides.
        ("clerk", ("/dispo/clerk",), 403),
    ],
)
def test_a_group_by_its_full_path_opens_the_task_a_short_name_needs_the_folder(
    dsn: str,  # noqa: F811
    named: str,
    mine: tuple[str, ...],
    status: int,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(
                APPROVE_FOR_BEN.replace("FORM", "").replace(
                    "{persons: [P-ben]}", f"{{groups: [{named}]}}"
                )
            )
            await r.start("purchase")
            assert await r.env.layer.claim("w1", 5) == []
            await approvals_of(r).sync(now=dt.datetime.now(dt.UTC))
            task = await r.env.pool.fetchval("SELECT id FROM flow_api.approval_tasks")
            shown = await r.http.get(
                PREFIX + f"/approvals/{task}", headers=auth("flow-user", sub="dora", groups=mine)
            )
            assert shown.status_code == status, shown.text

    run(body())


def test_bens_task_appears_and_carla_sees_none(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            task = await _waiting_for_ben(r)
            assert await _ids(r, "ben") == [f"flow:approval:{task['id']}"]
            assert await _ids(r, "carla") == []

            # The count is the list's (PLT-81), and it may be cached for 20 s (FL-23).
            ben = auth("flow-user", sub="ben")
            counted = await r.http.get(PREFIX + "/me/tasks/summary", headers=ben)
            assert counted.headers["cache-control"] == "private, max-age=20"
            summary_ben = pk_tasks.parse_summary(counted.content)
            assert (summary_ben.open, summary_ben.overdue) == (1, 0)
            # Carla reads with the token of her session; the decision scope
            # is for the decision alone (FLOW-APPROVAL-SCOPE-DECISION-ONLY).
            carla = auth("flow-user", sub="carla")
            none = await r.http.get(PREFIX + "/me/tasks/summary", headers=carla)
            assert pk_tasks.parse_summary(none.content).open == 0

            # Carla is not assigned: the task is not shown and not decided (403).
            path = f"/approvals/{task['id']}"
            shown = await r.http.get(PREFIX + path, headers=carla)
            assert (shown.status_code, shown.json()["code"]) == (403, "FLOW-APPROVAL-NOT-ASSIGNED")
            vote = {"outcome": "approved", "parameter_hash": task["hash"]}
            refused = await _post(
                r, path + "/decision", vote, "flow-user", sub="carla", scope=DECIDE, azp=CONSOLE
            )
            assert (refused.status_code, refused.json()["code"]) == (
                403,
                "FLOW-APPROVAL-NOT-ASSIGNED",
            )
            # An id that does not exist gets the same answer: nothing is confirmed.
            unknown = await r.http.get(PREFIX + "/approvals/999999", headers=carla)
            assert unknown.json()["code"] == "FLOW-APPROVAL-NOT-ASSIGNED"

            # Ben decides; the run continues and his list and count are empty.
            done = await _post(
                r, path + "/decision", vote, "flow-user", sub="ben", scope=DECIDE, azp=CONSOLE
            )
            assert done.json()["decided"] is True, done.text
            assert (await r.env.layer.run(task["run_id"])).state == "succeeded"
            assert await _ids(r, "ben") == []
            after = await r.http.get(PREFIX + "/me/tasks/summary", headers=ben)
            assert pk_tasks.parse_summary(after.content).revision != summary_ben.revision

    run(body())


def test_a_form_step_appears_to_fill_in_and_the_run_continues_with_the_values(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            task = await _waiting_for_ben(r, FORM_STEP)
            answer = await r.http.get(PREFIX + "/me/tasks", headers=auth("flow-user", sub="ben"))
            (item,) = answer.json()["tasks"]
            assert item["kind"] == "run_form"
            vote = {
                "outcome": "approved",
                "parameter_hash": task["hash"],
                "form": {"cost_centre": "4711"},
            }
            path = f"/approvals/{task['id']}/decision"
            done = await _post(r, path, vote, "flow-user", sub="ben", scope=DECIDE, azp=CONSOLE)
            assert done.json()["decided"] is True, done.text
            view = await r.env.layer.run(task["run_id"])
            assert view.steps[0].output["form"] == {"cost_centre": "4711"}

    run(body())


# -- forms as trigger (FLO-10-A1..A3) -------------------------------------------------


def test_forms_are_listed_for_who_may_start_them_and_submitted_with_checks(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(TRAVEL)
            cem: dict[str, Any] = {"sub": "cem"}
            listed = await r.http.get(PREFIX + "/forms", headers=auth("flow-user", **cem))
            assert listed.status_code == 200, listed.text  # noqa: PLR2004
            (form,) = listed.json()["forms"]
            assert (form["workflow"], form["trigger"], form["title"]) == (
                "travel-request",
                "request",
                "Request a trip",
            )
            assert [f["name"] for f in form["fields"]] == [
                "subject",
                "amount",
                "day",
                "kind",
                "urgent",
            ]
            # A person without a right in the folder sees no form.
            dora: dict[str, Any] = {"sub": "dora", "groups": ()}
            hidden = await r.http.get(PREFIX + "/forms", headers=auth("flow-user", **dora))
            assert hidden.json()["forms"] == []

            runs_before = len(await r.env.layer.runs())
            submit = "/forms/travel-request/submissions"
            bad = await _post(
                r, submit, {"input": {"subject": "", "amount": 9000}}, "flow-user", **cem
            )
            assert (bad.status_code, bad.json()["code"]) == (422, "FLOW-FORM-INVALID")
            assert bad.json()["errors"] == [
                {"field": "subject", "rule": "required"},
                {"field": "amount", "rule": "range", "min": 1, "max": 5000},
            ]
            assert len(await r.env.layer.runs()) == runs_before

            # Not shared with Dora, and a form that does not exist: the same 403.
            for name, who in (("travel-request", dora), ("no-such-form", cem)):
                refused = await _post(
                    r, f"/forms/{name}/submissions", {"input": {"subject": "x", "amount": 2}},
                    "flow-user", **who,
                )  # fmt: skip
                assert (refused.status_code, refused.json()["code"]) == (403, "FLOW-API-FORBIDDEN")

            unknown = await _post(r, submit, {"input": {}, "x": 1}, "flow-user", **cem)
            assert unknown.status_code == 400  # noqa: PLR2004

            sent = await _post(
                r, submit, {"input": {"subject": "Messe", "amount": 120}}, "flow-user", **cem
            )
            assert sent.status_code == 201, sent.text  # noqa: PLR2004
            run_id = sent.json()["run_id"]
            (started,) = [v for v in await r.env.layer.runs() if v.run_id == run_id]
            assert started.started_by == "P-cem"
            assert started.identity is not None
            assert started.identity["trigger"] == "form"

    run(body())


def test_an_escalated_approval_says_so_and_keeps_its_original_due_date() -> None:
    """FLO-09-A4: in the list of the escalation person the task is labelled
    escalated and still names the due date the task was given."""
    item = approval_item(_approval(), escalated=True).as_dict()
    assert item["kind"] == "run_approval"
    assert item["title"] == {
        "de": "Eskaliert: Freigabe im Ablauf „purchase“",
        "en": "Escalated: approval in workflow “purchase”",
    }
    assert item["due_at"] == "2026-12-01T08:00:00+00:00"
    pk_tasks.check_task_list({"format": pk_tasks.FORMAT, "tasks": [item]}, source="flow")
    form = approval_item(_approval(), form=True, escalated=True).as_dict()
    assert form["title"]["de"] == "Eskaliert: Formular im Ablauf „purchase“ ausfüllen"
    assert approval_item(_approval()).as_dict()["title"]["de"] == "Freigabe im Ablauf „purchase“"
