"""Tasks for Studio and the uniform access of modules (FL-22 to FL-24; FLO-36,
FLO-37).

flow-api runs here with its own database role, as in the bundle, not as the
owner (FLO-36-A4/A5). A module's gateway calls it with the person's
exchanged token, as the relay forwards it. Needs ``FLOW_TEST_DSN``
(``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from api_support import approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from papaia_kit import tasks as pk_tasks
from test_api_process import Separate, separate

from papaia_flow_services.api import PREFIX, TASK_COUNT_MAX_AGE_S
from papaia_flow_services.relay_routes import ASSISTANT, STUDIO

# An approval served by a Studio app, assigned to Ben and Anna; Anna starts
# the run through Studio and so may not decide it (FLO-37-A5).
PURCHASE = """\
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
      input_schema:
        type: object
        required: [item]
        additionalProperties: false
        properties:
          item: {type: string, maxLength: 40}
  steps:
    - id: release
      type: approval@1
      assignees: {persons: [P-ben, P-anna]}
      studio_app: {app_ref: purchase-app}
      outcomes: [approved, rejected]
    - id: done
      type: end@1
      outcome: succeeded
"""
ORIGIN = {"X-Papaia-Origin-Label": "Studio / Einkauf"}
# Studio polls every 30 s while visible and may keep the count 20 s (FL-23).
STUDIO_POLL_S = 30
DEADLINE_S = 60


def _studio(sub: str, *, key: bool = False) -> dict[str, str]:
    return auth("flow-user", sub=sub, azp=STUDIO, key=str(uuid.uuid4()) if key else None)


async def _start_as_anna_through_studio(s: Separate) -> int:
    http = s.api.http
    # FLO-37-A2: input that does not fit the schema starts nothing.
    bad = await http.post(
        PREFIX + "/runs",
        json={"workflow": "purchase", "input": {"item": 7, "extra": 1}},
        headers=_studio("anna", key=True) | ORIGIN,
    )
    assert (bad.status_code, bad.json()["code"]) == (422, "FLOW-RUN-INPUT-INVALID")
    assert {e["rule"] for e in bad.json()["errors"]} == {"type", "unknown"}
    assert await s.owner.env.layer.runs(workflow="purchase") == []
    # FLO-37-A1: Anna starts through Studio; she is the person who started
    # it, and the run keeps where it came from.
    schema = await http.get(PREFIX + "/workflows/purchase/input-schema", headers=_studio("anna"))
    assert schema.status_code == 200, schema.text  # noqa: PLR2004
    assert schema.json()["input_schema"]["required"] == ["item"]
    started = await http.post(
        PREFIX + "/runs",
        json={"workflow": "purchase", "input": {"item": "Laptop"}},
        headers=_studio("anna", key=True) | ORIGIN,
    )
    assert started.status_code == 201, started.text  # noqa: PLR2004
    run_id: int = started.json()["run_id"]
    view = await s.owner.env.layer.run(run_id)
    assert view.started_by == "P-anna"
    assert view.input["origin"] == "Studio / Einkauf"
    assert await s.owner.env.layer.claim("w1", 5) == []
    await approvals_of(s.owner).sync(now=dt.datetime.now(dt.UTC))
    return run_id


async def _bens_task(s: Separate) -> tuple[Mapping[str, Any], pk_tasks.Summary]:
    """FLO-36-A1/A4, FLO-37-A3: Ben's list through the API role, with the
    task that opens the Studio app; Cem sees none (FLO-36-A2)."""
    http = s.api.http
    listed = await http.get(PREFIX + "/me/tasks", headers=_studio("ben"))
    assert listed.status_code == 200, listed.text  # noqa: PLR2004
    (item,) = pk_tasks.check_task_list(listed.json(), source="flow")
    assert (item["kind"], item["app_ref"]) == ("studio_app", "purchase-app")
    task_id = item["ref"]["task"]
    assert item["open_in"] == {"module": "studio", "target": "task", "id": f"flow:task:{task_id}"}
    cem = await http.get(PREFIX + "/me/tasks", headers=_studio("cem"))
    assert cem.json()["tasks"] == []
    counted = await http.get(PREFIX + "/me/tasks/summary", headers=_studio("ben"))
    assert counted.headers["cache-control"] == f"private, max-age={TASK_COUNT_MAX_AGE_S}"
    before = pk_tasks.parse_summary(counted.content)
    assert before.open == 1
    return item, before


async def _refusals(s: Separate, task_id: int, vote: dict[str, Any], run_id: int) -> None:
    """FLO-37-A5: the starter and a person not assigned are refused by Flow
    itself; the assistant's client never decides (FL-16, FLO-30-A6): it is
    no decision client and not named for the route."""
    http = s.api.http
    path = f"{PREFIX}/tasks/{task_id}/decision"
    assistant = auth("flow-user", sub="ben", azp=ASSISTANT, key=str(uuid.uuid4()))
    for who, headers, code in (
        ("anna", _studio("anna", key=True), "FLOW-APPROVAL-SELF"),
        ("cem", _studio("cem", key=True), "FLOW-APPROVAL-NOT-ASSIGNED"),
        ("ben", assistant, "FLOW-APPROVAL-CLIENT-REFUSED"),
    ):
        refused = await http.post(path, json=vote, headers=headers)
        assert (refused.status_code, refused.json()["code"]) == (403, code), who
    assert (await s.owner.env.layer.run(run_id)).state == "waiting"
    unknown = await http.post(path, json=vote | {"x": 1}, headers=_studio("ben", key=True))
    assert unknown.json()["code"] == "FLOW-API-INVALID-REQUEST"
    not_form = await http.post(
        f"{PREFIX}/tasks/{task_id}/form",
        json={"form": {}, "parameter_hash": vote["parameter_hash"]},
        headers=_studio("ben", key=True),
    )
    assert (not_form.status_code, not_form.json()["code"]) == (409, "FLOW-TASK-NOT-A-FORM")


async def _chained_decisions(s: Separate) -> None:
    """FLO-37-A4: the chain names Ben and the app as the way. Anna's refused
    self-approval reached flow-control and is chained with the client as the
    way; Cem and the assistant were refused by flow-api before any command."""
    rows = await s.owner.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    chain = [json.loads(r["body"]) for r in rows if '"approval.decided"' in r["body"]]
    (decided,) = [e for e in chain if e["detail"]["phase"] == "done"]
    assert (decided["actor"], decided["detail"]["via"]) == ("P-ben", "Studio / Einkauf")
    (failed,) = [e for e in chain if e["detail"]["phase"] == "failed"]
    assert (failed["actor"], failed["detail"]["via"]) == ("P-anna", STUDIO)


def test_a_task_decided_in_studio_is_gone_from_flow_within_60_seconds(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.owner.apply(PURCHASE)
            http = s.api.http
            run_id = await _start_as_anna_through_studio(s)
            item, before = await _bens_task(s)
            task_id = item["ref"]["task"]
            shown = await http.get(f"{PREFIX}/tasks/{task_id}", headers=_studio("ben"))
            assert shown.status_code == 200, shown.text  # noqa: PLR2004
            assert (shown.json()["kind"], shown.json()["app_ref"]) == ("approval", "purchase-app")
            vote = {"outcome": "approved", "parameter_hash": shown.json()["parameter_hash"]}
            await _refusals(s, task_id, vote, run_id)
            # Issue 291: Studio reads the run as Anna and can say what it
            # waits for, without any value of the run.
            state = await http.get(f"{PREFIX}/runs/{run_id}", headers=_studio("anna"))
            assert state.status_code == 200, state.text  # noqa: PLR2004
            assert state.json()["waiting_step"] == {
                "id": "release",
                "title": "release",
                "kind": "approval",
            }

            # Ben decides in the app; the run goes on.
            done = await http.post(
                f"{PREFIX}/tasks/{task_id}/decision",
                json=vote,
                headers=_studio("ben", key=True) | ORIGIN,
            )
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert done.json()["decided"] is True
            assert (await s.owner.env.layer.run(run_id)).state == "succeeded"
            state = await http.get(f"{PREFIX}/runs/{run_id}", headers=_studio("anna"))
            assert state.json()["waiting_step"] is None
            await _chained_decisions(s)

            # FL-23: Flow's list answers at once; a count kept for at most
            # 20 s and polled every 30 s shows it within 60 s.
            listed = await http.get(PREFIX + "/me/tasks", headers=_studio("ben"))
            assert listed.json()["tasks"] == []
            counted = await http.get(PREFIX + "/me/tasks/summary", headers=_studio("ben"))
            after = pk_tasks.parse_summary(counted.content)
            assert (after.open, after.revision != before.revision) == (0, True)
            assert TASK_COUNT_MAX_AGE_S + STUDIO_POLL_S <= DEADLINE_S

    run(body())


def test_a_rejection_from_a_studio_app_needs_no_comment(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The Studio gateway sends outcome and parameter hash only (FL-24): a
    rejection without a comment is taken and the run goes on to its end;
    the comment of FLO-09-A1 stays optional on this route."""

    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.owner.apply(PURCHASE)
            run_id = await _start_as_anna_through_studio(s)
            (item,) = (await s.api.http.get(PREFIX + "/me/tasks", headers=_studio("ben"))).json()[
                "tasks"
            ]
            task_id = item["ref"]["task"]
            shown = (
                await s.api.http.get(f"{PREFIX}/tasks/{task_id}", headers=_studio("ben"))
            ).json()
            rejected = await s.api.http.post(
                f"{PREFIX}/tasks/{task_id}/decision",
                json={"outcome": "rejected", "parameter_hash": shown["parameter_hash"]},
                headers=_studio("ben", key=True) | ORIGIN,
            )
            assert rejected.status_code == 200, rejected.text  # noqa: PLR2004
            assert rejected.json()["decided"] is True
            view = await s.owner.env.layer.run(run_id)
            assert view.state != "waiting"
            assert view.steps[0].output["decision"] == "rejected"
            stored = await s.owner.env.pool.fetchval("SELECT comment FROM flow_api.approval_votes")
            assert stored is None

    run(body())


