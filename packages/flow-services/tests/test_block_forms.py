"""Forms of every block of the catalogue (FLO-05-A1) and their server check.

The editor generates the form of a block from the settings schema the
catalogue serves. Every block has one: a built-in block the fields of its
step, a provider or a link the manifest's schema. Every required field has
a label and a help text in German and English, and no field of a built-in
block lies outside what the definition schema allows there. The server
applies the same schema when a definition is checked or planned, so the
client form is never the control.
"""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_definition.schema import BUILTIN_STEP_TYPES, BUILTIN_TRIGGER_TYPES, build_schema
from papaia_flow_providers import (
    docs,
    files,
    http_provider,
    mail,
    modbus,
    mqtt,
    schedule,
    soap,
    sql,
    standins,
    webhook,
)
from papaia_flow_release.environment import ConnectionBinding, Environment
from papaia_flow_services import block_catalogue, builtin_forms, workflows

SHIPPED = [
    docs.MANIFEST,
    files.MANIFEST,
    http_provider.MANIFEST,
    mail.MANIFEST,
    modbus.MANIFEST,
    mqtt.MANIFEST,
    schedule.MANIFEST,
    soap.MANIFEST,
    sql.MANIFEST,
    standins.MANIFEST,
    webhook.MANIFEST,
]
# Step lists and branches are the canvas's, not fields of a form.
STRUCTURE = {"steps", "cases", "branches", "default", "catch", "finally", "compensate"}
SCHEMA = build_schema()


def _accepted(manifest: dict[str, Any]) -> dict[str, Any]:
    return {"name": manifest["metadata"]["name"], "state": "accepted", "manifest": manifest}


def _entries() -> list[dict[str, Any]]:
    # The stand-in of ``sql`` shares its name with the real provider.
    shipped = [m for m in SHIPPED if m is not standins.MANIFEST]
    return block_catalogue.entries([_accepted(m) for m in shipped], [])


def _schema(entry: dict[str, Any]) -> dict[str, Any]:
    key = "config_schema" if entry["kind"] == "trigger" else "input_schema"
    schema: dict[str, Any] = entry[key]
    return schema


def _texts_missing(schema: dict[str, Any], names: set[str]) -> list[str]:
    out = []
    for name in sorted(names):
        prop = schema["properties"][name]
        for key in ("x-title", "x-description"):
            for lang in ("de", "en"):
                text = prop.get(key, {}).get(lang) if isinstance(prop.get(key), dict) else None
                if not isinstance(text, str) or not text.strip():
                    out.append(f"{name}: {key} {lang}")
    return out


def test_every_block_of_the_catalogue_has_a_settings_schema() -> None:
    entries = _entries()
    builtin = {e["type"] for e in entries if e["origin"] == "builtin"}
    assert builtin == {f"{n}@1" for n in (*BUILTIN_TRIGGER_TYPES, *BUILTIN_STEP_TYPES)}
    for entry in entries:
        schema = _schema(entry)
        assert schema.get("type", "object") == "object", entry["type"]
        assert isinstance(schema.get("properties", {}), dict), entry["type"]


@pytest.mark.parametrize(
    "entry", [e for e in _entries() if e["origin"] == "builtin"], ids=lambda e: e["type"]
)
def test_a_builtin_form_names_fields_of_its_step_with_texts_in_both_languages(
    entry: dict[str, Any],
) -> None:
    name = entry["type"].removesuffix("@1")
    schema = _schema(entry)
    assert entry["settings"] == "step"
    if entry["kind"] == "trigger":
        allowed = set(SCHEMA["$defs"]["trigger"]["properties"])
        required: set[str] = set()
    else:
        step = SCHEMA["$defs"][f"step.{name}"]
        allowed = set(step["properties"])
        required = set(step.get("required", [])) - STRUCTURE
    fields = set(schema["properties"])
    assert fields <= allowed - STRUCTURE, name
    # Every value the definition requires of the block is asked for.
    assert required <= set(schema.get("required", [])), name
    # Every field, required or not, is labelled and explained.
    assert _texts_missing(schema, fields) == [], name


def test_every_required_setting_of_a_shipped_block_has_texts() -> None:
    missing = {
        e["type"]: gaps
        for e in _entries()
        if e["origin"] != "builtin"
        if (gaps := _texts_missing(_schema(e), set(_schema(e).get("required", []))))
    }
    assert missing == {}


def test_a_shipped_form_carries_the_order_of_its_settings() -> None:
    # The catalogue is stored as jsonb, which keeps no key order.
    (trigger,) = files.MANIFEST["spec"]["triggers"]
    schema = trigger["config_schema"]
    assert schema["x-order"] == list(schema["properties"])
    assert schema["x-order"][0] == "directory"


def test_a_shared_schema_is_labelled_only_where_it_is_named() -> None:
    props = mail.MANIFEST["spec"]["actions"][0]["input_schema"]["properties"]
    assert props["to"]["x-title"]["de"] == "Empfänger"
    # The copy and the recipients share one schema; each keeps its own label.
    assert props["cc"]["x-title"]["de"] == "Kopie an"
    assert props["to"]["items"] == props["cc"]["items"]


def test_the_server_refuses_a_plan_with_a_missing_required_setting() -> None:
    """The submission plans the definition; the client form is no control."""
    registry = workflows.registry_of([files.MANIFEST])
    env = Environment(
        "dev", connections={"share": ConnectionBinding("share", "files@1", "file:///srv/share")}
    )
    text = """apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: store, folder: office}
spec:
  data_class: internal
  run_as: {mode: caller}
  triggers: [{id: start, type: manual@1}]
  steps:
    - {id: write, type: files/write_file@1, connection: share, input: {path: "  "}}
"""
    plan = workflows.plan(text, registry, env)
    assert not plan["ok"]
    assert [(i["code"], i["path"]) for i in plan["issues"]] == [
        ("FLOW-REQUIRED-MISSING", "/spec/steps/0/input/path")
    ]
    checked = workflows.validate(text, registry)
    assert [i["code"] for i in checked["issues"]] == ["FLOW-REQUIRED-MISSING"]
    assert workflows.plan(text.replace('"  "', "report.txt"), registry, env)["ok"]


def test_the_forms_module_serves_every_builtin_name() -> None:
    assert set(builtin_forms.TRIGGER_FORMS) == set(BUILTIN_TRIGGER_TYPES)
    assert set(builtin_forms.STEP_FORMS) == set(BUILTIN_STEP_TYPES)


@pytest.mark.parametrize("name", BUILTIN_STEP_TYPES)
def test_every_field_of_a_builtin_step_can_be_set_in_its_form(name: str) -> None:
    """Expert settings: nothing the engine reads on a step stays out of reach."""
    step = SCHEMA["$defs"][f"step.{name}"]
    fields = set(builtin_forms.form_of("action", name)["properties"])
    assert set(step["properties"]) - STRUCTURE - fields == set(), name
