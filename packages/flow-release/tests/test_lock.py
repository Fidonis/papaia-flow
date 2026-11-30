"""Lock file and deployment digest (AR-42, AR-05) with the capability diff (FA-17)."""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from typing import Any

import pytest

from papaia_flow_release.diff import diff
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_release.lock import LockFile, LockResult, build, pinned_env
from papaia_flow_release.registry import Registry
from release_cases import descriptor, environment, fixture, registry

DEF = """apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: lock-case, folder: ops}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-sa}
  triggers:
    - {id: go, type: form@1, config: {form: intake}}
  steps:
    - {id: q, type: sql/query@1, connection: helpdesk-db}
    - {id: child, type: subflow@1, workflow: child-flow, channel: stable}
    - {id: s, type: llm@1, model: "${env.default_model}", prompt: hi}
    - {id: n, type: notify@1, to: {groups: [r]}, text: "${env.region}"}
"""

FORM_V1 = {"type": "object", "properties": {"name": {"type": "string"}}}
FORM_V2 = {"type": "object", "properties": {"name": {"type": "string", "maxLength": 40}}}
CHILD_V1 = "sha256:" + "1" * 64
CHILD_V2 = "sha256:" + "2" * 64


def env(**overrides: Any) -> Environment:
    base: dict[str, Any] = {
        "subflows": {("child-flow", "stable"): CHILD_V1},
        "forms": {"intake": FORM_V1},
    }
    base.update(overrides)
    return environment(**base)


def built(
    text: str = DEF, reg: Registry | None = None, environment_: Environment | None = None
) -> LockResult:
    result = build(text, reg or registry(), environment_ or env())
    assert result.issues == [], result.issues
    return result


def test_lock_components() -> None:
    lock = built().lock
    assert lock is not None
    data = lock.to_dict()
    assert data["environment"] == "production"
    assert data["workflow"] == {"folder": "ops", "name": "lock-case"}
    assert set(data["capabilities"]) == {"sql/query@1"}
    assert data["capabilities"]["sql/query@1"]["major"] == 1
    assert data["capabilities"]["sql/query@1"]["used_by"] == ["/spec/steps/0"]
    assert data["connections"] == {
        "helpdesk-db": {"contract": "sql@1", "used_by": ["/spec/steps/0"]}
    }
    assert data["subflows"] == {"/spec/steps/1": CHILD_V1}
    assert set(data["forms"]) == {"intake"}
    assert data["governed"] == {
        "default_model": {"value": "model-small", "used_by": ["/spec/steps/2"]}
    }
    assert data["models"] == {"/spec/steps/2": "model-small"}


def test_lock_holds_no_host() -> None:
    text = json.dumps(built().lock.to_dict())  # type: ignore[union-attr]
    assert "internal" not in text


def test_deployment_digest_format() -> None:
    result = built()
    assert result.deployment_digest.startswith("sha256:")
    assert result.deployment_digest != result.definition_digest


def test_lock_round_trip() -> None:
    result = built()
    assert result.lock is not None
    again = LockFile.from_dict(json.loads(result.lock.to_json()))
    assert again == result.lock
    assert again.deployment_digest(result.definition_digest) == result.deployment_digest


def _with_connection(contract: str) -> Environment:
    connections = dict(env().connections)
    connections["helpdesk-db"] = ConnectionBinding("helpdesk-db", contract, "db1.internal")
    return env(connections=connections)


Change = Callable[[], LockResult]

