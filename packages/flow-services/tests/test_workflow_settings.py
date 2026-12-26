"""Settings of a workflow per installation (ADR 0117).

A definition declares settings; the installation sets values on the workflow
with a second person, without changing the definition. A run keeps the values
it started with.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from api_support import FOUR_EYES_MODES, ApiRig, api_rig, auth, follow_four_eyes
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_definition.templates import templates
from papaia_flow_services.api import PREFIX

OFFER = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: offer, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  settings:
    approver_role:
      type: role
      title: {de: Freigebende Rolle, en: Approving role}
      default: sales-lead
    limit: {type: integer, default: 1000}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: answer
      type: wait_signal@1
      signal: reply
      correlation: "${trigger.data.key}"
    - id: tell
      type: notify@1
      to: {roles: ["${settings.approver_role}"]}
      text: "Offer above ${settings.limit}"
    - {id: done, type: end@1, outcome: succeeded}
"""
SETTINGS = PREFIX + "/workflows/offer/settings"
AUTHOR = {"sub": "aut"}
REVIEWER = {"sub": "rev"}


async def _propose(r: ApiRig, values: dict[str, Any], **who: Any) -> Any:
    who = who or AUTHOR
    return await r.http.put(
        SETTINGS, json={"values": values}, headers=auth("flow-author", key=str(uuid.uuid4()), **who)
    )


async def _decide(r: ApiRig, version: int, decision: str = "approve", **who: Any) -> Any:
    who = who or REVIEWER
    return await r.http.post(
        f"{SETTINGS}/versions/{version}/decision",
        json={"decision": decision, "reason": "checked"},
        headers=auth("flow-reviewer", key=str(uuid.uuid4()), **who),
    )


async def _set(r: ApiRig, values: dict[str, Any]) -> int:
    proposed = await _propose(r, values)
    assert proposed.status_code == 201, proposed.text
    version: int = proposed.json()["version"]
    decided = await _decide(r, version)
    assert (decided.status_code, decided.json()["state"]) == (200, "approved"), decided.text
    return version


