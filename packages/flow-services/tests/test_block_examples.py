"""What a block does and an example of it, in the catalogue (FLO-05-A1).

The editor shows per block a sentence of what it does and an example of
what goes in and what comes out. Every built-in block and every shipped
block the shipped templates use has them; each example fits the block's own
settings schema and its output schema, so the editor never shows an example
the server would refuse. A built-in action that acts on other systems says
so (``effect``, ``repeatability``) as a provider's action does.
"""

from __future__ import annotations

from typing import Any

import jsonschema
import pytest

from papaia_flow_definition.schema import BUILTIN_STEP_TYPES, BUILTIN_TRIGGER_TYPES
from papaia_flow_interpreter.planner import SAFE
from papaia_flow_providers import (
    docs,
    files,
    form_texts,
    http_provider,
    mail,
    modbus,
    mqtt,
    schedule,
    soap,
    sql,
    webhook,
)
from papaia_flow_services import block_catalogue, block_texts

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
    webhook.MANIFEST,
]

# The blocks of the shipped templates (packages/flow-definition/.../templates)
# that the catalogue lists: each has an example.
WITH_EXAMPLE = {
    "manual@1",
    "api@1",
    "form@1",
    "workflow@1",
    "notify@1",
    "end@1",
    "switch@1",
    "approval@1",
    "validate@1",
    "mcp@1",
    "llm@1",
    "try@1",
    "set@1",
    "wait@1",
    "wait_signal@1",
    "block@1",
    "state.get@1",
    "state.set@1",
    "repeat@1",
    "parallel@1",
    "for@1",
    "batch@1",
    "answer@1",
    "artifact.put@1",
    "mail/received@1",
    "mail/send@1",
    "mail/move@1",
    "mail/attachment@1",
    "sql/query@1",
    "sql/execute@1",
    "schedule/cron@1",
    "webhook/receive@1",
    "files/new_file@1",
    "files/move_file@1",
    "files/write_file@1",
    "docs/csv_write@1",
    "docs/pdf_text@1",
    "docs/docx_fields@1",
    "docs/docx_fill@1",
    "docs/cited_text@1",
    "soap/call@1",
}


def _entries() -> list[dict[str, Any]]:
    providers = [
        {"name": m["metadata"]["name"], "state": "accepted", "manifest": m} for m in SHIPPED
    ]
    return block_catalogue.entries(providers, [])


def _settings(entry: dict[str, Any]) -> dict[str, Any]:
    key = "config_schema" if entry["kind"] == "trigger" else "input_schema"
    schema: dict[str, Any] = entry[key]
    return schema


def test_every_listed_block_has_a_description_and_an_example() -> None:
    entries = _entries()
    found = {str(e["type"]) for e in entries if "example" in e and "description" in e}
    assert WITH_EXAMPLE - found == set()


def test_every_builtin_block_says_what_it_does_in_both_languages() -> None:
    builtin = [e for e in _entries() if e["origin"] == "builtin"]
    assert {e["type"] for e in builtin} == {
        f"{n}@1" for n in (*BUILTIN_TRIGGER_TYPES, *BUILTIN_STEP_TYPES)
    }
    missing = [
        e["type"]
        for e in builtin
        if not all(
            isinstance(e.get("description", {}).get(lang), str) and e["description"][lang].strip()
            for lang in ("de", "en")
        )
    ]
    assert missing == []


@pytest.mark.parametrize(
    "entry", [e for e in _entries() if "example" in e], ids=lambda e: f"{e['kind']}:{e['type']}"
)
def test_an_example_fits_the_schemas_of_its_block(entry: dict[str, Any]) -> None:
    example = entry["example"]
    assert set(example) <= {"title", "input", "output"}
    for lang in ("de", "en"):
        assert example["title"][lang].strip(), lang
        assert entry["description"][lang].strip(), lang
    settings = _settings(entry)
    if "input" in example:
        # Only fields of the form, and the form's schema holds for them.
        assert set(example["input"]) <= set(settings.get("properties", {})), entry["type"]
        jsonschema.Draft202012Validator(settings).validate(example["input"])
    output = entry.get("output_schema")
    if "output" in example and output:
        jsonschema.Draft202012Validator(output).validate(example["output"])


def test_a_block_without_an_output_shows_no_output_in_its_example() -> None:
    for entry in _entries():
        example = entry.get("example", {})
        if entry["origin"] == "builtin" and entry["kind"] == "action" and "output" in example:
            assert "output_schema" in entry, entry["type"]


