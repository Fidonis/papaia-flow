"""Test run, review, activation and versions over the API (FL-05, FL-06;
FLO-06, FLO-07; ADR 0163).

A test run writes nothing at targets and starts no run; it is in the audit
trail as a test run. The review shows the changes and a text compare; a
restored version is a new submission that brings the old content back
once it is reviewed and activated, while every version stays.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from api_support import APPROVERS, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import PREFIX
from papaia_flow_services.problems import ApiError

V1 = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: ra1, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: pause
      title: Warten
      type: wait@1
      duration: 1h
    - id: tell
      type: notify@1
      to: {groups: [sales]}
      text: "Order ${trigger.data.number}"
    - {id: done, type: end@1, outcome: succeeded}
"""
V2 = V1.replace("duration: 1h", "duration: 2h")


async def _post(r: ApiRig, path: str, body: Any, *roles: str, sub: str) -> Any:
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(*roles, sub=sub, key=str(uuid.uuid4()))
    )


async def _get(r: ApiRig, path: str, *roles: str, sub: str = "adm") -> Any:
    return await r.http.get(PREFIX + path, headers=auth(*(roles or ("flow-admin",)), sub=sub))


async def _approve_and_activate(r: ApiRig, release: dict[str, Any]) -> Any:
    for slot in release["slots"]:
        decided = await _post(
            r,
            f"/releases/{release['id']}/decision",
            {"slot": slot, "decision": "approve"},
            "flow-reviewer",
            sub=APPROVERS[slot],
        )
        assert decided.status_code == 200, decided.text  # noqa: PLR2004
    return await _post(r, f"/releases/{release['id']}/activate", {}, "flow-admin", sub="adm")


async def _submit(r: ApiRig, text: str) -> dict[str, Any]:
    answer = await _post(r, "/releases", {"definition": text}, "flow-admin", sub="anna")
    assert answer.status_code == 201, answer.text  # noqa: PLR2004
    release: dict[str, Any] = answer.json()
    return release


