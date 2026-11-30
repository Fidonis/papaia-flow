"""Capability diff between two deployments, including the lock file (FA-17)."""

from __future__ import annotations

import json
from typing import Any

from papaia_flow_release.lock import LockFile, LockResult


def _component(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "changed": {
            key: {"old": old[key], "new": new[key]}
            for key in sorted(set(old) & set(new))
            if old[key] != new[key]
        },
    }


def diff(old: LockResult, new: LockResult) -> dict[str, Any]:
    """Machine-readable difference; ``changed_components`` lists what changed."""
    empty = LockFile("", "", "")
    old_lock = old.lock or empty
    new_lock = new.lock or empty
    lock = {
        name: _component(getattr(old_lock, name), getattr(new_lock, name))
        for name in LockFile.COMPONENTS
    }
    changed = [name for name, part in lock.items() if any(part.values())]
    if old.definition_digest != new.definition_digest:
        changed.insert(0, "definition")
    return {
        "definition_digest": (
            {"old": old.definition_digest, "new": new.definition_digest}
            if old.definition_digest != new.definition_digest
            else None
        ),
        "deployment_digest": (
            {"old": old.deployment_digest, "new": new.deployment_digest}
            if old.deployment_digest != new.deployment_digest
            else None
        ),
        "capabilities": {
            "added": sorted(set(new.capabilities) - set(old.capabilities)),
            "removed": sorted(set(old.capabilities) - set(new.capabilities)),
        },
        "lock": lock,
        "changed_components": changed,
    }


def to_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
