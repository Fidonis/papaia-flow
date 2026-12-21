"""Operations of the ``data`` step (ADR 0186) on lists of values.

Pure functions: the walk hands in ``key``, which evaluates an expression of
the definition with ``item`` bound to one element, so this module knows no
scope and no checkpoint. Every operation is deterministic: a stable sort,
``dedupe`` keeps the first element of a key, ``group`` keeps the order in
which keys first appear. Keys compare by their canonical JSON text, so
``true`` and ``1`` are different keys and objects can be keys.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from papaia_flow_definition.schema import DATA_ITEMS_MAX

# Largest output of a data step as canonical JSON.
DATA_OUTPUT_MAX_BYTES = 1024 * 1024

Key = Callable[[str, Any], Any]


class DataError(Exception):
    """An operation met data it cannot work on; ``detail`` says why."""

    def __init__(self, index: int, detail: str) -> None:
        super().__init__(detail)
        self.index = index
        self.detail = detail


def apply(
    value: Any, ops: Sequence[Mapping[str, Any]], key: Key, other: Callable[[Any], Any]
) -> Any:
    """``value`` after the operations in order. ``other`` renders the
    ``with`` value of ``join`` and ``compare``, which reads no element."""
    current = value
    for index, op in enumerate(ops):
        name, spec = next(iter(op.items()))
        current = _one(index, name, spec, current, key=key, other=other)
    if len(_canonical(current)) > DATA_OUTPUT_MAX_BYTES:
        raise DataError(len(ops) - 1, f"the output is larger than {DATA_OUTPUT_MAX_BYTES} bytes")
    return current


def _one(  # noqa: PLR0911 - one branch per operation
    index: int, name: str, spec: Any, value: Any, *, key: Key, other: Callable[[Any], Any]
) -> Any:
    items = _list(index, value, "the input")
    if name == "filter":
        return [item for item in items if _yes(index, key(spec, item))]
    if name == "sort":
        return _sort(index, items, spec, key)
    if name == "limit":
        return items[: int(spec)]
    if name == "dedupe":
        seen: set[str] = set()
        out = []
        for item in items:
            mark = _canonical(key(spec["by"], item) if "by" in spec else item)
            if mark not in seen:
                seen.add(mark)
                out.append(item)
        return out
    if name == "group":
        groups: dict[str, dict[str, Any]] = {}
        for item in items:
            found = key(spec["by"], item)
            groups.setdefault(_canonical(found), {"key": found, "items": []})["items"].append(item)
        return list(groups.values())
    if name == "split":
        size = int(spec["size"])
        return [items[start : start + size] for start in range(0, len(items), size)]
    if name == "pick":
        return [_pick(index, item, spec) for item in items]
    if name == "join":
        return _join(index, items, spec, key, other)
    if name == "compare":
        return _compare(index, items, spec, key, other)
    raise DataError(index, f"unknown operation {name!r}")


def _list(index: int, value: Any, what: str) -> list[Any]:
    if not isinstance(value, list):
        raise DataError(index, f"{what} is not a list")
    if len(value) > DATA_ITEMS_MAX:
        raise DataError(index, f"{what} has more than {DATA_ITEMS_MAX} elements")
    return value


def _yes(index: int, value: Any) -> bool:
    if not isinstance(value, bool):
        raise DataError(index, "filter gives neither true nor false")
    return value


def _sort(index: int, items: list[Any], spec: Mapping[str, Any], key: Key) -> list[Any]:
    keyed = [(key(spec["by"], item), item) for item in items]
    present = [k for k, _ in keyed if k is not None]
    kinds = {_kind(k) for k in present}
    if len(kinds) > 1 or None in kinds:
        raise DataError(index, "sort keys must all be numbers, all texts or all yes/no")
    descending = spec.get("order") == "desc"
    # Elements without a key go last in either order. The sort is stable;
    # ``reverse`` keeps elements of equal keys in their order too.
    with_key = sorted(
        (p for p in keyed if p[0] is not None), key=lambda p: p[0], reverse=descending
    )
    return [item for _, item in with_key] + [item for k, item in keyed if k is None]


def _kind(value: Any) -> str | None:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "text"
    return None


def _pick(index: int, item: Any, fields: Sequence[str]) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise DataError(index, "pick needs objects")
    return {name: item[name] for name in fields if name in item}


def _join(
    index: int, items: list[Any], spec: Mapping[str, Any], key: Key, other: Callable[[Any], Any]
) -> list[dict[str, Any]]:
    """Pairs ``{left, right}`` of equal keys; ``mode: left`` keeps a left
    element without a partner with ``right: null``. A hash join: the
    work grows with the sum of both lists, not their product."""
    right = _list(index, other(spec["with"]), "with")
    table: dict[str, list[Any]] = {}
    for element in right:
        table.setdefault(_canonical(key(spec["right"], element)), []).append(element)
    keep = spec.get("mode", "inner") == "left"
    out: list[dict[str, Any]] = []
    for element in items:
        partners = table.get(_canonical(key(spec["left"], element)), [])
        out.extend({"left": element, "right": partner} for partner in partners)
        if keep and not partners:
            out.append({"left": element, "right": None})
        if len(out) > DATA_ITEMS_MAX:
            raise DataError(index, f"the join gives more than {DATA_ITEMS_MAX} pairs")
    return out


def _compare(
    index: int, items: list[Any], spec: Mapping[str, Any], key: Key, other: Callable[[Any], Any]
) -> dict[str, list[Any]]:
    """What changed from ``input`` (before) to ``with`` (after), by key."""
    after = _list(index, other(spec["with"]), "with")
    before_by = _keyed(items, spec["by"], key)
    after_by = _keyed(after, spec["by"], key)
    out: dict[str, list[Any]] = {"added": [], "removed": [], "changed": [], "same": []}
    for mark, element in after_by.items():
        if mark not in before_by:
            out["added"].append(element)
        elif _canonical(before_by[mark]) == _canonical(element):
            out["same"].append(element)
        else:
            out["changed"].append({"before": before_by[mark], "after": element})
    out["removed"] = [element for mark, element in before_by.items() if mark not in after_by]
    return out


def _keyed(items: list[Any], expr: str, key: Key) -> dict[str, Any]:
    """Elements by canonical key; the first element of a key wins."""
    out: dict[str, Any] = {}
    for element in items:
        out.setdefault(_canonical(key(expr, element)), element)
    return out


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