def test_a_form_step_is_filled_in_from_the_app(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    form_step = PURCHASE.replace(
        "studio_app: {app_ref: purchase-app}",
        "studio_app: {app_ref: purchase-app}\n      title: Enter the cost centre\n"
        "      form: {schema: {type: object,"
        " required: [cost_centre], properties: {cost_centre: {type: string, maxLength: 10}}}}",
    )

    async def body() -> None:
        async with separate(dsn, tmp_path) as s:
            await s.owner.apply(form_step)
            started = await s.api.http.post(
                PREFIX + "/runs",
                json={"workflow": "purchase", "input": {"item": "Desk"}},
                headers=_studio("anna", key=True),
            )
            run_id = started.json()["run_id"]
            assert await s.owner.env.layer.claim("w1", 5) == []
            await approvals_of(s.owner).sync(now=dt.datetime.now(dt.UTC))
            (item,) = (await s.api.http.get(PREFIX + "/me/tasks", headers=_studio("ben"))).json()[
                "tasks"
            ]
            task_id = item["ref"]["task"]
            shown = (
                await s.api.http.get(f"{PREFIX}/tasks/{task_id}", headers=_studio("ben"))
            ).json()
            assert shown["kind"] == "form" and shown["form"]["required"] == ["cost_centre"]
            state = (
                await s.api.http.get(f"{PREFIX}/runs/{run_id}", headers=_studio("anna"))
            ).json()
            assert state["waiting_step"] == {
                "id": "release",
                "title": "Enter the cost centre",
                "kind": "form",
            }
            filled = await s.api.http.post(
                f"{PREFIX}/tasks/{task_id}/form",
                json={"form": {"cost_centre": "4711"}, "parameter_hash": shown["parameter_hash"]},
                headers=_studio("ben", key=True),
            )
            assert filled.json()["decided"] is True, filled.text
            view = await s.owner.env.layer.run(run_id)
            assert view.steps[0].output["form"] == {"cost_centre": "4711"}

    run(body())
