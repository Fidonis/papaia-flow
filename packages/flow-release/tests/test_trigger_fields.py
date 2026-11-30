"""Static check of trigger fields against the provider manifest (M1 live-test finding)."""

from __future__ import annotations

from papaia_flow_definition.validator import validate_text
from papaia_flow_providers import files
from papaia_flow_release.registry import Registry, descriptors_from_manifest
from papaia_flow_release.trigger_fields import CODE, check

REGISTRY = Registry.from_iterable(descriptors_from_manifest(files.MANIFEST))


def _definition(text_expr: str, trigger: str = "files/new_file@1") -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: probe, folder: ops}\n"
        "spec:\n"
        "  data_class: internal\n"
        "  run_as: {mode: service, identity: svc-flow-ops}\n"
        "  triggers:\n"
        f"    - {{id: t, type: {trigger}, connection: share}}\n"
        "  steps:\n"
        "    - id: w\n"
        "      type: files/write_file@1\n"
        "      connection: share\n"
        "      input:\n"
        f'        path: "{text_expr}"\n'
    )


def _issues(text: str) -> list[tuple[str, int, str]]:
    return [(i.code, i.line, i.message) for i in check(text, validate_text(text), REGISTRY)]


def test_supplied_fields_pass() -> None:
    assert _issues(_definition("${trigger.id}/${trigger.data.path}/${trigger.source}")) == []


def test_missing_envelope_attribute_is_reported_with_position() -> None:
    issues = _issues(_definition("${trigger.time}"))
    assert issues == [(CODE, 14, "trigger.time: the trigger does not supply 'time'")]


def test_unknown_data_field_is_reported() -> None:
    issues = _issues(_definition("${trigger.data.name}"))
    assert issues == [(CODE, 14, "trigger.data.name: the trigger data has no field 'name'")]


def test_manifest_envelope_allows_optional_attribute() -> None:
    manifest = {**files.MANIFEST, "spec": {**files.MANIFEST["spec"]}}
    trig = dict(manifest["spec"]["triggers"][0])
    trig["events"] = [{**trig["events"][0], "envelope": ["time"]}]
    manifest["spec"]["triggers"] = [trig]
    registry = Registry.from_iterable(descriptors_from_manifest(manifest))
    text = _definition("${trigger.time}")
    assert check(text, validate_text(text), registry) == []


def test_built_in_or_unknown_trigger_is_not_checked() -> None:
    assert _issues(_definition("${trigger.time}", "manual@1")) == []
    assert _issues(_definition("${trigger.time}", "other/thing@1")) == []
