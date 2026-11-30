"""Drift of a deployed lock file against the current registry and environment
(AR-45, SE-96).

Drift: a used capability whose hash changed or that is no longer registered,
a connection bound to another contract or no longer bound, a governed
variable with another value. A maintenance release of a provider (new image,
same capability hash) is no drift (F6 a). On drift no new runs start and open
runs pause before an affected step.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from papaia_flow_release.environment import Environment
from papaia_flow_release.evaluation import llm_steps
from papaia_flow_release.lock import LockFile
from papaia_flow_release.registry import Registry, capability_hash


@dataclass(frozen=True)
class DriftEntry:
    component: str
    key: str
    reason: str
    steps: tuple[str, ...]


@dataclass(frozen=True)
class DriftReport:
    entries: list[DriftEntry] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.entries

    @property
    def blocks_new_runs(self) -> bool:
        return not self.ok

    @property
    def affected_steps(self) -> list[str]:
        return sorted({step for entry in self.entries for step in entry.steps})


def detect(lock: LockFile, registry: Registry, env: Environment) -> DriftReport:
    entries: list[DriftEntry] = []
    for type_name, entry in sorted(lock.capabilities.items()):
        steps = tuple(entry.get("used_by", ()))
        current = registry.get(type_name)
        if current is None:
            entries.append(
                DriftEntry("capabilities", type_name, "capability no longer registered", steps)
            )
        elif capability_hash(current) != entry["hash"]:
            entries.append(DriftEntry("capabilities", type_name, "capability hash changed", steps))
    for name, entry in sorted(lock.connections.items()):
        steps = tuple(entry.get("used_by", ()))
        binding = env.connections.get(name)
        if binding is None:
            entries.append(DriftEntry("connections", name, "connection no longer bound", steps))
        elif binding.contract != entry["contract"]:
            entries.append(DriftEntry("connections", name, "connection contract changed", steps))
    for name, entry in sorted(lock.governed.items()):
        if name not in env.values or env.values[name] != entry["value"]:
            entries.append(
                DriftEntry(
                    "governed", name, "governed value changed", tuple(entry.get("used_by", ()))
                )
            )
    for name, entry in sorted(lock.values.items()):
        if name not in env.values or env.values[name] != entry["value"]:
            entries.append(
                DriftEntry("values", name, "pinned value changed", tuple(entry.get("used_by", ())))
            )
    entries += _routes(lock, env)
    return DriftReport(entries)


def _routes(lock: LockFile, env: Environment) -> list[DriftEntry]:
    """ADR 0083: the test set passed against the pinned route; another route
    (location, highest class) is not covered by it."""
    entries = []
    for pointer, step in sorted(llm_steps(lock.to_dict()).items()):
        pinned = step.get("route") or {}
        if not pinned:
            continue
        route = env.model_routes.route(str(step.get("model")))
        if route is None:
            entries.append(DriftEntry("llm", pointer, "model route no longer listed", (pointer,)))
        elif route.digest != pinned.get("digest"):
            entries.append(DriftEntry("llm", pointer, "model route changed", (pointer,)))
    return entries
