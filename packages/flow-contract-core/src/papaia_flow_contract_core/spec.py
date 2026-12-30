"""The contract documents of ``v1alpha`` and validators built from them.

Providers may import this module (and :mod:`papaia_flow_contract_core.limits`); it
has no dependency on any Flow service (AR-51).
"""

from __future__ import annotations

import hashlib
import json
from functools import cache
from importlib import resources
from typing import Any

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from papaia_flow_contract_core import limits

SCHEMA_FILES = ("event.v1alpha.schema.json", "manifest.v1alpha.schema.json")
OPENAPI_FILES = ("flow-side.v1alpha.yaml", "provider-side.v1alpha.yaml")


def _read(name: str) -> str:
    return resources.files("papaia_flow_contract_core.documents").joinpath(name).read_text("utf-8")


@cache
def _load(name: str) -> dict[str, Any]:
    data = yaml.safe_load(_read(name)) if name.endswith(".yaml") else json.loads(_read(name))
    if not isinstance(data, dict):
        raise ValueError(f"{name} is not a mapping")
    return data


def flow_side() -> dict[str, Any]:
    return _load("flow-side.v1alpha.yaml")


def provider_side() -> dict[str, Any]:
    return _load("provider-side.v1alpha.yaml")


def schema(name: str) -> dict[str, Any]:
    return _load(name)


def refs(node: Any) -> list[str]:
    """Every ``$ref`` in a document."""
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                found.append(value)
            else:
                found.extend(refs(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(refs(item))
    return found


def resolve(ref: str, base: str = "flow-side.v1alpha.yaml") -> Any:
    """Resolve a reference of an OpenAPI document (local or to a sibling file)."""
    target, _, pointer = ref.partition("#")
    doc = _load(target or base)
    node: Any = doc
    for part in [p for p in pointer.split("/") if p]:
        node = node[part.replace("~1", "/").replace("~0", "~")]
    return node


@cache
def _validator(name: str) -> Draft202012Validator:
    registry: Registry = Registry().with_resources(
        (schema(n)["$id"], Resource.from_contents(schema(n))) for n in SCHEMA_FILES
    )
    return Draft202012Validator(schema(name), registry=registry, format_checker=FormatChecker())


def _errors(name: str, document: Any) -> list[str]:
    return sorted(
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}"
        for e in _validator(name).iter_errors(document)
    )


def canonical(document: Any) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def event_errors(event: Any) -> list[str]:
    """Errors of one envelope (AR-52, GW-51); empty if valid."""
    if len(canonical(event)) > limits.ENVELOPE_MAX_BYTES:
        return [f"envelope larger than {limits.ENVELOPE_MAX_BYTES} bytes (GW-51)"]
    return _errors("event.v1alpha.schema.json", event)


def manifest_errors(manifest: Any) -> list[str]:
    """Errors of a manifest (part 1.7, GW-50); empty if valid."""
    errors = _errors("manifest.v1alpha.schema.json", manifest)
    if len(canonical(manifest)) > limits.MANIFEST_MAX_BYTES:
        errors.append(f"manifest larger than {limits.MANIFEST_MAX_BYTES} bytes (GW-50)")
    return errors


def declares_run_context(manifest: Any) -> bool:
    """Whether the manifest asks for the context of the run (ADR 0230)."""
    spec = manifest.get("spec") if isinstance(manifest, dict) else None
    return isinstance(spec, dict) and spec.get("run_context") is True


@cache
def _run_context_validator() -> Draft202012Validator:
    return Draft202012Validator(
        resolve("#/components/schemas/RunContext", "provider-side.v1alpha.yaml")
    )


def run_context_valid(block: Any) -> bool:
    """Whether ``block`` is a ``run_context`` of the contract. No error text:
    it would quote the subject."""
    return _run_context_validator().is_valid(block)


def manifest_digest(manifest: Any) -> str:
    """Digest of the canonical JSON form of a manifest (AR-34, AR-56)."""
    return "sha256:" + hashlib.sha256(canonical(manifest)).hexdigest()
