"""Shared test data: a provider registry and environments for R3, A5 and X1."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_release.registry import CapabilityDescriptor, Registry

FIXTURES = Path(__file__).resolve().parents[2] / "flow-definition" / "tests" / "fixtures" / "valid"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _obj(**props: Any) -> dict[str, Any]:
    return {"type": "object", "properties": props}


def descriptor(
    provider: str,
    name: str,
    *,
    kind: str = "action",
    effect: str = "read",
    repeatability: str = "safe",
    major: int = 1,
    egress: tuple[str, ...] = (),
    version: str = "1.0.0",
    image_digest: str = "sha256:" + "a" * 64,
) -> CapabilityDescriptor:
    return CapabilityDescriptor(
        provider=provider,
        name=name,
        major=major,
        kind=kind,
        effect=effect,
        repeatability=repeatability,
        input_schema=_obj(statement={"type": "string"}) if kind == "action" else {},
        output_schema=_obj(rows={"type": "array"}),
        config_schema=_obj(path={"type": "string"}),
        egress=egress,
        description=f"{provider} {name}",
        version=version,
        image_digest=image_digest,
        conformance_report=f"report-{provider}-{version}",
    )


def registry(*extra: CapabilityDescriptor) -> Registry:
    base = [
        descriptor("schedule", "cron", kind="trigger"),
        descriptor("sql", "query"),
        descriptor("sql", "execute", effect="write", repeatability="idempotent"),
        descriptor("files", "new_file", kind="trigger"),
        descriptor("files", "move_file", effect="write", repeatability="idempotent"),
        descriptor("opcua", "datachange", kind="trigger"),
        descriptor("tickets", "create", effect="write", repeatability="at_most_once"),
    ]
    return Registry.of(*base, *extra)


def environment(**overrides: Any) -> Environment:
    values: dict[str, Any] = {
        "name": "production",
        "values": {"default_model": "model-small", "region": "eu"},
        "governed": frozenset({"default_model"}),
        "connections": {
            "helpdesk-db": ConnectionBinding("helpdesk-db", "sql@1", "db1.internal"),
            "invoice-share": ConnectionBinding("invoice-share", "files@1", "nas1.internal"),
            "plc-halle2": ConnectionBinding("plc-halle2", "opcua@1", "plc2.internal"),
            "cmms-db": ConnectionBinding("cmms-db", "sql@1", "db2.internal"),
        },
        "subflows": {},
        "forms": {},
    }
    values.update(overrides)
    return Environment(**values)