def test_a_test_run_writes_nothing_and_is_a_test_run_in_the_trail(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            answer = await _post(
                r,
                "/workflows/test-run",
                {"definition": V1, "input": {"number": "A-7"}, "approval": "approved"},
                "flow-author",
                sub="anna",
            )
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            result = answer.json()
            assert result["mode"] == "test" and result["workflow"] == "ra1"
            tell = next(s for s in result["steps"] if s["step"] == "tell")
            assert (tell["state"], tell["writes"]) == ("would_send", True)
            assert tell["input"]["text"] == "Order A-7"
            # No run, no job at a target, no notification (FLO-06-A1, A3).
            assert await r.env.layer.runs() == []
            assert await r.env.val("SELECT count(*) FROM flow_providers.action_jobs") == 0
            assert await r.env.val("SELECT count(*) FROM flow_api.notifications") == 0
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            trail = [c["body"] for c in chain if '"workflow.test_run"' in c["body"]]
            assert len(trail) == 1 and '"mode": "test"' in trail[0]
            assert "A-7" not in trail[0]
            # Unknown fields and a folder out of reach are refused.
            odd = await _post(
                r, "/workflows/test-run", {"definition": V1, "run": 1}, "flow-author", sub="anna"
            )
            assert (odd.status_code, odd.json()["code"]) == (400, "FLOW-API-INVALID-REQUEST")
            hidden = await r.http.post(
                PREFIX + "/workflows/test-run",
                json={"definition": V1},
                headers=auth("flow-author", sub="eve", groups=("/flow/other",), key="k-eve"),
            )
            assert hidden.status_code in {403, 404}

    run(body())


def test_the_test_run_form_of_a_stored_workflow_is_prefilled(dsn: str) -> None:  # noqa: F811
    """FL-05: the console fills the input from the trigger schema; only who
    may test the workflow reads the sample."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            text = V1.replace(
                "    - {id: start, type: manual@1}\n",
                "    - id: start\n      type: manual@1\n      input_schema:\n"
                "        type: object\n        properties:\n"
                "          number: {type: string, examples: [A-7]}\n"
                "          due: {type: string, format: date}\n",
            )
            assert (await _approve_and_activate(r, await _submit(r, text))).status_code == 201  # noqa: PLR2004
            answer = await _get(r, "/workflows/ra1/test-run/sample", "flow-author", sub="anna")
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert answer.json() == {
                "workflow": "ra1",
                "trigger": "start",
                "input": {"number": "A-7", "due": "2026-05-12"},
                "placeholders": ["due"],
            }
            hidden = await r.http.get(
                PREFIX + "/workflows/ra1/test-run/sample",
                headers=auth("flow-author", sub="eve", groups=("/flow/other",)),
            )
            assert hidden.status_code in {403, 404}
            missing = await _get(r, "/workflows/none/test-run/sample", "flow-author", sub="anna")
            assert missing.status_code == 404  # noqa: PLR2004

    run(body())


def test_the_review_shows_changes_and_keeps_the_author_from_the_own_version(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            first = await _approve_and_activate(r, await _submit(r, V1))
            assert first.status_code == 201, first.text  # noqa: PLR2004
            release = await _submit(r, V2)
            seen = (await _get(r, f"/releases/{release['id']}", "flow-reviewer", sub="rev")).json()
            assert {"kind": "step_changed", "name": "Warten"} in seen["review"]["changes"]
            ops = {(x["op"], x["text"].strip()) for x in seen["review"]["compare"]["lines"]}
            assert {("-", "duration: 1h"), ("+", "duration: 2h")} <= ops
            assert seen["review"]["version_before"] == "1.0"
            assert seen["review"]["model_dependent"] == []
            assert seen["self_review"] is False
            # Four eyes hold while nothing else is recorded (fail closed).
            own = (await _get(r, f"/releases/{release['id']}", "flow-admin", sub="anna")).json()
            assert own["self_review"] is True

    run(body())


def test_the_decisions_of_a_release_name_the_person_from_the_directory(
    dsn: str,  # noqa: F811
) -> None:
    """FLOW-108 (FLO-07): a decision and the submitter carry the display name
    of the directory next to the id; a person not in the directory is named
    by the id. The decision's own answer carries the names as well."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            release = await _submit(r, V1)
            answers = []
            for slot in release["slots"]:
                decided = await _post(
                    r,
                    f"/releases/{release['id']}/decision",
                    {"slot": slot, "decision": "approve"},
                    "flow-reviewer",
                    sub=APPROVERS[slot],
                )
                assert decided.status_code == 200, decided.text  # noqa: PLR2004
                answers.append(decided.json())
            last = answers[-1]
            assert last["submitter"] == "P-anna"
            assert last["submitter_name"] == "P-anna"
            assert all(d["name"] == d["person"] for d in last["decisions"])
            # Named after the decisions: a directory entry brings its own
            # groups, and the rig's decisions rely on the token's.
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source, display_name) VALUES ($1, $1, $1, true, 'idp', $2)",
                "P-rev",
                "Ben Berger",
            )
            seen = (await _get(r, f"/releases/{release['id']}")).json()
            names = {d["person"]: d["name"] for d in seen["decisions"]}
            assert names["P-rev"] == "Ben Berger"
            assert all(name == person for person, name in names.items() if person != "P-rev")
            assert seen["submitter"] == "P-anna"
            assert seen["submitter_name"] == "P-anna"

    run(body())


MODEL = (
    V1.replace(
        "  data_class: internal\n", "  data_class: internal\n  compliance: {ai_act: minimal}\n"
    )
    .replace(
        "  steps:\n",
        "  steps:\n"
        "    - id: read\n"
        "      title: Bestellung lesen\n"
        "      type: llm@1\n"
        "      timeout: 30s\n"
        "      model: papaia-chat\n"
        "      system: Summarise the order in one sentence.\n"
        '      input: {order: "${trigger.data}"}\n',
    )
    .replace('text: "Order ${trigger.data.number}"', 'text: "${steps.read.output.text}"')
)


