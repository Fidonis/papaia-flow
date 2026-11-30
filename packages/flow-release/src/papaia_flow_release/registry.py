"""Provider capabilities as registered (WP7 fills this from manifests) and the
capability hash of AR-42 / F6.

The hash covers input, output and configuration schema, effect class,
repeatability, egress targets and the description text. It does not cover the
provider version, the image digest or the conformance report, so a maintenance
release of a provider (new image, same capability) is not a change of the
capability.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from papaia_flow_definition.digest import canonical_json

EFFECTS = ("read", "write", "send")
REPEATABILITY = ("safe", "idempotent", "at_most_once")
KINDS = ("trigger", "action")
_TYPE = re.compile(
    r"^(?P<provider>[a-z][a-z0-9_-]*)/(?P<name>[a-z][a-z0-9_-]*)@(?P<major>[1-9][0-9]*)$"
)


def split_type(type_name: str) -> tuple[str, str, int] | None:
    """``provider/name@major`` -> parts, or None."""
    match = _TYPE.match(type_name)
    if match is None:
        return None
    return match["provider"], match["name"], int(match["major"])


@dataclass(frozen=True)
class CapabilityDescriptor:
    provider: str
    name: str
    major: int
    kind: str
    effect: str
    repeatability: str
    input_schema: dict[str, Any] = field(hash=False)
    output_schema: dict[str, Any] = field(hash=False)
    config_schema: dict[str, Any] = field(hash=False)
    egress: tuple[str, ...]
    description: str
    # Not part of the capability hash:
    version: str = ""
    image_digest: str = ""
    conformance_report: str = ""
    # Triggers only: optional envelope attributes every event carries. Read by
    # the static check of trigger fields, not part of the capability hash.
    envelope: tuple[str, ...] = ()
    # Actions of a link (ADR 0115), from its approved declaration: ``person``
    # or ``service``, and the highest data class the action accepts. The
    # approval of the declaration covers them; they are not in the hash.
    identity: str = ""
    data_class_max: str = ""

    def __post_init__(self) -> None:
        if self.effect not in EFFECTS:
            raise ValueError(f"effect must be one of {EFFECTS}, got {self.effect!r}")
        if self.repeatability not in REPEATABILITY:
            raise ValueError(
                f"repeatability must be one of {REPEATABILITY}, got {self.repeatability!r}"
            )
        if self.kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}, got {self.kind!r}")
        if self.major < 1:
            raise ValueError(f"major must be >= 1, got {self.major}")

    @property
    def type_name(self) -> str:
        return f"{self.provider}/{self.name}@{self.major}"


def capability_hash(descriptor: CapabilityDescriptor) -> str:
    covered = {
        "input_schema": descriptor.input_schema,
        "output_schema": descriptor.output_schema,
        "config_schema": descriptor.config_schema,
        "effect": descriptor.effect,
        "repeatability": descriptor.repeatability,
        "egress": sorted(descriptor.egress),
        "description": descriptor.description,
    }
    return "sha256:" + hashlib.sha256(canonical_json(covered)).hexdigest()


@dataclass(frozen=True)
class Registry:
    """Registered capabilities keyed by ``provider/name@major``."""

    by_type: dict[str, CapabilityDescriptor]

    @classmethod
    def of(cls, *descriptors: CapabilityDescriptor) -> Registry:
        return cls.from_iterable(descriptors)

    @classmethod
    def from_iterable(cls, descriptors: Iterable[CapabilityDescriptor]) -> Registry:
        by_type: dict[str, CapabilityDescriptor] = {}
        for item in descriptors:
            if item.type_name in by_type:
                raise ValueError(f"capability {item.type_name} is registered twice")
            by_type[item.type_name] = item
        return cls(by_type)

    @property
    def descriptors(self) -> list[CapabilityDescriptor]:
        return [self.by_type[k] for k in sorted(self.by_type)]

    def get(self, type_name: str) -> CapabilityDescriptor | None:
        return self.by_type.get(type_name)


def _title(entry: dict[str, Any]) -> str:
    title = entry.get("title")
    if isinstance(title, dict):
        return str(title.get("en") or next(iter(title.values()), ""))
    return str(title or "")


def descriptors_from_manifest(manifest: dict[str, Any]) -> list[CapabilityDescriptor]:
    """Capabilities of a provider manifest (``provider.flow.papaia/v1alpha``).

    Triggers read (effect ``read``, repeatability ``safe``); their output is the
    union of the event data schemas. ``spec.egress`` lists the egress targets.
    """
    provider = str(manifest["metadata"]["name"])
    version = str(manifest["metadata"].get("version", ""))
    spec = manifest.get("spec", {})
    egress = tuple(sorted(str(e) for e in spec.get("egress", [])))
    out: list[CapabilityDescriptor] = []
    for trig in spec.get("triggers", []):
        events = [e.get("data_schema", {}) for e in trig.get("events", [])]
        carried = [set(e.get("envelope", [])) for e in trig.get("events", [])]
        envelope = tuple(sorted(set.intersection(*carried))) if carried else ()
        out.append(
            CapabilityDescriptor(
                provider=provider,
                name=str(trig["name"]),
                major=int(trig["version"]),
                kind="trigger",
                effect="read",
                repeatability="safe",
                input_schema={},
                output_schema={"anyOf": events} if len(events) != 1 else events[0],
                config_schema=dict(trig.get("config_schema", {})),
                egress=egress,
                description=_title(trig),
                version=version,
                envelope=envelope,
            )
        )
    for act in spec.get("actions", []):
        out.append(
            CapabilityDescriptor(
                provider=provider,
                name=str(act["name"]),
                major=int(act["version"]),
                kind="action",
                effect=str(act["effect"]),
                repeatability=str(act["retry"]),
                input_schema=dict(act.get("input_schema", {})),
                output_schema=dict(act.get("output_schema", {})),
                config_schema=dict(act.get("config_schema", {})),
                egress=egress,
                description=_title(act),
                version=version,
            )
        )
    return out