def test_the_texts_name_only_blocks_the_shipped_manifests_have() -> None:
    names = {
        m["metadata"]["name"]: {
            str(b["name"]) for b in (*m["spec"].get("triggers", []), *m["spec"].get("actions", []))
        }
        for m in SHIPPED
    }
    for provider, blocks in form_texts.BLOCK_TEXTS.items():
        assert set(blocks) <= names[provider], provider


def test_a_link_gets_no_texts_of_a_shipped_provider_with_the_same_name() -> None:
    found = block_catalogue._manifest(mail.MANIFEST, "link", None)
    assert all("example" not in e and "description" not in e for e in found)


def test_builtin_actions_declare_their_effect_as_the_planner_runs_them() -> None:
    by_type = {e["type"]: e for e in _entries() if e["origin"] == "builtin"}
    assert by_type["llm@1"]["effect"] == "read"
    assert by_type["llm@1"]["repeatability"] == "safe"
    assert by_type["notify@1"]["effect"] == "send"
    assert by_type["notify@1"]["repeatability"] == "at_most_once"
    assert by_type["state.set@1"]["effect"] == "write"
    # Depends on the function called or waits for persons: not declared.
    for unclear in ("mcp@1", "llm.tools@1", "approval@1", "switch@1"):
        assert "effect" not in by_type[unclear], unclear
    assert set(block_texts.EFFECTS) <= set(BUILTIN_STEP_TYPES)
    # The planner's reads (AR-13) are the safe ones.
    for name, effect in block_texts.EFFECTS.items():
        if name in SAFE:
            assert effect["repeatability"] == "safe", name


def _templates_types() -> set[str]:
    from papaia_flow_definition.strict_yaml import load  # noqa: PLC0415
    from papaia_flow_definition.templates import templates  # noqa: PLC0415

    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            kind = node.get("type")
            if isinstance(kind, str) and "@" in kind:
                found.add(kind)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for template in templates():
        walk(load(template.workflow).data)
    return found


def test_every_setting_of_a_block_of_the_templates_has_label_and_help() -> None:
    """No field of a block the shipped templates use is shown by its key
    (FLO-05-A1): every setting has a label and a help in German and English."""
    used = _templates_types()
    missing = []
    for entry in _entries():
        if entry["type"] not in used or entry["origin"] not in ("builtin", "provider"):
            continue
        schema = entry.get("config_schema" if entry["kind"] == "trigger" else "input_schema")
        for name, prop in ((schema or {}).get("properties") or {}).items():
            for key in ("x-title", "x-description"):
                words = prop.get(key) if isinstance(prop, dict) else None
                if not isinstance(words, dict) or not all(
                    isinstance(words.get(lang), str) and words[lang].strip()
                    for lang in ("de", "en")
                ):
                    missing.append(f"{entry['type']} {name} {key}")
    assert not missing, missing


def test_everything_a_block_of_the_templates_passes_on_has_label_and_help() -> None:
    """What a block hands on is named in words too (FLO-05-A1): every field of
    the output of an action and of the data of a trigger."""
    used = _templates_types()
    missing = []
    for entry in _entries():
        if entry["type"] not in used or entry["origin"] not in ("builtin", "provider"):
            continue
        schema = entry.get("output_schema") or {}
        for name, prop in (schema.get("properties") or {}).items():
            for key in ("x-title", "x-description"):
                words = prop.get(key) if isinstance(prop, dict) else None
                if not isinstance(words, dict) or not all(
                    isinstance(words.get(lang), str) and words[lang].strip()
                    for lang in ("de", "en")
                ):
                    missing.append(f"{entry['type']} {name} {key}")
    assert not missing, missing


def test_rare_settings_of_sending_mail_wait_behind_more() -> None:
    send = next(e for e in _entries() if e["type"] == "mail/send@1")
    props = send["input_schema"]["properties"]
    assert {n for n, p in props.items() if p.get("x-level") == "more"} == {
        "cc",
        "bcc",
        "reply_to",
        "in_reply_to",
        "html",
        "body",
    }


def test_a_model_block_offers_the_aliases_of_the_installation() -> None:
    listed = block_catalogue.with_models(_entries(), ["local-small", "eu-large"])
    llm = next(e for e in listed if e["type"] == "llm@1")
    offered = llm["input_schema"]["properties"]["model"]["x-suggestions"]
    assert offered == ["eu-large", "local-small"]
    # The catalogue without routes and the built-in entry itself stay as they were.
    plain = next(e for e in _entries() if e["type"] == "llm@1")
    assert "x-suggestions" not in plain["input_schema"]["properties"]["model"]
    assert block_catalogue.with_models(listed, []) is listed
