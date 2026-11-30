"""Lock file per environment and deployment digest (AR-42, AR-05).

Deployment digest = sha256 over the canonical JSON of the definition digest and
the lock file. The release approves the deployment digest; a run references
exactly one (AR-05).

Components available in M1: capabilities (hash, major version, using steps),
connections (name and contract, never the endpoint), subflow digests, form
schema hashes, governed variables, the values of every other variable the
definition reads (``values``, spec change 32: a run reads ``env.*`` from its
deployment, not from the process) and resolved model names. MCP tool schema
hashes are covered through the capability entry of the MCP server (ADR 0025);
the role list of the service identity and the map entry text follow in M2/M4.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition.digest import canonical_json
from papaia_flow_release.capabilities import Analysis, analyse
from papaia_flow_release.environment import Environment
from papaia_flow_release.errors import ReleaseIssue
from papaia_flow_release.registry import Registry, capability_hash

LOCK_API_VERSION = "flow.papaia/v1beta1"


def _sha(data: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(data)).hexdigest()


@dataclass(frozen=True)
class LockFile:
    environment: str
    folder: str
    workflow: str
    capabilities: dict[str, dict[str, Any]] = field(default_factory=dict)
    connections: dict[str, dict[str, Any]] = field(default_factory=dict)
    subflows: dict[str, str] = field(default_factory=dict)
    forms: dict[str, str] = field(default_factory=dict)
    governed: dict[str, dict[str, Any]] = field(default_factory=dict)
    models: dict[str, str] = field(default_factory=dict)
    values: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Release gate of language-model steps (ADR 0083): pins per step and the
    # effective budget (ADR 0084). Written only when the
    # definition has an ``llm`` step, so earlier lock files stay as they were.
    llm: dict[str, Any] = field(default_factory=dict)

    COMPONENTS = (
        "capabilities",
        "connections",
        "subflows",
        "forms",
        "governed",
        "models",
        "values",
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "apiVersion": LOCK_API_VERSION,
            "kind": "LockFile",
            "environment": self.environment,
            "workflow": {"folder": self.folder, "name": self.workflow},
            **{name: getattr(self, name) for name in self.COMPONENTS},
            **({"llm": self.llm} if self.llm else {}),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LockFile:
        if data.get("apiVersion") != LOCK_API_VERSION or data.get("kind") != "LockFile":
            raise ValueError("not a lock file of " + LOCK_API_VERSION)
        return cls(
            environment=data["environment"],
            folder=data["workflow"]["folder"],
            workflow=data["workflow"]["name"],
            **{name: data.get(name, {}) for name in cls.COMPONENTS},
            llm=data.get("llm") or {},
        )

    def deployment_digest(self, definition_digest: str) -> str:
        return _sha({"definition": definition_digest, "lock": self.to_dict()})


@dataclass(frozen=True)
class LockResult:
    definition_digest: str
    lock: LockFile | None
    capabilities: list[str]
    issues: list[ReleaseIssue]

    @property
    def deployment_digest(self) -> str:
        if self.lock is None:
            return ""
        return self.lock.deployment_digest(self.definition_digest)


def _lock(analysis: Analysis, env: Environment) -> LockFile:
    assert analysis.data is not None  # noqa: S101 - guarded by the caller
    meta = analysis.data["metadata"]
    uses = analysis.uses
    return LockFile(
        environment=env.name,
        folder=str(meta["folder"]),
        workflow=str(meta["name"]),
        capabilities={
            type_name: {
                "hash": capability_hash(descriptor),
                "major": descriptor.major,
                "used_by": list(pointers),
            }
            for type_name, (descriptor, pointers) in sorted(uses.capabilities.items())
        },
        connections={
            name: {
                "contract": binding.contract,
                **({"effect": binding.effect} if binding.effect else {}),
                "used_by": list(pointers),
            }
            for name, (binding, _, pointers) in sorted(uses.connections.items())
        },
        subflows=dict(sorted(uses.subflows.items())),
        forms={name: _sha(schema) for name, schema in sorted(uses.forms.items())},
        governed={
            name: {"value": value, "used_by": list(pointers)}
            for name, (value, pointers) in sorted(uses.governed.items())
        },
        models={pointer: model for pointer, (model, _) in sorted(uses.models.items())},
        values={
            name: {"value": value, "used_by": list(pointers)}
            for name, (value, pointers) in sorted(uses.values.items())
        },
        llm={
            "steps": dict(sorted(uses.llm.items())),
            "budget": effective_budget(analysis.data["spec"].get("llm_budget"), env.llm_budget),
        }
        if uses.llm
        else {},
    )


BUDGET_LIMITS = ("run_tokens", "period_tokens", "run_cost", "period_cost")


def effective_budget(
    declared: dict[str, Any] | None, installation: dict[str, Any] | None
) -> dict[str, Any]:
    """The budget of a workflow (ADR 0084): each limit is the lower of the
    definition's and the installation's; a limit neither sets is absent.
    The period is the definition's, else the installation's, else a month."""
    own, cap = declared or {}, installation or {}
    out: dict[str, Any] = {}
    for name in BUDGET_LIMITS:
        values = [v for v in (own.get(name), cap.get(name)) if v is not None]
        if values:
            out[name] = min(values)
    out["period"] = str(own.get("period") or cap.get("period") or "month")
    return out


def pinned_env(lock: dict[str, Any] | None) -> dict[str, Any] | None:
    """The ``env.*`` values of a deployment: governed and pinned values of its
    lock file. None for a lock file written before spec change 32 (no
    ``values`` component); such a run reads the values of the process."""
    if not lock or "values" not in lock:
        return None
    return {
        name: entry["value"]
        for component in ("governed", "values")
        for name, entry in (lock.get(component) or {}).items()
    }


def build(text: str, registry: Registry, env: Environment) -> LockResult:
    """Lock file and deployment digest of a definition in an environment."""
    analysis = analyse(text, registry, env)
    if analysis.issues:
        return LockResult(analysis.definition_digest, None, [], analysis.issues)
    return LockResult(analysis.definition_digest, _lock(analysis, env), analysis.capabilities, [])


def pinned_capabilities(lock: dict[str, Any] | None) -> dict[str, str]:
    """Capability hash per step type of a deployment's lock file (SE-11): a
    step whose capability no longer has this approved hash halts (T-40)."""
    return {
        type_name: str(entry["hash"])
        for type_name, entry in ((lock or {}).get("capabilities") or {}).items()
        if isinstance(entry, dict) and "hash" in entry
    }