# One case per lock component: (component in the diff, how to build the changed result).
COMPONENT_CHANGES: list[tuple[str, Change]] = [
    ("definition", lambda: built(DEF.replace("text: ", "title: x, text: "))),
    ("subflows", lambda: built(environment_=env(subflows={("child-flow", "stable"): CHILD_V2}))),
    (
        "capabilities",
        lambda: built(
            reg=Registry.of(
                *(d for d in registry().descriptors if d.type_name != "sql/query@1"),
                dataclasses.replace(descriptor("sql", "query"), description="changed"),
            )
        ),
    ),
    (
        "capabilities",
        lambda: built(
            DEF.replace("sql/query@1", "sql/query@2"),
            reg=registry(descriptor("sql", "query", major=2)),
        ),
    ),
    ("connections", lambda: built(environment_=_with_connection("sql@2"))),
    ("forms", lambda: built(environment_=env(forms={"intake": FORM_V2}))),
    (
        "governed",
        lambda: built(environment_=env(values={"default_model": "model-large", "region": "eu"})),
    ),
    (
        "governed",
        lambda: built(environment_=env(governed=frozenset({"default_model", "region"}))),
    ),
    # Spec change 32: every value a definition reads is pinned.
    (
        "values",
        lambda: built(environment_=env(values={"default_model": "model-small", "region": "us"})),
    ),
]


@pytest.mark.parametrize(
    ("component", "change"),
    COMPONENT_CHANGES,
    ids=[
        "definition",
        "subflow-digest",
        "capability-hash",
        "capability-major",
        "connection-contract",
        "form-schema",
        "governed-value",
        "governed-set",
        "pinned-value",
    ],
)
def test_component_change_changes_digest_and_diff(component: str, change: Change) -> None:
    before = built()
    after = change()
    assert after.deployment_digest != before.deployment_digest
    report = diff(before, after)
    assert component in report["changed_components"]
    assert report["deployment_digest"] == {
        "old": before.deployment_digest,
        "new": after.deployment_digest,
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda: built(
            reg=Registry.of(
                *(d for d in registry().descriptors if d.type_name != "sql/query@1"),
                descriptor("sql", "query", version="1.9.0", image_digest="sha256:" + "f" * 64),
            )
        ),
        lambda: built(environment_=_with_connection("sql@1")),
        lambda: built(
            environment_=env(
                connections={
                    **env().connections,
                    "helpdesk-db": ConnectionBinding("helpdesk-db", "sql@1", "moved.internal"),
                }
            )
        ),
        lambda: built(
            environment_=env(values={"default_model": "model-small", "region": "eu", "unused": "x"})
        ),
    ],
    ids=["new-image-same-hash", "same-contract", "new-host", "unused-value"],
)
def test_no_change_keeps_digest(change: Change) -> None:
    before = built()
    after = change()
    assert after.deployment_digest == before.deployment_digest
    assert diff(before, after)["changed_components"] == []


def test_unresolved_subflow_form_and_variable() -> None:
    result = build(DEF, registry(), environment())
    codes = sorted(i.code for i in result.issues)
    assert codes == ["FLOW-REL-UNRESOLVED-FORM", "FLOW-REL-UNRESOLVED-SUBFLOW"]
    assert result.lock is None
    assert result.deployment_digest == ""


def test_subflow_by_digest_needs_no_resolution() -> None:
    text = DEF.replace("workflow: child-flow, channel: stable", f'digest: "{CHILD_V2}"')
    lock = built(text).lock
    assert lock is not None
    assert lock.subflows == {"/spec/steps/1": CHILD_V2}


def test_r3_and_a5_lock() -> None:
    for name in ("r3-schedule-digest.yaml", "a5-file-intake.yaml"):
        result = build(fixture(name), registry(), environment())
        assert result.issues == []
        assert result.lock is not None


def test_from_dict_rejects_other_documents() -> None:
    with pytest.raises(ValueError, match="not a lock file"):
        LockFile.from_dict({"apiVersion": "x", "kind": "LockFile"})


def test_pinned_env_holds_governed_and_pinned_values() -> None:
    lock = built(environment_=env(governed=frozenset({"default_model"}))).lock
    assert lock is not None
    assert pinned_env(lock.to_dict()) == {"default_model": "model-small", "region": "eu"}
    old = {k: v for k, v in lock.to_dict().items() if k != "values"}
    assert pinned_env(old) is None  # written before spec change 32
    assert pinned_env(None) is None
