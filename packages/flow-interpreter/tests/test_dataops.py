"""Operations of the data step (ADR 0186) without a walk."""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_interpreter.dataops import DataError, apply


def _key(expr: str, item: Any) -> Any:
    """A stand-in for the expression language: ``field`` reads a field,
    ``.`` the element itself, ``is:<v>`` compares with ``<v>``."""
    if expr == ".":
        return item
    if expr.startswith("is:"):
        return item.get("k") == expr[3:]
    return item.get(expr)


def _run(value: Any, *ops: dict[str, Any]) -> Any:
    return apply(value, list(ops), _key, lambda value: value)


def test_sort_is_stable_and_puts_missing_keys_last() -> None:
    rows = [{"n": 2, "i": 0}, {"i": 1}, {"n": 1, "i": 2}, {"n": 2, "i": 3}]
    assert [r["i"] for r in _run(rows, {"sort": {"by": "n"}})] == [2, 0, 3, 1]
    assert [r["i"] for r in _run(rows, {"sort": {"by": "n", "order": "desc"}})] == [0, 3, 2, 1]


def test_sort_refuses_mixed_keys() -> None:
    with pytest.raises(DataError, match="all be numbers"):
        _run([{"n": 1}, {"n": "a"}], {"sort": {"by": "n"}})
    with pytest.raises(DataError, match="all be numbers"):
        _run([{"n": True}, {"n": 1}], {"sort": {"by": "n"}})


def test_dedupe_keeps_the_first_and_tells_true_from_one() -> None:
    rows = [{"k": 1, "i": 0}, {"k": True, "i": 1}, {"k": 1, "i": 2}, {"k": {"a": 1}, "i": 3}]
    assert [r["i"] for r in _run(rows, {"dedupe": {"by": "k"}})] == [0, 1, 3]
    assert _run([1, 1, 2], {"dedupe": {}}) == [1, 2]


def test_group_keeps_first_appearance_order() -> None:
    rows = [{"t": "b"}, {"t": "a"}, {"t": "b"}]
    assert _run(rows, {"group": {"by": "t"}}) == [
        {"key": "b", "items": [rows[0], rows[2]]},
        {"key": "a", "items": [rows[1]]},
    ]


def test_split_limit_pick_and_filter() -> None:
    assert _run([1, 2, 3, 4, 5], {"split": {"size": 2}}) == [[1, 2], [3, 4], [5]]
    assert _run([1, 2, 3], {"limit": 2}) == [1, 2]
    assert _run([{"a": 1, "b": 2}], {"pick": ["a", "c"]}) == [{"a": 1}]
    assert _run([{"k": "x"}, {"k": "y"}], {"filter": "is:x"}) == [{"k": "x"}]


def test_filter_needs_yes_or_no() -> None:
    with pytest.raises(DataError, match="neither true nor false"):
        _run([{"k": 1}], {"filter": "k"})


def test_operations_need_a_list_and_name_the_failing_one() -> None:
    with pytest.raises(DataError) as failure:
        _run([[1]], {"limit": 1}, {"pick": ["a"]})
    assert failure.value.index == 1
    with pytest.raises(DataError, match="not a list"):
        _run({"a": 1}, {"limit": 1})


def test_join_is_bounded() -> None:
    many = [{"k": 1}] * 101
    with pytest.raises(DataError, match="pairs"):
        _run(many, {"join": {"with": many, "left": "k", "right": "k"}})


def test_compare_by_key() -> None:
    before = [{"id": 1, "v": 1}, {"id": 2, "v": 1}, {"id": 3, "v": 1}]
    after = [{"id": 2, "v": 2}, {"id": 3, "v": 1}, {"id": 4, "v": 1}]
    assert _run(before, {"compare": {"with": after, "by": "id"}}) == {
        "added": [after[2]],
        "removed": [before[0]],
        "changed": [{"before": before[1], "after": after[0]}],
        "same": [after[1]],
    }
