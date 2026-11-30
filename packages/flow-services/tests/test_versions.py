"""Human versions of a workflow over the API (ADR 0114).

The server assigns ``major.minor`` when a definition digest becomes active
for the first time, from the compatibility of the change; a version is bound
to its digest for good, runs stay on the digest they started with, and a
rollback names a version as well as a digest.
"""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest
from api_support import APPROVERS, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl

V1 = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: ask, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
    - id: by-api
      type: api@1
  steps:
    - id: answer
      type: wait_signal@1
      signal: reply
      correlation: "${trigger.data.key}"
    - {id: done, type: end@1, outcome: succeeded}
"""
NOTE_STEP = "    - {id: note, type: set@1, values: {seen: true}}\n"
V2 = V1.replace("    - {id: done,", NOTE_STEP + "    - {id: done,")
V3 = V2.replace("    - id: by-api\n      type: api@1\n", "")


async def activate(r: ApiRig, text: str, **extra: Any) -> Any:
    await r.approve(text)
    return await r.http.post(
        PREFIX + "/workflows",
        json={"definition": text, "state": "active", **extra},
        headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
    )


async def get(r: ApiRig, path: str, *roles: str) -> Any:
    answer = await r.http.get(PREFIX + path, headers=auth(*(roles or ("flow-admin",)), sub="adm"))
    assert answer.status_code == 200, answer.text  # noqa: PLR2004
    return answer.json()


def test_versions_follow_the_compatibility_of_changes(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            first = await activate(r, V1)
            assert first.status_code == 201, first.text  # noqa: PLR2004
            assert first.json()["version"] == "1.0"
            started = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "ask", "input": {"key": "k-1"}},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            run_id = started.json()["run_id"]
            await r.env.layer.claim("w", 5)

            # A compatible change: the minor part moves, the note is kept and
            # the change is told in words.
            second = await activate(r, V2, change_note="records that an answer was seen")
            assert second.status_code == 201, second.text  # noqa: PLR2004
            assert second.json()["version"] == "1.1"
            listed = (await get(r, "/workflows/ask/versions"))["versions"]
            assert [(v["version"], v["bump"], v["active"]) for v in listed] == [
                ("1.1", "minor", True),
                ("1.0", "first", False),
            ]
            assert listed[0]["change_note"] == "records that an answer was seen"
            assert listed[0]["changes"] == ["step 'note' added"]
            assert listed[0]["definition_digest"] == second.json()["definition_digest"]

            # A draft that removes a trigger: planned as 2.0 before anyone activates it.
            planned = await r.http.post(
                PREFIX + "/workflows/plan",
                json={"definition": V3},
                headers=auth("flow-author", sub="anna"),
            )
            assert planned.json()["version"] == {
                "next": "2.0",
                "bump": "major",
                "reasons": ["trigger_removed:by-api"],
                "changes": ["trigger 'by-api' removed"],
            }
            third = await activate(r, V3)
            assert third.json()["version"] == "2.0"

            # The run that waits since 1.0 ends on the digest it started with.
            sent = await r.http.post(
                PREFIX + "/workflows/ask/signals",
                json={"signal": "reply", "correlation": "k-1"},
                headers=auth("flow-user", key=str(uuid.uuid4())),
            )
            assert sent.json()["woken"] == [run_id]
            seen = await get(r, f"/runs/{run_id}")
            assert seen["state"] == "succeeded"
            assert seen["deployment_digest"] == first.json()["deployment_digest"]
            assert seen["version"] == "1.0"
            assert "note" not in [s["id"] for s in seen["steps"]]
            rows = (await get(r, "/runs?workflow=ask"))["runs"]
            assert [x["version"] for x in rows if x["run_id"] == run_id] == ["1.0"]

            # Rollback by version: the digest of 1.0 again, under its number.
            back = await r.http.post(
                PREFIX + "/workflows/ask/rollback",
                json={"version": "1.0"},
                headers=auth("flow-operator", sub="otto", key=str(uuid.uuid4())),
            )
            assert back.status_code == 201, back.text  # noqa: PLR2004
            assert back.json()["deployment_digest"] == first.json()["deployment_digest"]
            assert back.json()["version"] == "1.0"
            shown = await get(r, "/workflows/ask")
            assert shown["active"]["version"] == "1.0"
            assert [h["version"] for h in shown["history"] if h["state"] != "draft"][:4] == [
                "1.0",
                "2.0",
                "1.1",
                "1.0",
            ]
            summary = (await get(r, "/workflows"))["workflows"]
            assert [w["version"] for w in summary if w["workflow"] == "ask"] == ["1.0"]
            # No number is given twice: the next change follows the highest one.
            fourth = await activate(r, V2.replace("seen: true", "seen: false"))
            assert fourth.json()["version"] == "2.1"
            unknown = await r.http.post(
                PREFIX + "/workflows/ask/rollback",
                json={"version": "7.0"},
                headers=auth("flow-operator", sub="otto", key=str(uuid.uuid4())),
            )
            assert unknown.status_code == 404  # noqa: PLR2004
            for bad in ({}, {"version": "one"}, {"version": "1.0", "deployment_digest": "x"}):
                refused = await r.http.post(
                    PREFIX + "/workflows/ask/rollback",
                    json=bad,
                    headers=auth("flow-operator", sub="otto", key=str(uuid.uuid4())),
                )
                assert refused.json()["code"] == "FLOW-API-INVALID-REQUEST", bad

    run(body())


def test_a_version_cannot_be_rewritten_and_a_label_moves(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            assert (await activate(r, V1, label="stable")).json()["version"] == "1.0"
            second = await activate(r, V2, change_note="x", label="stable")
            assert second.status_code == 201, second.text  # noqa: PLR2004
            listed = (await get(r, "/workflows/ask/versions"))["versions"]
            assert [(v["version"], v["labels"]) for v in listed] == [
                ("1.1", ["stable"]),
                ("1.0", []),
            ]
            for statement in (
                "UPDATE flow_api.workflow_versions SET change_note = 'other'",
                "DELETE FROM flow_api.workflow_versions",
            ):
                with pytest.raises(asyncpg.PostgresError, match="immutable"):
                    await r.env.pool.execute(statement)
            for bad in ({"change_note": "two\nlines"}, {"label": "Not A Label"}):
                refused = await activate(r, V3, **bad)
                assert refused.json()["code"] == "FLOW-API-INVALID-REQUEST", bad
            assert (await get(r, "/workflows/ask"))["active"]["version"] == "1.1"

    run(body())


def test_the_profile_kritis_asks_for_a_change_note(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.security_profile = "kritis"
            refused = await activate(r, V1)
            assert refused.status_code == 422, refused.text  # noqa: PLR2004
            assert refused.json()["code"] == "FLOW-VERSION-CHANGE-NOTE-REQUIRED"
            assert await r.api.deployments.active("ask") is None
            done = await activate(r, V1, change_note="first release")
            assert done.json()["version"] == "1.0"
            # The note of a submitted release is the note of its activation.
            submitted = await r.http.post(
                PREFIX + "/releases",
                json={"definition": V2, "change_note": "from the release"},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert submitted.status_code == 201, submitted.text  # noqa: PLR2004
            release = submitted.json()
            assert release["change_note"] == "from the release"
            for slot in release["slots"]:
                await r.http.post(
                    f"{PREFIX}/releases/{release['id']}/decision",
                    json={"slot": slot, "decision": "approve"},
                    headers=auth("flow-reviewer", sub=APPROVERS[slot], key=str(uuid.uuid4())),
                )
            activated = await r.http.post(
                f"{PREFIX}/releases/{release['id']}/activate",
                json={},
                headers=auth("flow-operator", sub="otto", key=str(uuid.uuid4())),
            )
            assert activated.status_code == 201, activated.text  # noqa: PLR2004
            assert activated.json()["version"] == "1.1"
            newest = (await get(r, "/workflows/ask/versions"))["versions"][0]
            assert newest["change_note"] == "from the release"

    run(body())
