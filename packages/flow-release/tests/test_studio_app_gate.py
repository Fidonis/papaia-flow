"""The block 'Studio-App' without Studio (FL-24, FLO-37-A6).

Standalone Flow has no Studio: an approval served by a Studio app could
never be decided there. The check refuses it with the reason of the locked
block instead of a run waiting for ever; in the stack Flow keeps the app's
id and checks nothing else about it.
"""

from __future__ import annotations

from dataclasses import replace

from papaia_flow_release.environment import Environment
from papaia_flow_release.lock import build
from release_cases import registry

APPROVAL = """\
    - id: release
      type: approval@1
      assignees: {persons: [P-ben]}
      outcomes: [approved, rejected]
"""


def definition(step: str) -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: purchase, folder: ops}\n"
        "spec:\n"
        "  data_class: internal\n"
        "  run_as: {mode: service, identity: svc-flow-sa}\n"
        "  triggers:\n"
        "    - {id: go, type: manual@1}\n"
        "  steps:\n" + step
    )


WITH_APP = definition(APPROVAL + "      studio_app: {app_ref: purchase-app}\n")
NESTED = definition(
    "    - id: both\n"
    "      type: parallel@1\n"
    "      branches:\n"
    "        - steps:\n"
    "            - id: inner\n"
    "              type: approval@1\n"
    "              assignees: {persons: [P-ben]}\n"
    "              outcomes: [ok]\n"
    "              studio_app: {app_ref: purchase-app}\n"
    "        - steps:\n"
    "            - {id: note, type: set@1, values: {n: 1}}\n"
)


def test_the_stack_keeps_the_app_of_an_approval() -> None:
    assert build(WITH_APP, registry(), Environment("production")).issues == []


def test_standalone_refuses_an_approval_served_by_a_studio_app() -> None:
    result = build(WITH_APP, registry(), replace(Environment("production"), studio_apps=False))
    assert [(i.code, i.path) for i in result.issues] == [
        ("FLOW-REL-STUDIO-NOT-CONFIGURED", "/spec/steps/0/studio_app")
    ]
    assert result.lock is None


def test_standalone_finds_the_app_in_a_nested_step_as_well() -> None:
    result = build(NESTED, registry(), replace(Environment("production"), studio_apps=False))
    assert [i.code for i in result.issues] == ["FLOW-REL-STUDIO-NOT-CONFIGURED"]
    assert result.issues[0].path.endswith("/studio_app")


def test_standalone_keeps_a_plain_approval() -> None:
    plain = definition(APPROVAL)
    assert (
        build(plain, registry(), replace(Environment("production"), studio_apps=False)).issues == []
    )
