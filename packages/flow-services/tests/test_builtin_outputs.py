"""Outputs of the built-in steps in the catalogue (editor data flow).

The editor offers the outputs of earlier steps in its value picker and lists
what a step passes on. For a built-in block the catalogue serves an
``output_schema``; its fields are the keys the code that runs the step writes
under ``steps.<id>.output``, named in German and English.
"""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_definition.schema import BUILTIN_STEP_TYPES
from papaia_flow_services import block_catalogue, builtin_forms

# The keys each step writes, as read from the code that writes them.
WRITTEN: dict[str, set[str]] = {
    # language_model: the step output of a 200 answer.
    "llm": {"text", "data", "model", "usage"},
    # planner._llm_tools: the round that asks for no further tool.
    "llm.tools": {"text", "data", "rounds", "tokens", "transcript"},
    # approvals._deliver: the output handed to the waiting run.
    "approval": {"decision", "form", "decided_by"},
    # planner._validate: valid, or not valid but allowed by a person.
    "validate": {"valid", "value", "approved"},
    # run_artifacts._put (name only when the step names one) and _get.
    "artifact.put": {"ref", "sha256", "size", "media_type", "expires_at", "name"},
    "artifact.get": {"ref", "sha256", "size", "media_type", "content"},
    # state_store: the value read or written.
    "state.get": {"value", "folder", "version"},
    "state.set": {"value"},
    # batches: the summary a finished batch hands back.
    "batch": {"batch_id", "total", "processed", "failed", "skipped", "errors", "errors_more"},
}
# Outputs without fixed fields: offered as one whole value.
WHOLE = {"transform", "data", "subflow", "mcp", "wait_signal"}
# Blocks that pass nothing on to later steps.
NONE = {
    "switch",
    "for",
    "repeat",
    "parallel",
    "try",
    "block",
    "wait",
    "end",
    "notify",
    "emit",
    "answer",
}


def _named(schema: dict[str, Any]) -> list[str]:
    missing = []
    for key in ("x-title", "x-description"):
        for lang in ("de", "en"):
            text = schema.get(key, {}).get(lang) if isinstance(schema.get(key), dict) else None
            if not isinstance(text, str) or not text.strip():
                missing.append(f"{key} {lang}")
    return missing


def test_every_builtin_step_is_sorted_into_one_kind_of_output() -> None:
    kinds = set(WRITTEN) | WHOLE | NONE | {"set"}
    assert kinds == set(BUILTIN_STEP_TYPES)
    assert set(builtin_forms.OUTPUT_FORMS) == set(WRITTEN) | WHOLE | {"set"}


@pytest.mark.parametrize("name", sorted(WRITTEN))
def test_the_output_fields_are_the_keys_the_step_writes(name: str) -> None:
    schema = builtin_forms.OUTPUT_FORMS[name]
    assert set(schema["properties"]) == WRITTEN[name]
    assert set(schema.get("required", [])) <= WRITTEN[name]


@pytest.mark.parametrize("name", sorted(builtin_forms.OUTPUT_FORMS))
def test_every_output_field_is_named_in_both_languages(name: str) -> None:
    schema = builtin_forms.OUTPUT_FORMS[name]
    props = schema.get("properties", {})
    missing = [f"{field}: {m}" for field, prop in props.items() for m in _named(prop)]
    if not props:
        missing += _named(schema)
    assert missing == []


def test_the_output_of_set_is_named_after_its_values() -> None:
    schema = builtin_forms.OUTPUT_FORMS["set"]
    assert schema["x-properties-from"] == "values"
    assert "values" in builtin_forms.form_of("action", "set")["properties"]


def test_a_stored_file_is_marked_as_a_file() -> None:
    for name in ("artifact.put", "artifact.get"):
        assert builtin_forms.OUTPUT_FORMS[name]["x-kind"] == "file"


def test_the_catalogue_serves_the_outputs_of_builtin_steps() -> None:
    by_type = {(e["type"], e["kind"]): e for e in block_catalogue.entries([], [])}
    for name in BUILTIN_STEP_TYPES:
        entry = by_type[(f"{name}@1", "action")]
        if name in NONE:
            assert "output_schema" not in entry, name
        else:
            assert entry["output_schema"] == builtin_forms.OUTPUT_FORMS[name], name
    # A trigger's data comes from its own fields, not from a step's output.
    assert "output_schema" not in by_type[("mcp@1", "trigger")]


def test_the_instruction_of_a_model_is_in_the_first_part_of_the_form() -> None:
    for name in ("llm", "llm.tools"):
        assert builtin_forms.form_of("action", name)["properties"]["prompt"]["x-level"] == "main"