def test_the_review_names_the_steps_that_depend_on_a_model_answer(
    dsn: str,  # noqa: F811
) -> None:
    """FLO-45-A9: the review of a version shows the steps whose value comes
    from the answer of a model step, by plain name."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            release = await _submit(r, MODEL)
            seen = (await _get(r, f"/releases/{release['id']}", "flow-reviewer", sub="rev")).json()
            assert seen["review"]["model_dependent"] == [
                {"step": "tell", "models": ["Bestellung lesen"]}
            ]

    run(body())


def test_restore_gives_the_old_content_a_new_version_and_keeps_every_version(  # noqa: PLR0915
    dsn: str,  # noqa: F811
) -> None:
    """FLO-07-A3 (ADR 0114 as changed by ADR 0170): the restore of version
    1.0 is the draft of a new number bound to the digest of 1.0; it needs a
    review, the active version stays active, and 1.0 and 1.1 stay as they
    were. The history names the origin."""

    async def body() -> None:  # noqa: PLR0915 - one walk through the restore
        async with api_rig(dsn) as r:
            first = await _approve_and_activate(r, await _submit(r, V1))
            assert first.status_code == 201  # noqa: PLR2004
            # A run of 1.0 that waits through the restore (FLO-07-A2).
            started = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "ra1", "input": {"number": "A-1"}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert started.status_code == 201, started.text  # noqa: PLR2004
            run_id = started.json()["run_id"]
            assert (await _approve_and_activate(r, await _submit(r, V2))).status_code == 201  # noqa: PLR2004
            listed = (await _get(r, "/workflows/ra1/versions")).json()["versions"]
            assert [v["version"] for v in listed] == ["1.1", "1.0"]
            before = {v["version"]: v for v in listed}
            old = (await _get(r, "/workflows/ra1/versions/1.0")).json()
            assert old["definition"] == V1
            # The comparison by step (ADR 0190) reads both versions.
            changes = (await _get(r, "/workflows/ra1/versions/1.1/changes?from=1.0")).json()
            assert (changes["from"], changes["to"]) == ("1.0", "1.1")
            assert isinstance(changes["steps"], list)
            nothing = await _get(r, "/workflows/ra1/versions/1.1/changes")
            assert nothing.status_code == 400  # noqa: PLR2004
            # The evaluation cases of a version (ADR 0191): none in these.
            evaluated = await _get(r, "/workflows/ra1/versions/1.1/evaluation?against=1.0")
            assert evaluated.status_code == 200, evaluated.text  # noqa: PLR2004
            assert (evaluated.json()["against"], evaluated.json()["cases"]) == ("1.0", [])
            # What the confirmation names before anything is created.
            assert old["restore_as"] == "1.2"
            missing = await _get(r, "/workflows/ra1/versions/7.0")
            assert missing.status_code == 404  # noqa: PLR2004

            restored = await _post(
                r, "/workflows/ra1/versions/1.0/restore", {}, "flow-author", sub="anna"
            )
            assert restored.status_code == 201, restored.text  # noqa: PLR2004
            release = restored.json()
            assert release["state"] == "submitted"
            assert release["change_note"] == "restored from version 1.0"
            assert (release["version"], release["restored_from"]) == ("1.2", "1.0")
            # The chain names the origin of the submission, never content.
            chain = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            submitted = [c["body"] for c in chain if '"release.submitted"' in c["body"]]
            assert '"restored_from": "1.0"' in submitted[-1]
            # The active version stays active until the new one is reviewed.
            active = (await _get(r, "/workflows/ra1")).json()["active"]
            assert active["version"] == "1.1"
            listed = (await _get(r, "/workflows/ra1/versions")).json()["versions"]
            assert [(v["version"], v["active"], v["draft"]) for v in listed] == [
                ("1.2", False, True),
                ("1.1", True, False),
                ("1.0", False, False),
            ]
            assert listed[0]["restored_from"] == "1.0"
            assert listed[0]["definition_digest"] == old["definition_digest"]
            assert listed[0]["change_note"] == "restored from version 1.0"
            # The draft of the new number shows the old content.
            draft = (await _get(r, "/workflows/ra1/versions/1.2")).json()
            assert draft["definition"] == V1 and draft["restored_from"] == "1.0"

            activated = await _approve_and_activate(r, release)
            assert activated.status_code == 201, activated.text  # noqa: PLR2004
            assert activated.json()["version"] == "1.2"
            shown = (await _get(r, "/workflows/ra1")).json()
            assert shown["active"]["definition_digest"] == old["definition_digest"]
            assert shown["active"]["version"] == "1.2"
            assert shown["active"]["restored_from"] == "1.0"
            # The earlier activation of the same content keeps its number.
            kept = [h["version"] for h in shown["history"] if h["state"] != "draft"]
            assert kept == ["1.2", "1.1", "1.0"]
            versions = (await _get(r, "/workflows/ra1/versions")).json()["versions"]
            assert [(v["version"], v["active"], v["draft"]) for v in versions] == [
                ("1.2", True, False),
                ("1.1", False, False),
                ("1.0", False, False),
            ]
            summary = (await _get(r, "/workflows")).json()["workflows"]
            assert [w["version"] for w in summary if w["workflow"] == "ra1"] == ["1.2"]
            # The run keeps the number it started under, also when the
            # restored content has the same deployment digest.
            assert shown["active"]["deployment_digest"] == first.json()["deployment_digest"]
            assert (await _get(r, f"/runs/{run_id}")).json()["version"] == "1.0"
            rows = (await _get(r, "/runs?workflow=ra1")).json()["runs"]
            assert [x["version"] for x in rows if x["run_id"] == run_id] == ["1.0"]
            for v in versions[1:]:
                same = {k: before[v["version"]][k] for k in ("definition_digest", "created_at")}
                assert {k: v[k] for k in same} == same
                assert v["restored_from"] is None
            # A number is never given twice: the next change follows 1.2.
            third = await _approve_and_activate(
                r, await _submit(r, V1.replace("duration: 1h", "duration: 3h"))
            )
            assert third.json()["version"] == "1.3"

            odd = await _post(
                r, "/workflows/ra1/versions/1.0/restore", {"x": 1}, "flow-author", sub="anna"
            )
            assert (odd.status_code, odd.json()["code"]) == (400, "FLOW-API-INVALID-REQUEST")

    run(body())


def test_flow_control_binds_a_restored_version_only_to_the_digest_of_its_origin(
    dsn: str,  # noqa: F811
) -> None:
    """flow-control takes no number and no origin on trust: a restore whose
    definition is not the one of the named version is refused."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            assert (await _approve_and_activate(r, await _submit(r, V1))).status_code == 201  # noqa: PLR2004
            assert (await _approve_and_activate(r, await _submit(r, V2))).status_code == 201  # noqa: PLR2004
            args = {
                "definition": V2.replace("duration: 2h", "duration: 5h"),
                "actor": "anna",
                "person": "anna",
                "service": None,
                "use_rights": [],
                "service_accounts": ["svc-flow-demo"],
                "change_note": "",
                "restored_from": "1.0",
            }
            with pytest.raises(ApiError) as caught:
                await r.api.control.send("submit_release", args, "c" * 64)
            assert caught.value.code == "FLOW-API-INVALID-REQUEST"
            listed = (await _get(r, "/workflows/ra1/versions")).json()["versions"]
            assert [v["version"] for v in listed] == ["1.1", "1.0"]

    run(body())


