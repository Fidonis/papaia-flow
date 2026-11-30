"""Scripted results of the templates follow the shipped providers (ADR 0093).

A regression file scripts the output of every step. For a step of a shipped
provider the output must fit the action's ``output_schema``; otherwise a
template could read a field the provider never returns and still replay
green.
"""

from __future__ import annotations

from typing import Any

import pytest
from jsonschema import Draft202012Validator

from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.templates import Template, templates
from papaia_flow_definition.walk import iter_steps
from papaia_flow_providers import docs, files, http_provider, mail, schedule, soap, sql, webhook

SHIPPED = {
    m.MANIFEST["metadata"]["name"]: {a["name"]: a for a in m.MANIFEST["spec"].get("actions", [])}
    for m in (docs, files, http_provider, mail, schedule, soap, sql, webhook)
}


def _schema(step_type: str) -> dict[str, Any] | None:
    name = step_type.split("@", 1)[0]
    provider, _, action = name.partition("/")
    found = SHIPPED.get(provider, {}).get(action)
    return found.get("output_schema") if found else None


def _scripted(template: Template) -> list[tuple[str, str, Any]]:
    """(case, step id, output) of every scripted result of a shipped action."""
    types = {ref.id: ref.type for ref in iter_steps(load(template.workflow).data)}
    out = []
    for case in template.regression["cases"]:
        for key, value in (case.get("results") or {}).items():
            step_id = key.rsplit("/", 1)[-1].split("[", 1)[0]
            for result in value if isinstance(value, list) else [value]:
                if result.get("status", "succeeded") == "succeeded":
                    out.append((case["name"], types.get(step_id, ""), result.get("output")))
    return out


@pytest.mark.parametrize("template", templates(), ids=lambda t: t.directory)
def test_scripted_outputs_fit_the_shipped_providers(template: Template) -> None:
    wrong = []
    for case, step_type, output in _scripted(template):
        schema = _schema(step_type)
        if schema is None:
            continue
        errors = [e.message for e in Draft202012Validator(schema).iter_errors(output)]
        # The schemas are open; a provider still returns only what it declares.
        declared = set(schema.get("properties") or {})
        if declared and isinstance(output, dict):
            errors += [f"{k!r} is not an output of the action" for k in set(output) - declared]
        if errors:
            wrong.append((case, step_type, errors[0]))
    assert wrong == []
