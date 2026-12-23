"""JSON Schema of v1beta1: AR-11, AR-27, FA-04, FA-05, AR-66 field list."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from definition_cases import with_steps
from papaia_flow_definition import schema as schema_module
from papaia_flow_definition.schema import (
    BUILTIN_STEP_TYPES,
    BUILTIN_TRIGGER_TYPES,
    NON_BEHAVIOURAL,
    SCHEMA_PATH,
    WORKFLOW_ICONS,
    build_schema,
)
from papaia_flow_definition.validator import validate_text


def _walk(node: Any) -> list[Any]:
    out = [node]
    if isinstance(node, dict):
        for v in node.values():
            out += _walk(v)
    elif isinstance(node, list):
        for v in node:
            out += _walk(v)
    return out


def test_committed_schema_file_is_current() -> None:
    assert json.loads(SCHEMA_PATH.read_text(encoding="utf-8")) == build_schema()


def test_schema_main_writes_the_file(tmp_path: Path) -> None:
    out = tmp_path / "s.json"
    schema_module.main([str(out)])
    assert json.loads(out.read_text(encoding="utf-8")) == build_schema()


def test_builtin_types_of_the_schema_are_the_listed_ones() -> None:
    """The schema offers exactly the listed built-in types (FA-05 has no
    upper bound since ADR 0186)."""
    s = build_schema()
    step_types = s["$defs"]["step"]["properties"]["type"]["anyOf"][0]["enum"]
    trigger_types = s["$defs"]["trigger"]["properties"]["type"]["anyOf"][0]["enum"]
    assert set(step_types) == {f"{t}@1" for t in BUILTIN_STEP_TYPES}
    assert set(trigger_types) == {f"{t}@1" for t in BUILTIN_TRIGGER_TYPES}


def test_schema_has_no_jump_target() -> None:
    """AR-11: no property that names a jump target."""
    names: set[str] = set()
    for node in _walk(build_schema()):
        if isinstance(node, dict) and isinstance(node.get("properties"), dict):
            names |= set(node["properties"])
    assert not names & {"goto", "jump", "next", "next_step", "on_success", "label", "target_step"}


def test_non_behavioural_list_is_in_the_schema_and_closed() -> None:
    assert build_schema()["x-flow-non-behavioural"] == list(NON_BEHAVIOURAL)
    assert set(NON_BEHAVIOURAL) == {
        "/metadata/title",
        "/metadata/description",
        "/metadata/icon",
        "/metadata/labels",
        "/spec/ui",
        "trigger:/title",
        "trigger:/description",
        "trigger:/ui",
        "step:/title",
        "step:/description",
        "step:/ui",
        "step:/form/ui",
    }


def _codes(text: str) -> list[str]:
    return [i.code for i in validate_text(text).issues]


@pytest.mark.parametrize(
    "attr",
    [
        "retry: {max_attempts: 3, backoff: exponential, initial: 2s, max_interval: 1m}",
        "timeout: 30s",
        "on_error: continue",
        'idempotency_key: "${trigger.id}"',
        "compensate:\n        - {id: undo, type: set@1, values: {undone: true}}",
    ],
)
def test_step_attributes_accepted(attr: str) -> None:
    """FA-04, schema part: every step can carry the attribute."""
    text = with_steps(f"    - id: a\n      type: set@1\n      values: {{}}\n      {attr}\n")
    assert validate_text(text).ok, validate_text(text).issues


@pytest.mark.parametrize(
    "attr",
    [
        "retry: {max_attempts: 0}",
        "retry: {max_attempts: 3, backoff: random}",
        "timeout: 30",
        "timeout: 3 weeks",
        "on_error: ignore",
        "idempotency_key: 12",
        "compensate: {id: undo}",
    ],
)
def test_step_attributes_rejected(attr: str) -> None:
    text = with_steps(f"    - id: a\n      type: set@1\n      values: {{}}\n      {attr}\n")
    assert any(c.startswith("FLOW-SCHEMA-") for c in _codes(text))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("data_class: internal", "data_class: secret"),
        ("data_class: internal", "data_class: [internal]"),
        ("{mode: service, identity: svc-flow-demo}", "{mode: robot, identity: x}"),
        ("  data_class: internal\n", "  data_class: internal\n  timeout: forever\n"),
        ("  data_class: internal\n", "  data_class: internal\n  concurrency: {key: k, max: 0}\n"),
        (
            "  data_class: internal\n",
            "  data_class: internal\n  concurrency: {key: k, max: 1, on_conflict: drop}\n",
        ),
    ],
)
def test_workflow_attributes_rejected(minimal: str, old: str, new: str) -> None:
    """FA-04, schema part: data_class, run_as, concurrency, timeout."""
    assert old in minimal
    text = minimal.replace(old, new)
    assert any(c.startswith("FLOW-SCHEMA-") for c in _codes(text)), text


def test_a_workflow_shows_one_of_the_listed_symbols(minimal: str) -> None:
    named = minimal.replace("folder: demo}", "folder: demo, icon: mail}", 1)
    assert named != minimal
    assert validate_text(named).ok
    other = minimal.replace("folder: demo}", "folder: demo, icon: rocket}", 1)
    assert any(c.startswith("FLOW-SCHEMA-") for c in _codes(other)), other


def test_a_draft_may_have_no_step_yet_but_a_block_may_not_be_empty(minimal: str) -> None:
    start = minimal.index("  steps:")
    empty = minimal[:start] + "  steps: []\n"
    assert validate_text(empty).ok, _codes(empty)
    block = minimal[:start] + "  steps:\n    - {id: b, type: block@1, steps: []}\n"
    assert "FLOW-SCHEMA-RANGE" in _codes(block)


def test_workflow_attributes_accepted(minimal: str) -> None:
    text = minimal.replace(
        "spec:\n",
        "spec:\n  timeout: 7bd\n"
        '  concurrency: {key: "${trigger.id}", max: 1, on_conflict: queue}\n',
    )
    assert validate_text(text).ok


@pytest.mark.parametrize(
    "line",
    [
        "    - {id: a, type: set, values: {}}",
        "    - {id: a, type: set@v1, values: {}}",
        "    - {id: a, type: mail/send, input: {}}",
    ],
)
def test_type_needs_major_version(line: str) -> None:
    """AR-27."""
    assert "FLOW-STEP-UNKNOWN-TYPE" in _codes(with_steps(line + "\n"))


def test_unknown_builtin_type() -> None:
    assert _codes(with_steps("    - {id: a, type: code@1}\n")) == ["FLOW-STEP-UNKNOWN-TYPE"]


def test_unknown_field_is_named(minimal: str) -> None:
    report = validate_text(minimal.replace("values: {", "colour: red, values: {"))
    assert [(i.code, i.path) for i in report.issues] == [
        ("FLOW-SCHEMA-UNKNOWN-FIELD", "/spec/steps/0/colour")
    ]
    assert report.issues[0].line == 10


@pytest.mark.parametrize(
    ("old", "new", "code"),
    [
        ("apiVersion: flow.papaia/v1beta1", "apiVersion: flow.papaia/v1", "FLOW-SCHEMA-VALUE"),
        ("kind: Workflow", "kind: Job", "FLOW-SCHEMA-VALUE"),
        ("name: minimal", "name: Minimal_Name", "FLOW-SCHEMA-PATTERN"),
        ("{id: hello,", "{id: Hello World,", "FLOW-SCHEMA-PATTERN"),
        ("    - {id: start, type: manual@1}\n", "    start\n", "FLOW-SCHEMA-TYPE"),
        ("    - {id: start, type: manual@1}\n", "    []\n", "FLOW-SCHEMA-RANGE"),
    ],
)
def test_header_rules(minimal: str, old: str, new: str, code: str) -> None:
    assert old in minimal
    assert code in _codes(minimal.replace(old, new))


def test_missing_required(minimal: str) -> None:
    report = validate_text(minimal.replace("  data_class: internal\n", ""))
    assert [(i.code, i.path) for i in report.issues] == [
        ("FLOW-SCHEMA-REQUIRED", "/spec/data_class")
    ]


@pytest.mark.parametrize(
    ("folder", "ok"),
    [
        ("demo", True),
        ("finance/invoices", True),
        ("a/b/c/d", True),
        ("a/b/c/d/e", False),
        ("/finance", False),
        ("finance/", False),
        ("Finance", False),
        ("a//b", False),
    ],
)
def test_folder_is_a_path_of_depth_at_most_four(folder: str, ok: bool) -> None:
    """Part 3.3: folders form a tree of depth at most 4."""
    text = with_steps("    - {id: a, type: set@1, values: {}}\n").replace(
        "folder: demo", f"folder: {folder!r}"
    )
    assert validate_text(text).ok is ok


_END = "    - {id: a, type: set@1, values: {}}\n"


def _chat(examples: str) -> str:
    trigger = f"    - {{id: start, type: mcp@1, title: Order, examples: {examples}}}\n"
    return with_steps(_END, triggers=trigger)


def test_a_trigger_can_name_what_a_person_would_say() -> None:
    """FA-11: example phrases help a chat client find the workflow."""
    assert validate_text(_chat('["new order", "Bestellung auslösen"]')).ok
    assert validate_text(_chat("[]")).ok


@pytest.mark.parametrize(
    "examples",
    [
        '"new order"',  # not a list
        "[5]",
        '[""]',
        '["' + "x" * 81 + '"]',
        "[" + ", ".join(f'"p{i}"' for i in range(13)) + "]",
        '["twice", "twice"]',
    ],
)
def test_examples_are_a_short_list_of_short_phrases(examples: str) -> None:
    assert not validate_text(_chat(examples)).ok


def _notify(extra: str = "") -> str:
    lines = ["- id: tell", "  type: notify@1", "  to: {roles: [clerk]}", "  text: The offer waits."]
    lines += [f"  {line}" for line in extra.splitlines()]
    return with_steps("".join(f"    {line}\n" for line in lines))


@pytest.mark.parametrize(
    "to",
    ["{groups: [/sales/clerk]}", "{roles: [flow-reviewer]}", "{persons: [P-ben], groups: [clerk]}"],
)
def test_persons_groups_and_roles_are_three_kinds(to: str) -> None:
    """FL-16, FLO-30: an approval and a notice name persons, groups or roles
    (addendum to ADR 0077)."""
    lines = ["- id: tell", "  type: notify@1", f"  to: {to}", "  text: The offer waits."]
    assert _codes(with_steps("".join(f"    {line}\n" for line in lines))) == []


def test_an_empty_list_of_groups_is_refused() -> None:
    lines = ["- id: tell", "  type: notify@1", "  to: {groups: []}", "  text: The offer waits."]
    assert _codes(with_steps("".join(f"    {line}\n" for line in lines)))


def test_notify_takes_subject_urgency_and_the_undeliverable_rule() -> None:
    # FA-39, ADR 0113: additive and optional; a definition without them stays valid.
    assert _codes(_notify()) == []
    assert _codes(_notify("subject: Offer\nurgency: action\non_undeliverable: fail")) == []


@pytest.mark.parametrize(
    "line", ["urgency: loud", "on_undeliverable: ignore", f"subject: {'x' * 201}"]
)
def test_notify_refuses_unknown_urgency_rule_and_a_long_subject(line: str) -> None:
    assert _codes(_notify(line)) != []


def test_emit_names_a_literal_event_type_and_its_data() -> None:
    # ADR 0119: the type is a literal, so subscribers and the capability
    # list can be read from the definition.
    head = (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        "metadata: {name: t, folder: f}\nspec:\n  data_class: internal\n"
        "  run_as: {mode: service, identity: svc-flow-sa}\n"
        "  triggers: [{id: go, type: manual@1}]\n  steps:\n"
    )
    good = "    - {id: say, type: emit@1, event_type: order.placed, data: {no: 1}}\n"
    assert validate_text(head + good).issues == []
    for bad in (
        "    - {id: say, type: emit@1, data: {no: 1}}\n",
        "    - {id: say, type: emit@1, event_type: order.placed}\n",
        "    - {id: say, type: emit@1, event_type: '${trigger.data.t}', data: {}}\n",
    ):
        assert validate_text(head + bad).issues != [], bad


def test_the_console_offers_exactly_the_symbols_of_the_schema() -> None:
    """The console's list (apps/console/src/workflowIcons.ts) mirrors WORKFLOW_ICONS."""
    console = Path(__file__).parents[3] / "apps" / "console" / "src"
    source = (console / "workflowIcons.ts").read_text("utf-8")
    block = source.split("export const WORKFLOW_ICONS = [", 1)[1].split("] as const;", 1)[0]
    listed = [line.strip().strip(",").strip('"') for line in block.splitlines() if line.strip()]
    assert listed == list(WORKFLOW_ICONS)
    metadata = build_schema()["properties"]["metadata"]["properties"]
    assert metadata["icon"] == {"enum": list(WORKFLOW_ICONS)}
