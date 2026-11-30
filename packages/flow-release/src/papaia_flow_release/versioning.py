"""Human versions of a workflow (ADR 0114).

A workflow version is ``major.minor``. The server assigns it when a
definition digest becomes active for the first time; it never takes a number
from the caller. :func:`assess` compares the definition that was active
before with the new one and says which part moves:

* ``major`` when something others rely on is taken away or the workflow may
  do more than before: a trigger is removed, the input schema of a trigger
  is narrowed, the set of signal names or of end outcomes changes,
  ``run_as`` changes, the capability list gains an entry, or a declared
  setting is removed, changes its type or allows fewer values (the values an
  installation stored for it may no longer fit and would fall back to the
  default without a word);
* ``minor`` otherwise.

It also tells the change in words (steps, triggers and settings added,
removed or changed, connections newly needed, capabilities, the failure
handler), which becomes the generated changelog entry of the version.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.walk import NESTED_STEP_LISTS, iter_steps, iter_triggers

Version = tuple[int, int]

NOTE_MAX_CHARS = 200
CHANGES_MAX = 200
_VERSION = re.compile(r"^([1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})$")
_LABEL = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
# Schema members that describe and never restrict.
_ANNOTATIONS = frozenset({"title", "description", "examples", "default", "$comment"})


class VersionError(ValueError):
    """A version, change note or label that is not well formed."""


def parse(text: Any) -> Version:
    match = _VERSION.match(text) if isinstance(text, str) else None
    if match is None:
        raise VersionError("a version is major.minor, e.g. 1.0")
    return int(match[1]), int(match[2])


def text_of(version: Version) -> str:
    return f"{version[0]}.{version[1]}"


def following(highest: Version | None, bump: str) -> Version:
    """The next version after ``highest``, the highest one of the workflow."""
    if highest is None:
        return (1, 0)
    if bump == "major":
        return (highest[0] + 1, 0)
    return (highest[0], highest[1] + 1)


def clean_note(value: Any) -> str:
    """The change note: one line of at most :data:`NOTE_MAX_CHARS` characters."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise VersionError("change_note must be a text")
    note = value.strip()
    if len(note) > NOTE_MAX_CHARS or any(ord(c) < 32 for c in note):  # noqa: PLR2004 - control
        raise VersionError(f"change_note is one line of at most {NOTE_MAX_CHARS} characters")
    return note


