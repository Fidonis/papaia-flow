"""Drift against the current registry and bindings (AR-45, F6 a)."""

from __future__ import annotations

import dataclasses

from papaia_flow_release.drift import detect
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_release.lock import LockFile, build
from papaia_flow_release.registry import Registry
from release_cases import descriptor, environment, fixture, registry


def r3_lock() -> LockFile:
    result = build(fixture("r3-schedule-digest.yaml"), registry(), environment())
    assert result.lock is not None
    return result.lock


def replaced(type_name: str, new: object) -> Registry:
    return Registry.of(
        *(d for d in registry().descriptors if d.type_name != type_name),
        new,  # type: ignore[arg-type]
    )


def test_unchanged_registry_has_no_drift() -> None:
    report = detect(r3_lock(), registry(), environment())
    assert report.ok
    assert report.entries == []
    assert report.affected_steps == []


def test_changed_capability_hash_is_drift_on_its_steps() -> None:
    changed = dataclasses.replace(descriptor("sql", "query"), effect="write")
    report = detect(r3_lock(), replaced("sql/query@1", changed), environment())
    assert not report.ok
    assert [(e.component, e.key) for e in report.entries] == [("capabilities", "sql/query@1")]
    assert report.affected_steps == ["/spec/steps/0"]
    assert report.blocks_new_runs


def test_maintenance_change_is_not_drift() -> None:
    maintenance = descriptor("sql", "query", version="1.0.9", image_digest="sha256:" + "c" * 64)
    report = detect(r3_lock(), replaced("sql/query@1", maintenance), environment())
    assert report.ok


def test_change_of_an_unused_capability_is_not_drift() -> None:
    changed = dataclasses.replace(descriptor("files", "move_file"), description="new")
    report = detect(r3_lock(), replaced("files/move_file@1", changed), environment())
    assert report.ok


def test_removed_capability_is_drift() -> None:
    report = detect(
        r3_lock(),
        Registry.of(*(d for d in registry().descriptors if d.type_name != "sql/query@1")),
        environment(),
    )
    assert [e.reason for e in report.entries] == ["capability no longer registered"]
    assert report.affected_steps == ["/spec/steps/0"]


def test_new_major_next_to_old_is_not_drift() -> None:
    report = detect(r3_lock(), registry(descriptor("sql", "query", major=2)), environment())
    assert report.ok


def test_changed_connection_contract_is_drift() -> None:
    env = environment()
    connections = dict(env.connections)
    connections["helpdesk-db"] = ConnectionBinding("helpdesk-db", "sql@2", "db1.internal")
    report = detect(r3_lock(), registry(), environment(connections=connections))
    assert [(e.component, e.key) for e in report.entries] == [("connections", "helpdesk-db")]
    assert report.affected_steps == ["/spec/steps/0"]


def test_removed_connection_is_drift() -> None:
    env = environment()
    connections = {k: v for k, v in env.connections.items() if k != "helpdesk-db"}
    report = detect(r3_lock(), registry(), environment(connections=connections))
    assert [e.reason for e in report.entries] == ["connection no longer bound"]


def test_changed_governed_value_is_drift() -> None:
    env = environment(values={"default_model": "model-large", "region": "eu"})
    report = detect(r3_lock(), registry(), env)
    assert [(e.component, e.key) for e in report.entries] == [("governed", "default_model")]
    assert report.affected_steps == ["/spec/steps/1"]
