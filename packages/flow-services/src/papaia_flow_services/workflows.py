"""Operations on definitions shared by API, MCP surfaces and CLI (FA-14, FA-17, FA-21).

The API and ``flow workflow validate`` call the same functions, so both
report the same codes at the same positions (FA-14).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable
from typing import Any

from papaia_flow_access.model import ENVIRONMENTS
from papaia_flow_definition import settings as setting_rules
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.schema import API_VERSION, DATA_CLASSES, LLM_BUDGET_PERIODS
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidationReport, ValidatorSettings, validate_text
from papaia_flow_release import block_settings
from papaia_flow_release import diff as release_diff
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_release.lock import BUDGET_LIMITS, LockResult, build
from papaia_flow_release.registry import Registry, descriptors_from_manifest
from papaia_flow_release.routes import policy_from
from papaia_flow_release.trigger_fields import check as check_trigger_fields


def validate(
    text: str, registry: Registry | None = None, settings: ValidatorSettings | None = None
) -> dict[str, Any]:
    """Validation; with a registry also the trigger fields and the settings of
    the provider and link blocks against the manifests."""
    report = validate_text(text, settings)
    if registry is not None:
        _against_manifests(text, report, registry)
    return report.to_dict()


def _against_manifests(text: str, report: ValidationReport, registry: Registry) -> None:
    """The checks of a valid definition against the manifests of its blocks:
    trigger fields read, and the block settings the editor's form sets (the
    form is no control, FLO-05)."""
    found = [
        *check_trigger_fields(text, report, registry),
        *block_settings.check(text, report, registry),
    ]
    report.issues.extend(found)


def metadata(text: str) -> dict[str, str]:
    """``name`` and ``folder`` of a valid definition."""
    meta = load(text).data["metadata"]
    return {"name": str(meta["name"]), "folder": str(meta["folder"])}


def run_mode(text: str) -> str:
    """``spec.run_as.mode`` of a valid definition."""
    spec = load(text).data.get("spec")
    run_as = spec.get("run_as") if isinstance(spec, dict) else None
    return str(run_as.get("mode") or "") if isinstance(run_as, dict) else ""


def environment_from(data: dict[str, Any]) -> Environment:
    """An environment from its JSON form::

    {"name": "dev",
     "connections": {"dev-files": {"contract": "files@1", "endpoint": "..."}},
     "values": {...}, "governed": [...]}
    """
    if data.get("name") not in ENVIRONMENTS:
        raise ValueError(f"an environment is named one of {ENVIRONMENTS} (AR-36)")
    connections = {}
    for name, conn in (data.get("connections") or {}).items():
        if not isinstance(conn, dict) or not isinstance(conn.get("contract"), str):
            raise ValueError(f"connection {name!r} needs a contract")
        data_class = str(conn.get("data_class", ""))
        if data_class and data_class not in DATA_CLASSES:
            raise ValueError(f"connection {name!r}: {data_class!r} is not a data class")
        connections[name] = ConnectionBinding(
            name, conn["contract"], str(conn.get("endpoint", "")), data_class=data_class
        )
    budget = data.get("llm_budget") or {}
    if not isinstance(budget, dict) or set(budget) - {*BUDGET_LIMITS, "period"}:
        raise ValueError(
            "llm_budget names run_tokens, period_tokens, run_cost, period_cost, period"
        )
    if budget.get("period", "month") not in LLM_BUDGET_PERIODS:
        raise ValueError("llm_budget period is day or month")
    return Environment(
        data["name"],
        values=dict(data.get("values") or {}),
        governed=frozenset(data.get("governed") or ()),
        connections=connections,
        # Model routes of the suite (ADR 0083); without them only local and
        # no route is known (SE-70).
        model_routes=policy_from(data.get("model_routes")),
        llm_budget=dict(budget),
    )


def provider_triggers(text: str) -> list[dict[str, Any]]:
    """Triggers of a valid definition that a provider serves (``provider/trigger@n``),
    as ``{id, provider, trigger, version, config, connection}`` and ``answer`` when
    the trigger declares one; built-in triggers are skipped."""
    out = []
    for trig in load(text).data["spec"].get("triggers", []):
        kind = str(trig["type"])
        name, _, version = kind.partition("@")
        provider, slash, trigger = name.partition("/")
        if not slash:
            continue
        out.append(
            {
                "id": str(trig["id"]),
                "provider": provider,
                "trigger": trigger,
                "version": int(version or 1),
                "config": dict(trig.get("config") or {}),
                "connection": str(trig["connection"]) if trig.get("connection") else None,
                # How the caller of a webhook is answered (ADR 0121).
                **(
                    {"answer": dict(trig["answer"])} if isinstance(trig.get("answer"), dict) else {}
                ),
            }
        )
    return out


def workflow_name(text: str) -> str | None:
    try:
        data = load(text).data
    except DefinitionError:
        return None
    meta = data.get("metadata")
    name = meta.get("name") if isinstance(meta, dict) else None
    return name if isinstance(name, str) else None


def registry_of(manifests: Iterable[dict[str, Any]]) -> Registry:
    return Registry.from_iterable(d for m in manifests for d in descriptors_from_manifest(m))


def shipped_registry() -> Registry:
    """Capabilities of the shipped providers (offline default of the CLI)."""
    from papaia_flow_providers import files, schedule, standins  # noqa: PLC0415

    return registry_of([files.MANIFEST, schedule.MANIFEST, standins.MANIFEST])


def checks(env: Environment, settings: ValidatorSettings | None = None) -> ValidatorSettings:
    """``settings`` with what the installation decides: whether a person run
    may wait comes from the environment (the configured delegation key),
    never from the caller or the definition (addendum to ADR 0137)."""
    return dataclasses.replace(
        settings or ValidatorSettings(), delegated_person_runs=env.delegated_person_runs
    )


def _lock(text: str, registry: Registry, env: Environment) -> LockResult:
    report = validate_text(text, checks(env))
    if not report.ok:
        return LockResult(report.definition_digest, None, [], [])
    return build(text, registry, env)


def plan(
    text: str, registry: Registry, env: Environment, settings: ValidatorSettings | None = None
) -> dict[str, Any]:
    """Validation, capability list, lock file and deployment digest."""
    report = validate_text(text, checks(env, settings))
    _against_manifests(text, report, registry)
    out: dict[str, Any] = {
        "ok": report.ok,
        "issues": [i.to_dict() for i in report.issues],
        "definition_digest": report.definition_digest,
        "behaviour_digest": report.behaviour_digest,
        "deployment_digest": None,
        "capabilities": [],
        "lock": None,
    }
    if not report.ok:
        return out
    # What an installation may set without a release (ADR 0117).
    out["settings"] = setting_rules.declared(load(text).data)
    result = build(text, registry, env)
    out["issues"] = [
        {"code": i.code, "path": i.path, "line": None, "column": None, "message": i.message}
        for i in result.issues
    ]
    out["ok"] = not result.issues
    out["capabilities"] = result.capabilities
    if result.lock is not None:
        out["lock"] = result.lock.to_dict()
        out["deployment_digest"] = result.deployment_digest
    return out


def diff(old: str, new: str, registry: Registry, env: Environment) -> dict[str, Any]:
    """Text-independent difference of two definitions incl. the lock file (FA-17)."""
    return release_diff.diff(_lock(old, registry, env), _lock(new, registry, env))


def identity(text: str) -> str:
    return text


# Format versions shipped so far and the step that lifts each to the next one
# (FA-21). ``v1beta1`` is the first and current version.
MIGRATIONS: dict[str, tuple[str, Callable[[str], str]]] = {}


class MigrationError(ValueError):
    pass


def migrate(text: str) -> tuple[str, list[str]]:
    """Lift a definition to :data:`API_VERSION`; returns the text and the steps taken."""
    try:
        data = load(text).data
    except DefinitionError as exc:
        raise MigrationError(str(exc)) from exc
    version = str(data.get("apiVersion", ""))
    steps: list[str] = []
    while version != API_VERSION:
        if version not in MIGRATIONS:
            raise MigrationError(f"unknown format version {version!r}")
        target, step = MIGRATIONS[version]
        text = step(text)
        steps.append(f"{version} -> {target}")
        version = target
    return text, steps
