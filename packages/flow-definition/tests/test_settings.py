"""The settings block of a definition (ADR 0117): declaration and use."""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_definition import settings
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text

HEAD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: offers, folder: sales}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-sales}
"""
DECLARED = """\
  settings:
    approver_role:
      type: role
      title: {de: Freigebende Rolle, en: Approving role}
      default: sales-lead
    limit: {type: integer, default: 1000}
    region: {type: string, enum: [north, south], default: north}
"""
BODY = """\
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: ask
      type: approval@1
      assignees: {roles: ["${settings.approver_role}"]}
      outcomes: [approve, reject]
      title: "Offer above ${settings.limit}"
    - {id: done, type: end@1, outcome: succeeded}
"""


def codes(text: str) -> list[tuple[str, str]]:
    return [(i.code, i.path) for i in validate_text(text).issues]


def test_a_declared_setting_is_readable_in_steps() -> None:
    report = validate_text(HEAD + DECLARED + BODY)
    assert report.ok, report.issues
    reads = {r for e in report.expressions for r in e.reads}
    assert {"settings.approver_role", "settings.limit"} <= reads


def test_an_undeclared_setting_is_refused() -> None:
    assert ("FLOW-EXPR-SETTING-UNDECLARED", "/spec/steps/0/assignees/roles/0") in codes(HEAD + BODY)
    other = (HEAD + DECLARED + BODY).replace("settings.limit", "settings.limits")
    assert codes(other) == [("FLOW-EXPR-SETTING-UNDECLARED", "/spec/steps/0/title")]


def test_settings_are_read_in_steps_only() -> None:
    # A trigger filter and the concurrency key are evaluated before a run
    # exists; a run pins its settings at its first plan decision.
    text = (HEAD + DECLARED + BODY).replace(
        "{id: start, type: manual@1}",
        '{id: start, type: manual@1, when: "${settings.limit > 0}"}',
    )
    assert codes(text) == [("FLOW-EXPR-SETTINGS-OUTSIDE", "/spec/triggers/0/when")]


@pytest.mark.parametrize(
    ("declaration", "path"),
    [
        ("limit: {type: integer, default: many}", "/spec/settings/limit/default"),
        ("limit: {type: integer, default: 1.5}", "/spec/settings/limit/default"),
        ("flag: {type: boolean, default: 1}", "/spec/settings/flag/default"),
        ("who: {type: person, default: ''}", "/spec/settings/who/default"),
        ("region: {type: string, enum: [a, b], default: c}", "/spec/settings/region/default"),
        ("region: {type: string, enum: [a, 2], default: a}", "/spec/settings/region/enum/1"),
    ],
)
def test_a_default_or_an_enum_outside_the_type_is_refused(declaration: str, path: str) -> None:
    text = HEAD + f"  settings:\n    {declaration}\n" + BODY.replace("${settings.", "${trigger.")
    assert ("FLOW-SETTING-INVALID", path) in codes(text)


@pytest.mark.parametrize(
    "declaration",
    [
        "limit: {type: integer}",  # a default is required
        "limit: {type: money, default: 1}",
        "Limit: {type: integer, default: 1}",
        "limit: {type: integer, default: 1, secret: true}",
    ],
)
def test_the_schema_bounds_a_declaration(declaration: str) -> None:
    text = HEAD + f"  settings:\n    {declaration}\n" + BODY.replace("${settings.", "${trigger.")
    assert any(code.startswith("FLOW-SCHEMA-") for code, _ in codes(text))


def test_values_of_an_installation_are_checked_against_the_declaration() -> None:
    declared = settings.declared(load(HEAD + DECLARED + BODY).data)
    assert settings.defaults(declared) == {
        "approver_role": "sales-lead",
        "limit": 1000,
        "region": "north",
    }
    assert settings.problems(declared, {"limit": 500, "region": "south"}) == []
    found = settings.problems(declared, {"limit": "5", "region": "west", "colour": "red"})
    assert [p.split(":")[0] for p in found] == ["colour", "limit", "region"]
    # Stored values that no longer fit a changed declaration fall back to the default.
    stored: dict[str, Any] = {"limit": 500, "region": "west", "gone": 1}
    assert settings.effective(declared, stored) == {
        "approver_role": "sales-lead",
        "limit": 500,
        "region": "north",
    }
