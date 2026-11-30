"""Traversal of the block structure (AR-11): where steps and triggers live."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

# Places inside a step that hold nested step lists. "*" iterates a list.
NESTED_STEP_LISTS: tuple[tuple[str, ...], ...] = (
    ("steps",),
    ("cases", "*", "steps"),
    ("default",),
    ("catch",),
    ("finally",),
    ("branches", "*", "steps"),
    ("compensate",),
)


@dataclass(frozen=True)
class StepRef:
    """A step with its JSON Pointer, document order and ancestors."""

    step: dict[str, Any]
    pointer: str
    order: int
    ancestors: tuple[StepRef, ...]
    compensation_of: StepRef | None

    @property
    def id(self) -> str:
        return str(self.step.get("id", ""))

    @property
    def type(self) -> str:
        return str(self.step.get("type", ""))


def _lists(step: dict[str, Any], pointer: str) -> Iterator[tuple[list[Any], str, bool]]:
    for spec in NESTED_STEP_LISTS:
        yield from _resolve(step, pointer, spec, spec == ("compensate",))


def _resolve(
    node: Any, pointer: str, spec: tuple[str, ...], compensation: bool
) -> Iterator[tuple[list[Any], str, bool]]:
    if not spec:
        if isinstance(node, list):
            yield node, pointer, compensation
        return
    head, rest = spec[0], spec[1:]
    if head == "*":
        if isinstance(node, list):
            for index, item in enumerate(node):
                yield from _resolve(item, f"{pointer}/{index}", rest, compensation)
        return
    if isinstance(node, dict) and head in node:
        yield from _resolve(node[head], f"{pointer}/{head}", rest, compensation)


def iter_steps(data: Any) -> list[StepRef]:
    """All steps in document order (pre-order), including nested and compensation steps."""
    out: list[StepRef] = []
    spec = data.get("spec") if isinstance(data, dict) else None
    steps = spec.get("steps") if isinstance(spec, dict) else None
    if not isinstance(steps, list):
        return out

    def visit(
        items: list[Any], pointer: str, ancestors: tuple[StepRef, ...], comp_of: StepRef | None
    ) -> None:
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            ref = StepRef(item, f"{pointer}/{index}", len(out), ancestors, comp_of)
            out.append(ref)
            for nested, nested_pointer, is_comp in _lists(item, ref.pointer):
                visit(nested, nested_pointer, (*ancestors, ref), ref if is_comp else comp_of)

    visit(steps, "/spec/steps", (), None)
    return out


def nested_ids(step: dict[str, Any]) -> frozenset[str]:
    """Ids of all steps nested in ``step`` at any depth (not its own)."""
    out: set[str] = set()

    def visit(items: list[Any]) -> None:
        for item in items:
            if isinstance(item, dict):
                out.add(str(item.get("id", "")))
                for nested, _, _ in _lists(item, ""):
                    visit(nested)

    for nested, _, _ in _lists(step, ""):
        visit(nested)
    return frozenset(out)


def iter_triggers(data: Any) -> list[tuple[dict[str, Any], str]]:
    spec = data.get("spec") if isinstance(data, dict) else None
    triggers = spec.get("triggers") if isinstance(spec, dict) else None
    if not isinstance(triggers, list):
        return []
    return [(t, f"/spec/triggers/{i}") for i, t in enumerate(triggers) if isinstance(t, dict)]
