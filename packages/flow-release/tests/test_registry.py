"""Capability hash (AR-42, F6): what it covers and what it leaves out."""

from __future__ import annotations

import dataclasses

import pytest

from papaia_flow_release.registry import (
    CapabilityDescriptor,
    Registry,
    capability_hash,
    descriptors_from_manifest,
)
from release_cases import descriptor

BASE = descriptor("sql", "execute", effect="write", repeatability="idempotent", egress=("db",))


@pytest.mark.parametrize(
    "change",
    [
        {"input_schema": {"type": "object", "properties": {"x": {"type": "integer"}}}},
        {"output_schema": {"type": "object"}},
        {"config_schema": {"type": "object", "properties": {"y": {"type": "string"}}}},
        {"effect": "send"},
        {"repeatability": "at_most_once"},
        {"egress": ("db", "mail")},
        {"description": "something else"},
    ],
    ids=lambda c: next(iter(c)),
)
def test_hash_covers(change: dict[str, object]) -> None:
    assert capability_hash(dataclasses.replace(BASE, **change)) != capability_hash(BASE)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "change",
    [
        {"version": "1.4.2"},
        {"image_digest": "sha256:" + "b" * 64},
        {"conformance_report": "other"},
    ],
    ids=lambda c: next(iter(c)),
)
def test_hash_leaves_out(change: dict[str, object]) -> None:
    assert capability_hash(dataclasses.replace(BASE, **change)) == capability_hash(BASE)  # type: ignore[arg-type]


def test_egress_order_does_not_matter() -> None:
    a = dataclasses.replace(BASE, egress=("a", "b"))
    b = dataclasses.replace(BASE, egress=("b", "a"))
    assert capability_hash(a) == capability_hash(b)


def test_hash_format() -> None:
    value = capability_hash(BASE)
    assert value.startswith("sha256:")
    assert len(value) == len("sha256:") + 64


def test_registry_lookup_by_type() -> None:
    reg = Registry.of(BASE, dataclasses.replace(BASE, major=2))
    assert reg.get("sql/execute@1") == BASE
    found = reg.get("sql/execute@2")
    assert found is not None
    assert found.major == 2
    assert reg.get("sql/execute@3") is None
    assert reg.get("not-a-type") is None


def test_registry_rejects_duplicates() -> None:
    with pytest.raises(ValueError, match="twice"):
        Registry.of(BASE, BASE)


@pytest.mark.parametrize(
    ("field", "value"),
    [("effect", "delete"), ("repeatability", "sometimes"), ("kind", "both"), ("major", 0)],
)
def test_descriptor_rejects_invalid_values(field: str, value: object) -> None:
    with pytest.raises(ValueError, match=field):
        dataclasses.replace(BASE, **{field: value})  # type: ignore[arg-type]


def test_type_name() -> None:
    assert BASE.type_name == "sql/execute@1"
    assert isinstance(BASE, CapabilityDescriptor)


def test_descriptors_from_a_provider_manifest() -> None:
    manifest = {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "metadata": {"name": "files", "version": "0.1.0"},
        "spec": {
            "egress": ["share.example.org"],
            "triggers": [
                {
                    "name": "new_file",
                    "version": 1,
                    "title": {"en": "New file", "de": "Neue Datei"},
                    "config_schema": {"type": "object"},
                    "events": [{"data_schema": {"type": "object"}}],
                }
            ],
            "actions": [
                {
                    "name": "write_file",
                    "version": 2,
                    "title": {"en": "Write file"},
                    "effect": "write",
                    "retry": "idempotent",
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                }
            ],
        },
    }
    trig, act = descriptors_from_manifest(manifest)
    assert (trig.type_name, trig.kind, trig.effect, trig.description) == (
        "files/new_file@1",
        "trigger",
        "read",
        "New file",
    )
    assert (act.type_name, act.effect, act.repeatability, act.egress) == (
        "files/write_file@2",
        "write",
        "idempotent",
        ("share.example.org",),
    )
    assert act.version == "0.1.0"
