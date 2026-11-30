"""AR-10: strict parser without anchors, aliases, duplicate keys; YAML 1.2 core scalars."""

from __future__ import annotations

import pytest

from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import dump, load


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("a: &x 1\nb: 2\n", "FLOW-YAML-ANCHOR"),
        ("a: &x 1\nb: *x\n", "FLOW-YAML-ANCHOR"),
        ("a: 1\nb: *x\n", "FLOW-YAML-ANCHOR"),
        ("a: 1\na: 2\n", "FLOW-YAML-DUPLICATE-KEY"),
        ("a:\n  b: 1\n  b: 1\n", "FLOW-YAML-DUPLICATE-KEY"),
        ("a: !!str 1\n", "FLOW-YAML-TAG"),
        ("a: !custom x\n", "FLOW-YAML-TAG"),
        ("base: {x: 1}\nc:\n  <<: {y: 2}\n", "FLOW-YAML-MERGE-KEY"),
        ("a: 1\n---\nb: 2\n", "FLOW-YAML-MULTI-DOCUMENT"),
        ("", "FLOW-YAML-EMPTY"),
        ("1: a\n", "FLOW-YAML-KEY-TYPE"),
        ("[1, 2]\n", "FLOW-YAML-ROOT"),
        ("a: .nan\n", "FLOW-YAML-FLOAT"),
        ("a: -.inf\n", "FLOW-YAML-FLOAT"),
        ("a: [1, 2\n", "FLOW-YAML-SYNTAX"),
    ],
)
def test_rejected(text: str, code: str) -> None:
    with pytest.raises(DefinitionError) as info:
        load(text)
    assert info.value.issue.code == code
    assert info.value.issue.line >= 1


def test_alias_is_reported_even_without_anchor_use() -> None:
    with pytest.raises(DefinitionError) as info:
        load("a: &x [1]\nb: *x\n")
    assert info.value.issue.code == "FLOW-YAML-ANCHOR"
    assert info.value.issue.line == 1


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("a: yes\n", "yes"),
        ("a: on\n", "on"),
        ("a: no\n", "no"),
        ("a: 2026-11-16\n", "2026-11-16"),
        ("a: true\n", True),
        ("a: False\n", False),
        ("a: ~\n", None),
        ("a:\n", None),
        ("a: 017\n", 17),
        ("a: 0o17\n", 15),
        ("a: 0x1f\n", 31),
        ("a: -3\n", -3),
        ("a: 1.5e3\n", 1500.0),
        ("a: '1'\n", "1"),
        ("a: 1_000\n", "1_000"),
        ("a: 0b101\n", "0b101"),
    ],
)
def test_core_scalars(text: str, value: object) -> None:
    assert load(text).data == {"a": value}


def test_positions_point_at_keys_and_items() -> None:
    doc = load("a:\n  b: 1\n  c:\n    - x\n    - {d: 2}\n")
    assert doc.position("/a/b") == (2, 3)
    assert doc.position("/a/c/1") == (5, 7)
    assert doc.position("/a/c/1/d") == (5, 8)
    assert doc.position("/missing/deeper") == (1, 1)
    assert doc.position("/a/c/1/unknown") == (5, 7)


def test_pointer_escaping() -> None:
    doc = load("'a/b': {'c~d': 1}\n")
    assert doc.position("/a~1b/c~0d") == (1, 9)


# Strings that YAML 1.1 or the 1.2 core schema read as something else when
# they are written plain; dump quotes them so load reads them back as text.
AMBIGUOUS_STRINGS = [
    "no",
    "NO",
    "yes",
    "Yes",
    "on",
    "off",
    "y",
    "n",
    "true",
    "False",
    "null",
    "~",
    "",
    "1_000",
    "0o17",
    "0x1f",
    "017",
    "1:20",
    "2026-11-24",
    "1e3",
    ".5",
    ".inf",
    ".nan",
    "-",
    "#x",
    "a: b",
    "- a",
    "${trigger.id}",
    "Grüße",
    "line\nbreak",
]


def test_dump_writes_data_that_load_reads_back_unchanged() -> None:
    data = {
        "strings": AMBIGUOUS_STRINGS,
        "numbers": [0, -7, 15, 1000, 1.5, -0.25, 1e-05, 1e20],
        "flags": [True, False, None],
        "nested": {"empty_map": {}, "empty_list": [], "order": {"b": 1, "a": 2}},
    }
    text = dump(data)
    assert load(text).data == data
    assert list(load(text).data["nested"]["order"]) == ["b", "a"]


def test_dump_refuses_what_a_definition_cannot_hold() -> None:
    with pytest.raises(ValueError, match="JSON"):
        dump({"x": float("inf")})
    with pytest.raises(ValueError, match="JSON"):
        dump({"x": {1, 2}})