async def _start(r: ApiRig, key: str) -> int:
    answer = await r.http.post(
        PREFIX + "/runs",
        json={"workflow": "offer", "input": {"key": key}},
        headers=auth("flow-user", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 201, answer.text
    run_id: int = answer.json()["run_id"]
    await r.env.layer.claim("w", 5)  # the run enters its wait
    return run_id


async def _told(r: ApiRig, key: str) -> dict[str, Any]:
    """Wake the run that waits for ``key`` and return the call of its next step."""
    woken = await r.http.post(
        PREFIX + "/workflows/offer/signals",
        json={"signal": "reply", "correlation": key},
        headers=auth("flow-admin", key=str(uuid.uuid4())),
    )
    assert woken.status_code == 200, woken.text
    (claim,) = await r.env.layer.claim("w", 5)
    assert claim.plan is not None
    config: dict[str, Any] = claim.plan.config
    return config


def test_a_use_needs_the_declaration(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            author = auth("flow-author")
            undeclared = OFFER.replace("    limit: {type: integer, default: 1000}\n", "")
            checked = await r.http.post(
                PREFIX + "/workflows/validate", json={"definition": undeclared}, headers=author
            )
            assert [i["code"] for i in checked.json()["issues"]] == ["FLOW-EXPR-SETTING-UNDECLARED"]
            planned = await r.http.post(
                PREFIX + "/workflows/plan", json={"definition": OFFER}, headers=author
            )
            assert planned.json()["ok"] is True
            assert planned.json()["settings"]["approver_role"]["default"] == "sales-lead"
            # A template lists its settings.
            listing = (await r.http.get(PREFIX + "/templates", headers=author)).json()
            assert all(isinstance(t["settings"], list) for t in listing["templates"])
            name = templates()[0].directory
            one = (await r.http.get(f"{PREFIX}/templates/{name}", headers=author)).json()
            assert isinstance(one["settings"], dict)

    run(body())


def test_a_value_changes_the_next_run_not_a_waiting_run_nor_the_digest(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            applied = await r.apply(OFFER)
            reader = auth("flow-author")
            before = (await r.http.get(SETTINGS, headers=reader)).json()
            assert (before["version"], before["values"]) == (
                0,
                {"approver_role": "sales-lead", "limit": 1000},
            )
            assert before["declared"]["approver_role"]["title"]["en"] == "Approving role"
            waiting = await _start(r, "k-1")
            assert await _set(r, {"approver_role": "board"}) == 1
            after = (await r.http.get(SETTINGS, headers=reader)).json()
            assert (after["version"], after["values"]["approver_role"]) == (1, "board")
            assert after["values"]["limit"] == 1000
            next_run = await _start(r, "k-2")
            # The waiting run goes on with the values it started with.
            old = await _told(r, "k-1")
            assert (old["to"], old["text"]) == ({"roles": ["sales-lead"]}, "Offer above 1000")
            new = await _told(r, "k-2")
            assert new["to"] == {"roles": ["board"]}
            pins = await r.env.rows(
                "SELECT run_id, version, settings FROM flow_api.run_settings ORDER BY run_id"
            )
            assert [(p["run_id"], p["version"]) for p in pins] == [(waiting, 0), (next_run, 1)]
            # Neither the definition nor its digests changed; the bundle
            # carries the declaration and the defaults, not the values here.
            active = (await r.http.get(PREFIX + "/workflows/offer", headers=reader)).json()
            assert active["active"]["deployment_digest"] == applied["deployment_digest"]
            assert active["active"]["definition_digest"] == applied["definition_digest"]
            bundle = (await r.http.get(PREFIX + "/workflows/offer/export", headers=reader)).json()
            assert bundle["definition"] == OFFER
            assert "default: sales-lead" in bundle["definition"]
            assert "board" not in str(bundle)
            # The change is in the governance chain.
            actions = [
                x["action"]
                for x in await r.env.rows(
                    "SELECT body::jsonb ->> 'action' AS action FROM flow_gov.chain ORDER BY seq"
                )
            ]
            assert {"settings.proposed", "settings.decided"} <= set(actions)

    run(body())


def test_values_are_validated_and_need_a_second_person(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(OFFER)
            for values in ({"limit": "many"}, {"colour": "red"}, {"approver_role": ""}):
                refused = await _propose(r, values)
                assert (refused.status_code, refused.json()["code"]) == (
                    422,
                    "FLOW-SETTINGS-REFUSED",
                ), values
                assert refused.json()["problems"]
            not_object = await r.http.put(
                SETTINGS, json={"values": [1]}, headers=auth("flow-author", key="x-1")
            )
            assert not_object.status_code == 400
            proposed = await _propose(r, {"limit": 5})
            assert (proposed.status_code, proposed.json()["state"]) == (201, "proposed")
            # A proposal is not in force.
            shown = (await r.http.get(SETTINGS, headers=auth("flow-author"))).json()
            assert (shown["version"], shown["values"]["limit"]) == (0, 1000)
            assert shown["proposed"]["values"] == {"limit": 5}
            pending = await _propose(r, {"limit": 6})
            assert (pending.status_code, pending.json()["code"]) == (409, "FLOW-SETTINGS-PENDING")
            same = await _decide(r, 1, **AUTHOR)
            assert (same.status_code, same.json()["code"]) == (403, "FLOW-SETTINGS-SAME-PERSON")
            user = await r.http.put(
                SETTINGS, json={"values": {"limit": 7}}, headers=auth("flow-user", key="u-1")
            )
            assert user.status_code == 403
            rejected = await _decide(r, 1, "reject")
            assert rejected.json()["state"] == "rejected"
            again = await _decide(r, 1)
            assert again.json()["code"] == "FLOW-SETTINGS-NOT-PROPOSED"
            assert await _set(r, {"limit": 5}) == 2
            shown = (await r.http.get(SETTINGS, headers=auth("flow-author"))).json()
            assert (shown["version"], shown["values"]) == (
                2,
                {"approver_role": "sales-lead", "limit": 5},
            )
            missing = await r.http.get(
                PREFIX + "/workflows/nope/settings", headers=auth("flow-author")
            )
            assert missing.status_code == 404

    run(body())


@pytest.mark.parametrize("mode", FOUR_EYES_MODES)
def test_the_proposer_approves_settings_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0205: the settings of a workflow follow the four-eyes setting."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await follow_four_eyes(r, mode)
            await r.apply(OFFER)
            proposed = await _propose(r, {"limit": 5})
            assert proposed.status_code == 201, proposed.text  # noqa: PLR2004
            own = await _decide(r, 1, **AUTHOR)
            if mode != "off":
                assert (own.status_code, own.json()["code"]) == (
                    403,
                    "FLOW-SETTINGS-SAME-PERSON",
                ), own.text
                return
            assert own.status_code == 200, own.text  # noqa: PLR2004
            assert own.json()["selbstfreigabe"] is True
            shown = (await r.http.get(SETTINGS, headers=auth("flow-author"))).json()
            assert (shown["version"], shown["values"]["limit"]) == (1, 5)

    run(body())