def test_a_restore_waiting_for_its_review_lends_its_number_to_nothing(
    dsn: str,  # noqa: F811
) -> None:
    """The reserved number is no way around the review: it names no
    deployment for a rollback, and a rollback to the old content meanwhile
    is shown with the old number everywhere (versions, workflow, inventory,
    runs), also after a later activation."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            assert (await _approve_and_activate(r, await _submit(r, V1))).status_code == 201  # noqa: PLR2004
            assert (await _approve_and_activate(r, await _submit(r, V2))).status_code == 201  # noqa: PLR2004
            restored = await _post(
                r, "/workflows/ra1/versions/1.0/restore", {}, "flow-author", sub="anna"
            )
            assert restored.json()["version"] == "1.2"
            ahead = await _post(
                r, "/workflows/ra1/rollback", {"version": "1.2"}, "flow-operator", sub="otto"
            )
            assert ahead.status_code == 404, ahead.text  # noqa: PLR2004
            back = await _post(
                r, "/workflows/ra1/rollback", {"version": "1.0"}, "flow-operator", sub="otto"
            )
            assert back.status_code == 201, back.text  # noqa: PLR2004
            assert back.json()["version"] == "1.0"
            plan = await _post(r, "/workflows/plan", {"definition": V1}, "flow-author", sub="anna")
            assert plan.json()["version"]["next"] == "1.0"
            listed = (await _get(r, "/workflows/ra1/versions")).json()["versions"]
            assert [(v["version"], v["active"], v["draft"]) for v in listed] == [
                ("1.2", False, True),
                ("1.1", False, False),
                ("1.0", True, False),
            ]
            shown = (await _get(r, "/workflows/ra1")).json()
            assert (shown["active"]["version"], shown["active"]["restored_from"]) == ("1.0", None)
            kept = [h["version"] for h in shown["history"] if h["state"] != "draft"]
            assert kept == ["1.0", "1.1", "1.0"]
            summary = (await _get(r, "/workflows")).json()["workflows"]
            assert [w["version"] for w in summary if w["workflow"] == "ra1"] == ["1.0"]
            items = (await _get(r, "/inventory", "flow-auditor")).json()["items"]
            assert [i["version"] for i in items if i["id"] == "flow:workflow:ra1"] == ["1.0"]
            started = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "ra1", "input": {"number": "A-2"}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert started.status_code == 201, started.text  # noqa: PLR2004
            run_id = started.json()["run_id"]
            assert (await _get(r, f"/runs/{run_id}")).json()["version"] == "1.0"
            rows = (await _get(r, "/runs?workflow=ra1")).json()["runs"]
            assert [x["version"] for x in rows if x["run_id"] == run_id] == ["1.0"]
            # A later activation does not make the reserved number a target.
            later = await _approve_and_activate(
                r, await _submit(r, V1.replace("duration: 1h", "duration: 3h"))
            )
            assert later.json()["version"] == "1.3"
            ahead = await _post(
                r, "/workflows/ra1/rollback", {"version": "1.2"}, "flow-operator", sub="otto"
            )
            assert ahead.status_code == 404, ahead.text  # noqa: PLR2004
            assert (await _get(r, f"/runs/{run_id}")).json()["version"] == "1.0"

    run(body())


def test_a_rejected_restore_is_shown_as_rejected_and_names_nothing(
    dsn: str,  # noqa: F811
) -> None:
    """A restore whose release is rejected is no draft any more: the list
    says so, its number stays used and names no deployment, and its content
    can be restored again."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            assert (await _approve_and_activate(r, await _submit(r, V1))).status_code == 201  # noqa: PLR2004
            assert (await _approve_and_activate(r, await _submit(r, V2))).status_code == 201  # noqa: PLR2004
            restored = await _post(
                r, "/workflows/ra1/versions/1.0/restore", {}, "flow-author", sub="anna"
            )
            release = restored.json()
            assert release["version"] == "1.2"
            slot = release["slots"][0]
            rejected = await _post(
                r,
                f"/releases/{release['id']}/decision",
                {"slot": slot, "decision": "reject", "reason": "Nicht mehr gültig."},
                "flow-reviewer",
                sub=APPROVERS[slot],
            )
            assert rejected.json()["state"] == "rejected", rejected.text
            listed = (await _get(r, "/workflows/ra1/versions")).json()["versions"]
            assert [(v["version"], v["active"], v["draft"], v["rejected"]) for v in listed] == [
                ("1.2", False, False, True),
                ("1.1", True, False, False),
                ("1.0", False, False, False),
            ]
            ahead = await _post(
                r, "/workflows/ra1/rollback", {"version": "1.2"}, "flow-operator", sub="otto"
            )
            assert ahead.status_code == 404, ahead.text  # noqa: PLR2004
            again = (await _get(r, "/workflows/ra1/versions/1.0")).json()
            assert again["restore_as"] == "1.3"

    run(body())
