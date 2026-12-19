"""Comparison of two definitions by step (ADR 0190)."""

from __future__ import annotations

from typing import Any

from papaia_flow_definition.compare import step_changes


def _wf(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"spec": {"steps": list(steps)}}


def _s(sid: str, **fields: Any) -> dict[str, Any]:
    return {"id": sid, "type": "set@1", "values": {}, **fields}


def test_added_removed_changed_and_layout_only() -> None:
    old = _wf(_s("a"), _s("b", values={"x": 1}), _s("c", title="Alt"), _s("gone"))
    new = _wf(_s("a"), _s("b", values={"x": 2}), _s("c", title="Neu"), _s("fresh"))
    assert step_changes(old, new) == [
        {
            "step": "b",
            "type": "set@1",
            "change": "changed",
            "fields": ["values"],
            "layout_only": False,
        },
        {
            "step": "c",
            "type": "set@1",
            "change": "changed",
            "fields": ["title"],
            "layout_only": True,
        },
        {"step": "fresh", "type": "set@1", "change": "added"},
        {"step": "gone", "type": "set@1", "change": "removed"},
    ]


def test_moving_one_step_marks_only_that_step() -> None:
    old = _wf(_s("a"), _s("b"), _s("c"), _s("d"))
    new = _wf(_s("b"), _s("c"), _s("d"), _s("a"))
    assert step_changes(old, new) == [{"step": "a", "type": "set@1", "change": "moved"}]


def test_a_step_into_a_block_is_moved_and_the_block_is_not_changed() -> None:
    block = {"id": "blk", "type": "block@1", "steps": [_s("x")]}
    old = _wf(_s("a"), block)
    new = _wf({**block, "steps": [_s("x"), _s("a")]})
    assert step_changes(old, new) == [{"step": "a", "type": "set@1", "change": "moved"}]


def test_the_same_definition_has_no_changes() -> None:
    same = _wf(
        _s("a"),
        {"id": "sw", "type": "switch@1", "cases": [{"when": "${true}", "steps": [_s("b")]}]},
    )
    assert step_changes(same, same) == []
