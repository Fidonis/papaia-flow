"""AR-10 definition digest and AR-66 behaviour digest."""

from __future__ import annotations

import re

import pytest

from definition_cases import read
from papaia_flow_definition.digest import behaviour_digest, canonical_json, definition_digest
from papaia_flow_definition.strict_yaml import load

R3 = read("valid/r3-schedule-digest.yaml")
X1 = read("valid/x1-machine-signal.yaml")
R1 = read("r1-inbox-reply.yaml")


def _defn(text: str) -> str:
    return definition_digest(load(text).data)


def _beh(text: str) -> str:
    return behaviour_digest(load(text).data)


def test_digest_format() -> None:
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", _defn(R3))


def test_canonical_json_is_sorted_compact_utf8() -> None:
    assert canonical_json({"b": [1, 2.5], "a": "ä"}) == '{"a":"ä","b":[1,2.5]}'.encode()


def test_key_order_comments_and_whitespace_do_not_change_the_digest() -> None:
    a = "kind: Workflow   # trailing\nmetadata:\n  folder: x\n  name: y\n"
    b = "# header\nmetadata: {name: y,   folder: x}\n\n\nkind: 'Workflow'\n"
    assert _defn(a) == _defn(b)
    assert _beh(a) == _beh(b)


def test_value_change_changes_the_digest() -> None:
    assert _defn("a: 1\n") != _defn("a: 2\n")
    assert _defn("a: '1'\n") != _defn("a: 1\n")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('  title: "Weekly digest of open tickets"', '  title: "Weekly ticket digest"'),
        ("      title: Summarise", "      title: Summarise tickets"),
        ("# R3: weekly digest", "# R3: the weekly digest"),
        ("      title: Summarise", "      title: Summarise\n      ui: {x: 10, y: 20}"),
        ("      title: Summarise", "      title: Summarise\n      description: Short text"),
        ("  folder: operations", "  folder: operations\n  labels: {team: ops}"),
        ("  folder: operations", "  folder: operations\n  icon: calendar"),
    ],
)
def test_non_behavioural_change_keeps_behaviour_digest(old: str, new: str) -> None:
    assert old in R3
    changed = R3.replace(old, new, 1)
    assert _beh(changed) == _beh(R3)


@pytest.mark.parametrize(
    ("text", "old", "new"),
    [
        (R3, "five bullet points", "three bullet points"),
        (R3, "> 0}", "> 1}"),
        (R3, "WHERE state = 'open'", "WHERE state <> 'closed'"),
        (R3, "groups: [operations-lead]", "groups: [operations-team]"),
        (R3, '"0 7 * * 1"', '"0 8 * * 1"'),
        (
            X1,
            "- \"${timestamp(input.raised_at) > now - duration('1h')}\"",
            "- \"${timestamp(input.raised_at) > now - duration('2h')}\"",
        ),
        (R1, "groups: [sales-clerk]", "groups: [sales-team]"),
    ],
)
def test_behavioural_change_changes_behaviour_digest(text: str, old: str, new: str) -> None:
    assert old in text
    changed = text.replace(old, new, 1)
    assert _beh(changed) != _beh(text)
    assert _defn(changed) != _defn(text)


def test_title_in_definition_digest_but_not_in_behaviour_digest() -> None:
    changed = R3.replace("title: Summarise", "title: Other")
    assert _defn(changed) != _defn(R3)
    assert _beh(changed) == _beh(R3)


def test_title_inside_input_is_behaviour() -> None:
    base = "spec:\n  steps:\n    - {id: a, type: x/y@1, input: {title: one}}\n"
    assert _beh(base) != _beh(base.replace("title: one", "title: two"))


def test_nested_steps_titles_are_non_behavioural() -> None:
    base = (
        "spec:\n  steps:\n    - id: t\n      type: try@1\n      steps:\n"
        "        - {id: a, type: set@1, values: {}, title: one}\n"
        "      catch:\n        - {id: b, type: set@1, values: {}, title: one}\n"
    )
    assert _beh(base) == _beh(base.replace("title: one", "title: two"))


def test_editor_notes_are_non_behavioural_but_the_order_is_behaviour() -> None:
    # The console editor keeps notes in spec.ui.notes and changes the flow only
    # through the order of the step lists (ADR 0154).
    base = (
        "spec:\n  steps:\n"
        "    - {id: a, type: set@1, values: {}}\n"
        "    - {id: b, type: acme/mail-send@1, input: {}}\n"
    )
    noted = base + "  ui:\n    notes: {a: Vertretung beachten, b: an alle}\n"
    swapped = (
        "spec:\n  steps:\n"
        "    - {id: b, type: acme/mail-send@1, input: {}}\n"
        "    - {id: a, type: set@1, values: {}}\n"
        "  ui:\n    notes: {a: Vertretung beachten, b: an alle}\n"
    )
    assert _beh(noted) == _beh(base)
    assert _defn(noted) != _defn(base)
    assert _beh(swapped) != _beh(noted)
