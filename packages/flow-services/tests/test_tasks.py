"""Shared task items and GET /me/tasks (review panel item 8, ADR 0071)."""

from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace
from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, plan, run  # noqa: F401 - fixture
from test_api import CALLER_HELLO, _echo_manifest

from papaia_flow_engine.interface import StepPlan
from papaia_flow_services.api import PREFIX
from papaia_flow_services.tasks import FORMAT, open_slots, ordered, release_item, run_item

# -- format -----------------------------------------------------------------------------


def _run(run_id: int = 7, workflow: str = "invoices") -> Any:
    return SimpleNamespace(
        run_id=run_id,
        workflow=workflow,
        folder="finance",
        started_at=dt.datetime(2026, 11, 18, 9, tzinfo=dt.UTC),
    )


def test_item_has_no_run_data_and_no_way_to_decide() -> None:
    item = run_item(_run(), "run_approval").as_dict()
    assert item["format"] == FORMAT
    assert item["id"] == "flow:run:7:run_approval"
    assert item["source"] == "flow"
    assert item["title"]["de"] == "Freigabe im Ablauf „invoices“"
    assert item["href"] == "/tasks/runs/7"
    assert item["decide"] == {"where": "flow", "max_age_s": 300, "one_click": False}
    assert set(item) == {
        "format", "id", "source", "kind", "title", "subject", "folder", "href",
        "created_at", "due_at", "risk_level", "ref", "decide",
    }  # fmt: skip


def _release(**kw: Any) -> dict[str, Any]:
    base = {
        "id": 3,
        "workflow": "invoices",
        "folder": "finance",
        "environment": "prod",
        "state": "submitted",
        "slots": ["reviewer", "data_owner"],
        "express": False,
        "blocked_at": None,
        "review_due": None,
        "risk_level": "H",
        "created_at": "2026-11-18T08:00:00+00:00",
    }
    return {**base, **kw}


def test_open_slots_of_submitted_and_express_releases() -> None:
    assert open_slots(_release(), []) == ["reviewer", "data_owner"]
    assert open_slots(_release(), ["reviewer"]) == ["data_owner"]
    assert open_slots(_release(slots=["self"]), []) == []
    express = _release(state="active", express=True, review_due="2026-12-01T00:00:00+00:00")
    assert open_slots(express, ["reviewer"]) == ["data_owner"]
    assert open_slots(express, ["reviewer", "data_owner"]) == []
    assert open_slots({**express, "blocked_at": "x"}, []) == []
    assert open_slots(_release(state="rejected"), []) == []


def test_due_items_come_first() -> None:
    due = release_item(_release(id=1, review_due="2026-11-20T00:00:00+00:00"), "data_owner")
    newer = run_item(_run(9), "run_review")
    older = run_item(
        SimpleNamespace(**{**vars(_run(8)), "started_at": dt.datetime(2026, 1, 1, tzinfo=dt.UTC)}),
        "run_review",
    )
    assert [i["id"] for i in ordered([older, newer, due])] == [
        "flow:release:1:data_owner",
        "flow:run:9:run_review",
        "flow:run:8:run_review",
    ]


# -- GET /me/tasks ----------------------------------------------------------------------


async def _tasks(r: ApiRig, *roles: str, sub: str) -> list[dict[str, Any]]:
    answer = await r.http.get(PREFIX + "/me/tasks", headers=auth(*roles, sub=sub))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    body: dict[str, Any] = answer.json()
    assert body["format"] == FORMAT
    tasks: list[dict[str, Any]] = body["tasks"]
    return tasks


async def _post(r: ApiRig, path: str, body: Any, *roles: str, sub: str) -> Any:
    headers = auth(*roles, sub=sub, key=str(uuid.uuid4()))
    return await r.http.post(PREFIX + path, json=body, headers=headers)


def test_release_slots_appear_for_who_may_decide_them(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            sent = await _post(r, "/releases", {"definition": HELLO}, "flow-author", sub="anna")
            rid = sent.json()["id"]
            # The rig designates P-dob as data owner of "/" (api_support.APPROVERS).

            def ids(tasks: list[dict[str, Any]]) -> list[str]:
                return [t["id"] for t in tasks]

            assert ids(await _tasks(r, "flow-reviewer", sub="rev")) == [
                f"flow:release:{rid}:reviewer"
            ]
            # The author never sees a slot of the own release (SE-12).
            assert await _tasks(r, "flow-reviewer", "flow-author", sub="anna") == []
            # Without a role that may approve, nothing.
            assert await _tasks(r, "flow-user", sub="ulla") == []
            assert set(ids(await _tasks(r, "flow-reviewer", sub="dob"))) == {
                f"flow:release:{rid}:reviewer",
                f"flow:release:{rid}:data_owner",
            }
            decided = await _post(
                r,
                f"/releases/{rid}/decision",
                {"slot": "reviewer", "decision": "approve"},
                "flow-reviewer",
                sub="rev",
            )
            assert decided.status_code == 200, decided.text  # noqa: PLR2004
            # One person, one slot: rev has nothing left; dob only the data owner slot.
            assert await _tasks(r, "flow-reviewer", sub="rev") == []
            (item,) = await _tasks(r, "flow-reviewer", sub="dob")
            assert item["kind"] == "release_slot"
            assert item["ref"] == {"release_id": rid, "slot": "data_owner", "environment": "dev"}
            assert item["risk_level"] == "H"

    run(body())


def test_runs_that_wait_for_a_person(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            # A caller run whose section ended, as in test_api (SE-08).
            await r.registry.register(_echo_manifest(), endpoint="https://127.0.0.1:9")
            await r.apply(CALLER_HELLO)
            reauth = await r.start("hello-caller")  # started by P-u-1
            (claim,) = await r.env.layer.claim("w1", 1)
            assert claim.run_id == reauth
            await r.env.layer.token_expired(reauth, keep_lease=False)
            waiting = await r.env.layer.enqueue(
                plan(StepPlan("ok", wait="approval", wait_seconds=86400), workflow="hello")
            )
            await r.env.layer.enqueue(
                plan(StepPlan("later", wait="timer", wait_seconds=86400), workflow="hello")
            )

            # The waits are entered at the next claim, without a lease.
            assert await r.env.layer.claim("w1", 5) == []

            # An approval belongs to its assignees (ADR 0077), not to operators;
            # this run has no task yet, so nobody sees it as a task.
            ops = await _tasks(r, "flow-operator", sub="otto")
            assert f"flow:run:{waiting}:run_approval" not in [t["id"] for t in ops]
            # The starter sees the own run that needs a new sign-in, nobody else does.
            mine = await _tasks(r, "flow-user", sub="u-1")
            assert f"flow:run:{reauth}:run_reauth" in [t["id"] for t in mine]
            other = await _tasks(r, "flow-user", sub="u-2")
            assert f"flow:run:{reauth}:run_reauth" not in [t["id"] for t in other]

    run(body())


def test_a_release_task_names_the_workflow_by_its_title() -> None:
    titled = release_item(_release(id=2), "reviewer", "Urlaubsantrag")
    assert titled.title["de"] == "Version von „Urlaubsantrag“ freigeben (Prüfung)"
    assert titled.subject == _release(id=2)["workflow"]
    plain = release_item(_release(id=2), "reviewer")
    assert plain.title["de"].startswith(f"Version von „{_release(id=2)['workflow']}“")
