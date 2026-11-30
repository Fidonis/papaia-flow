"""A change of structure is a change of behaviour (SE-56 b, T-36).

The editor offers moving a step to another place in the logic, reordering
the cases of a decision and the branches of a parallel block, and moving a
step into or out of a container. Each of these changes what runs or in which
order, so none may pass as ``cosmetic`` and be adopted by one person. Only
fields listed as non-behavioural (titles, descriptions, ``ui``) stay
cosmetic; layout data of the editor lives there.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from papaia_flow_definition.digest import behaviour_digest
from papaia_flow_release.approval import BEHAVIOUR, COSMETIC, Version, change_class

LOCK: dict[str, Any] = {"capabilities": {"mail/send@1": "sha256:1"}}
CAPS = ("action:mail/send@1",)


def _flow() -> dict[str, Any]:
    return {
        "apiVersion": "flow.papaia/v1beta1",
        "kind": "Workflow",
        "metadata": {"name": "structure", "folder": "demo", "title": "Structure"},
        "spec": {
            "data_class": "internal",
            "run_as": {"mode": "service", "identity": "svc-flow-demo"},
            "triggers": [{"id": "t", "type": "schedule/cron@1", "config": {"cron": "0 7 * * *"}}],
            "steps": [
                {"id": "a", "type": "log@1", "text": "a"},
                {"id": "b", "type": "log@1", "text": "b"},
                {
                    "id": "route",
                    "type": "switch@1",
                    "cases": [
                        {"when": "${1 == 1}", "steps": [{"id": "c1", "type": "log@1"}]},
                        {"when": "${2 == 2}", "steps": [{"id": "c2", "type": "log@1"}]},
                    ],
                },
                {
                    "id": "both",
                    "type": "parallel@1",
                    "branches": [
                        {"id": "left", "steps": [{"id": "l", "type": "log@1"}]},
                        {"id": "right", "steps": [{"id": "r", "type": "log@1"}]},
                    ],
                },
                {"id": "guard", "type": "try@1", "steps": [{"id": "g", "type": "log@1"}]},
            ],
        },
    }


def _class(old: dict[str, Any], new: dict[str, Any]) -> str:
    return change_class(
        Version(behaviour_digest(old), LOCK, CAPS), Version(behaviour_digest(new), LOCK, CAPS)
    )


def _reorder_steps(flow: dict[str, Any]) -> None:
    steps = flow["spec"]["steps"]
    steps[0], steps[1] = steps[1], steps[0]


def _reorder_cases(flow: dict[str, Any]) -> None:
    cases = flow["spec"]["steps"][2]["cases"]
    cases.reverse()


def _reorder_branches(flow: dict[str, Any]) -> None:
    flow["spec"]["steps"][3]["branches"].reverse()


def _move_into_container(flow: dict[str, Any]) -> None:
    step = flow["spec"]["steps"].pop(0)
    flow["spec"]["steps"][-1]["steps"].append(step)


def _move_out_of_container(flow: dict[str, Any]) -> None:
    inner = flow["spec"]["steps"][4]["steps"]
    inner.append({"id": "h", "type": "log@1"})
    moved = inner.pop(0)
    flow["spec"]["steps"].append(moved)


def _move_between_cases(flow: dict[str, Any]) -> None:
    cases = flow["spec"]["steps"][2]["cases"]
    cases[1]["steps"].append(cases[0]["steps"].pop(0))
    cases[0]["steps"].append({"id": "c3", "type": "log@1"})


@pytest.mark.parametrize(
    "change",
    [
        _reorder_steps,
        _reorder_cases,
        _reorder_branches,
        _move_into_container,
        _move_out_of_container,
        _move_between_cases,
    ],
)
def test_structural_change_is_behaviour(change: Any) -> None:
    old = _flow()
    new = copy.deepcopy(old)
    change(new)
    assert behaviour_digest(old) != behaviour_digest(new)
    assert _class(old, new) == BEHAVIOUR


def test_layout_in_ui_fields_stays_cosmetic() -> None:
    old = _flow()
    new = copy.deepcopy(old)
    new["spec"]["ui"] = {"layout": {"a": {"x": 120, "y": 40}}, "notes": [{"text": "Hinweis"}]}
    new["spec"]["steps"][0]["ui"] = {"x": 300, "y": 80}
    new["spec"]["steps"][1]["title"] = "Anderer Name"
    assert _class(old, new) == COSMETIC
