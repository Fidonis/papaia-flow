"""The server applies the schema of a block's form (FLO-05, FLO-05-A3).

The editor's form is generated from the settings schema of a block; the
client is no control. ``block_settings.check`` applies the same schema to
the settings of every provider and link block of a definition, with the
editor's ``FLOW-REQUIRED-MISSING`` for a missing value.
"""

from __future__ import annotations

from typing import Any

from papaia_flow_definition.validator import validate_text
from papaia_flow_release import block_settings
from papaia_flow_release.registry import Registry, descriptors_from_manifest

MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {"name": "mail", "version": "1.0.0", "contract": "v1alpha"},
    "spec": {
        "triggers": [
            {
                "name": "received",
                "version": 1,
                "title": {"en": "Mail received"},
                "delivery": "pull",
                "config_schema": {
                    "type": "object",
                    "required": ["folder"],
                    "properties": {"folder": {"type": "string"}},
                },
                "events": [{"type": "mail.received", "data_schema": {"type": "object"}}],
            }
        ],
        "actions": [
            {
                "name": "send",
                "version": 1,
                "title": {"en": "Send mail"},
                "effect": "send",
                "retry": "at_most_once",
                "input_schema": {
                    "type": "object",
                    "required": ["to", "subject"],
                    "additionalProperties": False,
                    "properties": {
                        "to": {"type": "string"},
                        "subject": {"type": "string", "maxLength": 20},
                        "copies": {"type": "integer", "minimum": 0, "maximum": 3},
                        "priority": {"enum": ["low", "high"]},
                    },
                },
                "output_schema": {"type": "object"},
            }
        ],
    },
}
REGISTRY = Registry.from_iterable(descriptors_from_manifest(MANIFEST))


def definition(step_input: str, config: str = "{folder: INBOX}") -> str:
    return f"""apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {{name: mails, folder: office}}
spec:
  data_class: internal
  run_as: {{mode: service, identity: svc-flow-office}}
  triggers:
    - {{id: start, type: mail/received@1, connection: inbox, config: {config}}}
  steps:
    - id: send
      type: mail/send@1
      connection: outbox
      input: {step_input}
"""


def findings(step_input: str, config: str = "{folder: INBOX}") -> list[tuple[str, str]]:
    return found(definition(step_input, config))


def found(text: str) -> list[tuple[str, str]]:
    report = validate_text(text)
    assert report.ok, report.issues
    return [(i.code, i.path) for i in block_settings.check(text, report, REGISTRY)]


def test_complete_settings_pass() -> None:
    assert findings("{to: Anna, subject: Hi, copies: 1, priority: low}") == []


def test_a_missing_or_empty_required_value_has_the_editors_code() -> None:
    assert findings("{to: '  '}") == [
        ("FLOW-REQUIRED-MISSING", "/spec/steps/0/input/to"),
        ("FLOW-REQUIRED-MISSING", "/spec/steps/0/input/subject"),
    ]
    assert findings("{to: Anna, subject: Hi}", config="{}") == [
        ("FLOW-REQUIRED-MISSING", "/spec/triggers/0/config/folder"),
    ]


def test_a_value_from_an_expression_counts_as_given_and_is_checked_at_run_time() -> None:
    text = '{to: "${trigger.data.from}", subject: "Re: ${trigger.data.subject}", copies: "${1}"}'
    assert findings(text) == []


def test_literal_values_are_checked_against_the_same_schema() -> None:
    found = findings(
        "{to: Anna, subject: a subject longer than twenty, copies: 9, priority: urgent, extra: 1}"
    )
    assert found == [
        ("FLOW-SCHEMA-UNKNOWN-FIELD", "/spec/steps/0/input/extra"),
        ("FLOW-SCHEMA-RANGE", "/spec/steps/0/input/copies"),
        ("FLOW-SCHEMA-VALUE", "/spec/steps/0/input/priority"),
        ("FLOW-SCHEMA-RANGE", "/spec/steps/0/input/subject"),
    ]
    assert findings("{to: Anna, subject: Hi, copies: two}") == [
        ("FLOW-SCHEMA-TYPE", "/spec/steps/0/input/copies")
    ]


def test_a_block_the_registry_does_not_know_is_left_to_the_release_check() -> None:
    text = definition("{}").replace("mail/send@1", "other/send@1")
    assert found(text) == []


def test_a_schema_referring_outside_itself_is_not_fetched() -> None:
    manifest = {**MANIFEST, "spec": {**MANIFEST["spec"], "triggers": []}}
    action = dict(MANIFEST["spec"]["actions"][0])
    action["input_schema"] = {
        "type": "object",
        "properties": {"to": {"$ref": "https://schema.invalid/address"}},
    }
    manifest["spec"] = {"actions": [action]}
    registry = Registry.from_iterable(descriptors_from_manifest(manifest))
    text = definition("{to: Anna}").replace(
        "type: mail/received@1, connection: inbox, config: {folder: INBOX}", "type: manual@1"
    )
    report = validate_text(text)
    assert report.ok, report.issues
    found = [(i.code, i.path) for i in block_settings.check(text, report, registry)]
    assert found == [("FLOW-SCHEMA-INVALID", "/spec/steps/0/input")]


def test_an_invalid_definition_is_not_checked_further() -> None:
    text = definition("{}").replace("data_class: internal", "data_class: nonsense")
    report = validate_text(text)
    assert not report.ok
    assert block_settings.check(text, report, REGISTRY) == []
