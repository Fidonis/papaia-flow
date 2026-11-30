"""The contract documents (AR-33, AR-59): parseable, closed endpoint list,
valid schemas, limits consistent with the code."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from papaia_flow_contract import limits, spec

FLOW_SIDE_PATHS = {
    ("post", "/sessions"),
    ("get", "/subscriptions"),
    ("post", "/events"),
    # ADR 0121: additive in v1alpha; only a receiver that answers its caller uses it.
    ("get", "/answers"),
    ("post", "/artifacts"),
    ("get", "/artifacts/{ref}"),
    ("get", "/actions"),
    ("post", "/actions/{id}/result"),
    ("post", "/callbacks/{id}"),
    ("post", "/secret-redemptions"),
}
PROVIDER_SIDE_PATHS = {
    ("get", "/manifest"),
    ("get", "/health"),
    ("post", "/connections:check"),
    ("post", "/actions/{name}"),
    ("get", "/executions/{id}"),
    ("post", "/executions/{id}:cancel"),
    ("post", "/triggers/{name}:poll"),
    ("post", "/drain"),
}


def _operations(doc: dict[str, Any]) -> set[tuple[str, str]]:
    return {(m, p) for p, item in doc["paths"].items() for m in item if m in {"get", "post"}}


def test_endpoint_lists_are_closed() -> None:
    # 1.7: "Diese Liste ist für v1 abschließend."
    assert _operations(spec.flow_side()) == FLOW_SIDE_PATHS
    assert _operations(spec.provider_side()) == PROVIDER_SIDE_PATHS


@pytest.mark.parametrize("doc", [spec.flow_side, spec.provider_side])
def test_documents_are_openapi_31_with_version_v1alpha(doc: Any) -> None:
    d = doc()
    assert d["openapi"] == "3.1.0"
    assert d["info"]["version"] == "v1alpha"
    ids = [op["operationId"] for item in d["paths"].values() for op in item.values()]
    assert len(ids) == len(set(ids))
    for item in d["paths"].values():
        for op in item.values():
            assert op["responses"]


def test_every_schema_is_valid_json_schema_and_every_ref_resolves() -> None:
    for name in spec.SCHEMA_FILES:
        Draft202012Validator.check_schema(spec.schema(name))
    for name in spec.OPENAPI_FILES:
        for ref in spec.refs(spec.schema(name)):
            assert spec.resolve(ref, base=name) is not None, ref


def test_limits_in_documents_match_code() -> None:
    flow = spec.flow_side()["components"]["schemas"]
    assert flow["Delivery"]["properties"]["events"]["maxItems"] == limits.BATCH_MAX_EVENTS
    assert flow["Delivery"]["properties"]["position"]["maxLength"] == limits.POSITION_MAX_BYTES
    prov = spec.provider_side()["components"]["schemas"]
    assert prov["PollRequest"]["properties"]["limit"]["maximum"] == limits.PAGE_MAX_EVENTS
    wait = spec.flow_side()["paths"]["/subscriptions"]["get"]["parameters"][0]
    assert wait["schema"]["maximum"] == limits.HEARTBEAT_INTERVAL_S
    error_classes = prov["ActionError"]["properties"]["class"]["enum"]
    assert tuple(error_classes) == limits.ERROR_CLASSES


def test_contract_parameters_are_consistent() -> None:
    # ADR 0008 decision record: explicit lease longer than the heartbeat, and
    # takeover within GW-29 = lease + assignment loop.
    assert limits.LEASE_S > limits.HEARTBEAT_INTERVAL_S
    assert limits.LEASE_S + limits.ASSIGN_LOOP_S <= limits.TAKEOVER_MAX_S


EVENT = {
    "specversion": "1.0",
    "id": "a-1",
    "source": "urn:flow:provider:files:in",
    "type": "x.files.created.v1",
    "data": {"path": "a.txt"},
}


def test_event_envelope_rules() -> None:
    assert spec.event_errors(EVENT) == []
    assert spec.event_errors({**EVENT, "specversion": "0.3"})
    missing = dict(EVENT)
    del missing["id"]
    assert spec.event_errors(missing)
    # Taint and data class are set by Flow, never by the provider (AR-52).
    assert spec.event_errors({**EVENT, "flowtaint": "trusted"})
    assert spec.event_errors({**EVENT, "flowdataclass": "public"})
    assert spec.event_errors({**EVENT, "data_base64": "AA=="})
    big = {**EVENT, "data": "x" * limits.ENVELOPE_MAX_BYTES}
    assert spec.event_errors(big) == ["envelope larger than 65536 bytes (GW-51)"]


def _manifest() -> dict[str, Any]:
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": "demo",
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {
            "endpoint": {"base_path": "/v1"},
            "actions": [
                {
                    "name": "echo",
                    "version": 1,
                    "title": {"en": "Echo"},
                    "effect": "read",
                    "retry": "safe",
                    "input_schema": {"type": "object"},
                    "output_schema": {"type": "object"},
                    "errors": ["invalid_input"],
                }
            ],
        },
    }


def test_manifest_validation_and_digest() -> None:
    m = _manifest()
    assert spec.manifest_errors(m) == []
    digest = spec.manifest_digest(m)
    assert digest.startswith("sha256:")
    reordered = dict(reversed(list(m.items())))
    assert spec.manifest_digest(reordered) == digest
    changed = copy.deepcopy(m)
    changed["spec"]["actions"][0]["retry"] = "at_most_once"
    assert spec.manifest_digest(changed) != digest
    bad = copy.deepcopy(m)
    bad["spec"]["actions"][0]["errors"] = ["oops"]
    assert spec.manifest_errors(bad)
    # The trust level of a provider lives in the registry, never in the manifest.
    bad = copy.deepcopy(m)
    bad["metadata"]["trust"] = "platform"
    assert spec.manifest_errors(bad)


def test_manifest_size_limit() -> None:
    m = _manifest()
    m["spec"]["actions"][0]["input_schema"] = {"description": "x" * limits.MANIFEST_MAX_BYTES}
    assert "manifest larger than 262144 bytes (GW-50)" in spec.manifest_errors(m)
