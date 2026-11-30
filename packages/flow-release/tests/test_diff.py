"""Capability diff as machine output (FA-17)."""

from __future__ import annotations

import json

from papaia_flow_release.diff import diff, to_json
from papaia_flow_release.lock import build
from release_cases import environment, fixture, registry

R3 = fixture("r3-schedule-digest.yaml")
EXTRA_WRITE = """    - id: close
      type: sql/execute@1
      connection: cmms-db
      input: {statement: "UPDATE tickets SET digest_sent = true", params: {}}
"""


def test_additional_write_tool_appears() -> None:
    old = build(R3, registry(), environment())
    new = build(R3 + EXTRA_WRITE, registry(), environment())
    report = diff(old, new)
    assert report["capabilities"]["added"] == [
        "connection:cmms-db:write",
        "tool:sql/execute:write",
    ]
    assert report["capabilities"]["removed"] == []
    lock_diff = report["lock"]
    assert "sql/execute@1" in lock_diff["capabilities"]["added"]
    assert "cmms-db" in lock_diff["connections"]["added"]
    assert set(report["changed_components"]) == {"definition", "capabilities", "connections"}


def test_identical_deployments() -> None:
    a = build(R3, registry(), environment())
    report = diff(a, a)
    assert report["changed_components"] == []
    assert report["capabilities"] == {"added": [], "removed": []}
    assert report["deployment_digest"] is None


def test_removed_capability() -> None:
    old = build(R3 + EXTRA_WRITE, registry(), environment())
    new = build(R3, registry(), environment())
    report = diff(old, new)
    assert report["capabilities"]["removed"] == [
        "connection:cmms-db:write",
        "tool:sql/execute:write",
    ]


def test_machine_output_is_stable_json() -> None:
    old = build(R3, registry(), environment())
    new = build(R3 + EXTRA_WRITE, registry(), environment())
    text = to_json(diff(old, new))
    assert json.loads(text) == diff(old, new)
    assert text == to_json(diff(old, new))
    assert text.endswith("\n")
