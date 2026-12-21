"""Comparison of two definitions by step (ADR 0190).

A step is matched by its id. It is added, removed, moved (other enclosing
blocks, or another place among the steps both versions have) or changed
(fields other than the nested step lists differ). A change of only the
title, description or layout (``ui``) is marked ``layout_only``: it leaves
the behaviour digest as it is (AR-66).
"""

from __future__ import annotations

from typing import Any

from papaia_flow_definition.walk import NESTED_STEP_LISTS, StepRef, iter_steps

# Fields of a step outside its behaviour (AR-66).
_LAYOUT = frozenset({"title", "description", "ui"})
_NESTED = frozenset(spec[0] for spec in NESTED_STEP_LISTS if len(spec) == 1)
_NESTED_IN_ITEMS = frozenset(spec[0] for spec in NESTED_STEP_LISTS if len(spec) > 1)


def _own(step: dict[str, Any]) -> dict[str, Any]:
    """The fields of a step without the steps nested in it."""
    out: dict[str, Any] = {}
    for key, value in step.items():
        if key in _NESTED:
            continue
        out[key] = (
            [
                {k: v for k, v in item.items() if k != "steps"} if isinstance(item, dict) else item
                for item in value
            ]
            if key in _NESTED_IN_ITEMS and isinstance(value, list)
            else value
        )
    return out


def _place(ref: StepRef) -> tuple[str, ...]:
    return tuple(a.id for a in ref.ancestors)


def _longest_rising(ids: list[str], rank: dict[str, int]) -> set[str]:
    """The most steps that kept their order: a longest rising run of their
    old places. Only the others count as moved, so moving one step does not
    mark the steps it passed."""
    best: list[list[str]] = []
    for sid in ids:
        longest: list[str] = []
        for chain in best:
            if rank[chain[-1]] < rank[sid] and len(chain) > len(longest):
                longest = chain
        best.append([*longest, sid])
    kept: list[str] = max(best, key=len) if best else []
    return set(kept)


def step_changes(old: Any, new: Any) -> list[dict[str, Any]]:
    """What changed from ``old`` to ``new`` by step, in the order of ``new``
    with removed steps at the end."""
    before = {ref.id: ref for ref in iter_steps(old) if ref.id}
    after = {ref.id: ref for ref in iter_steps(new) if ref.id}
    rank = {sid: n for n, sid in enumerate(i for i in before if i in after)}
    stayed = _longest_rising([i for i in after if i in before], rank)
    out: list[dict[str, Any]] = []
    for sid, ref in after.items():
        if sid not in before:
            out.append({"step": sid, "type": ref.type, "change": "added"})
            continue
        was = before[sid]
        old_own, new_own = _own(was.step), _own(ref.step)
        fields = sorted(k for k in set(old_own) | set(new_own) if old_own.get(k) != new_own.get(k))
        if fields:
            out.append(
                {
                    "step": sid,
                    "type": ref.type,
                    "change": "changed",
                    "fields": fields,
                    "layout_only": set(fields) <= _LAYOUT,
                }
            )
        elif _place(was) != _place(ref) or sid not in stayed:
            out.append({"step": sid, "type": ref.type, "change": "moved"})
    out.extend(
        {"step": sid, "type": ref.type, "change": "removed"}
        for sid, ref in before.items()
        if sid not in after
    )
    return out