def clean_label(value: Any) -> str:
    """A movable label of a version: a short lower-case name, never a number."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or not _LABEL.match(value):
        raise VersionError("label is a lower-case name of at most 32 characters")
    return value


@dataclass(frozen=True)
class Assessment:
    bump: str  # first | major | minor
    reasons: tuple[str, ...]
    changes: tuple[str, ...]


def _outline(step: dict[str, Any]) -> dict[str, Any]:
    """A step without the content of its nested steps: a change inside a
    block names the inner step, not every block around it."""
    out = copy.deepcopy(step)

    def cut(node: Any, spec: tuple[str, ...]) -> None:
        head, rest = spec[0], spec[1:]
        if head == "*":
            for item in node if isinstance(node, list) else []:
                cut(item, rest)
        elif isinstance(node, dict) and head in node:
            if rest:
                cut(node[head], rest)
            elif isinstance(node[head], list):
                node[head] = [s.get("id") for s in node[head] if isinstance(s, dict)]

    for spec in NESTED_STEP_LISTS:
        cut(out, spec)
    return out


def _steps(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {ref.id: _outline(ref.step) for ref in iter_steps(data)}


def _triggers(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(t.get("id")): t for t, _ in iter_triggers(data)}


def _restricts(schema: Any) -> bool:
    return isinstance(schema, dict) and bool(set(schema) - _ANNOTATIONS - {"type"})


def _plain(schema: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in schema.items() if k not in _ANNOTATIONS}


def _properties_kept(before: Any, after: Any) -> bool:
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    return all(name in after and _same_or_wider(before[name], after[name]) for name in before)


def _same_or_wider(old: Any, new: Any) -> bool:
    """Whether every input the old schema accepted is still accepted. Only
    two widenings are recognised: the schema is dropped, or optional
    properties are added; any other difference counts as narrowing."""
    if new is None or old == new:
        return True
    if old is None:
        return not _restricts(new)
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    old, new = _plain(old), _plain(new)
    kept = True
    for key in set(old) | set(new):
        if key == "required":
            kept = kept and set(new.get(key) or []) <= set(old.get(key) or [])
        elif key == "properties":
            kept = kept and _properties_kept(old.get(key) or {}, new.get(key) or {})
        else:
            kept = kept and old.get(key) == new.get(key)
    return kept


def _signals(data: dict[str, Any]) -> set[str]:
    names = {
        str(t["signal"].get("name"))
        for t, _ in iter_triggers(data)
        if isinstance(t.get("signal"), dict)
    }
    for ref in iter_steps(data):
        if ref.type != "wait_signal@1":
            continue
        # One ``signal`` or a choice of ``signals`` (ADR 0116).
        chosen = ref.step.get("signals")
        one = ref.step.get("signal")
        names |= {str(n) for n in (chosen if isinstance(chosen, list) else [])}
        names |= {str(one)} if one is not None else set()
    return names


def _setting_reasons(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """Settings whose stored values may no longer fit: removed, of another
    type, or with fewer allowed values. Default and titles restrict nothing."""
    before, after = setting_rules.declared(old), setting_rules.declared(new)
    reasons = []
    for name in sorted(before):
        was, now = before[name], after.get(name)
        if now is None:
            reasons.append(f"setting_removed:{name}")
            continue
        allowed, still = was.get("enum"), now.get("enum")
        fewer = isinstance(still, list) and (
            not isinstance(allowed, list) or any(a not in still for a in allowed)
        )
        if was.get("type") != now.get("type") or fewer:
            reasons.append(f"setting_narrowed:{name}")
    return reasons


def _handler_change(old_spec: dict[str, Any], new_spec: dict[str, Any]) -> list[str]:
    before, after = old_spec.get("on_failure"), new_spec.get("on_failure")
    if before == after:
        return []
    if not isinstance(after, dict):
        return ["failure handler removed"]
    if not isinstance(before, dict) or before.get("workflow") != after.get("workflow"):
        return [f"failure handler is now '{after.get('workflow')}'"]
    return ["failure handler changed"]


def _outcomes(data: dict[str, Any]) -> set[str]:
    return {str(r.step.get("outcome")) for r in iter_steps(data) if r.type.startswith("end@")}


def connections(data: dict[str, Any]) -> list[str]:
    """Names of the connections a definition uses, sorted."""
    nodes = [t for t, _ in iter_triggers(data)] + [r.step for r in iter_steps(data)]
    return sorted({str(n["connection"]) for n in nodes if isinstance(n.get("connection"), str)})


def _named(kind: str, old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    out = [f"{kind} '{name}' added" for name in new if name not in old]
    out += [f"{kind} '{name}' removed" for name in old if name not in new]
    out += [f"{kind} '{name}' changed" for name in new if name in old and old[name] != new[name]]
    return out


def assess(
    old: dict[str, Any] | None,
    new: dict[str, Any],
    old_capabilities: Iterable[str],
    new_capabilities: Iterable[str],
) -> Assessment:
    """Bump, its reasons and the change in words from ``old`` (the definition
    that was active before, None for the first version) to ``new``."""
    if old is None:
        return Assessment("first", (), ())
    reasons: list[str] = []
    old_triggers, new_triggers = _triggers(old), _triggers(new)
    for name, trigger in old_triggers.items():
        now = new_triggers.get(name)
        if now is None or now.get("type") != trigger.get("type"):
            reasons.append(f"trigger_removed:{name}")
        elif not _same_or_wider(trigger.get("input_schema"), now.get("input_schema")):
            reasons.append(f"trigger_input_narrowed:{name}")
    if _signals(old) != _signals(new):
        reasons.append("signals_changed")
    if _outcomes(old) != _outcomes(new):
        reasons.append("outcomes_changed")
    old_spec, new_spec = old.get("spec") or {}, new.get("spec") or {}
    if old_spec.get("run_as") != new_spec.get("run_as"):
        reasons.append("run_as_changed")
    before, after = set(old_capabilities), set(new_capabilities)
    if after - before:
        reasons.append("capabilities_widened")
    reasons += _setting_reasons(old, new)
    changes = _named("trigger", old_triggers, new_triggers)
    changes += _named("step", _steps(old), _steps(new))
    changes += _named("setting", setting_rules.declared(old), setting_rules.declared(new))
    known = set(connections(old))
    changes += [f"connection '{c}' is needed" for c in connections(new) if c not in known]
    changes += [f"capability '{c}' added" for c in sorted(after - before)]
    changes += [f"capability '{c}' removed" for c in sorted(before - after)]
    if old_spec.get("data_class") != new_spec.get("data_class"):
        changes.append(f"data class is now '{new_spec.get('data_class')}'")
    if old_spec.get("run_as") != new_spec.get("run_as"):
        changes.append("run identity changed")
    changes += _handler_change(old_spec, new_spec)
    return Assessment("major" if reasons else "minor", tuple(reasons), tuple(changes[:CHANGES_MAX]))
