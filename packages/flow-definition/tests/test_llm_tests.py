"""Test set and token cap of ``llm@1`` and the budget of a workflow (ADR 0083)."""

from __future__ import annotations

import pytest

from definition_cases import with_steps
from papaia_flow_definition.validator import validate_text

GATED = """\
    - id: classify
      type: llm@1
      model: local-small
      system: "Classify the request."
      input: {text: "${trigger.data.text}"}
      max_tokens: 200
      output_schema:
        type: object
        required: [intent]
        properties:
          intent: {enum: [offer, question]}
      tests:
        min_pass: 1
        cases:
          - name: offer
            input: {text: "Please send an offer for 20 chairs."}
            expect: {schema: true, fields: {intent: offer}}
          - input: {text: "When do you open?"}
            expect: {contains: ["question"], excludes: ["offer"]}
"""


def _codes(text: str) -> list[str]:
    return [i.code for i in validate_text(text).issues]


def test_a_test_set_and_a_token_cap_are_valid() -> None:
    assert _codes(with_steps(GATED)) == []


def test_the_budget_of_a_workflow_is_valid() -> None:
    text = with_steps(GATED).replace(
        "  data_class: internal\n",
        "  data_class: internal\n"
        "  llm_budget: {run_tokens: 4000, period_tokens: 200000, period: month,"
        " run_cost: 0.5, period_cost: 20}\n",
    )
    assert _codes(text) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("max_tokens: 200", "max_tokens: 0"),
        ("min_pass: 1", "min_pass: 1.5"),
        ('expect: {contains: ["question"], excludes: ["offer"]}', "expect: {}"),
        ("expect: {schema: true, fields: {intent: offer}}", "expect: {guess: true}"),
        ("          - name: offer\n", "          - name: Offer!\n"),
    ],
)
def test_malformed_test_sets_are_rejected(old: str, new: str) -> None:
    text = with_steps(GATED.replace(old, new))
    assert "FLOW-SCHEMA" in " ".join(_codes(text)), text


def test_a_test_set_without_cases_is_rejected() -> None:
    text = with_steps(GATED.split("        cases:\n", maxsplit=1)[0] + "        cases: []\n")
    assert _codes(text)


def test_an_unknown_budget_period_is_rejected() -> None:
    text = with_steps(GATED).replace(
        "  data_class: internal\n", "  data_class: internal\n  llm_budget: {period: week}\n"
    )
    assert _codes(text)


@pytest.mark.parametrize("value", ["true", "false"])
def test_a_model_step_says_whether_it_uses_the_company_memory(value: str) -> None:
    step = GATED.replace("system:", f"company_memory: {value}\n      system:")
    assert _codes(with_steps(step)) == []


@pytest.mark.parametrize("value", ['"company"', '"${trigger.data.on}"', "1"])
def test_the_company_memory_is_switched_by_a_fixed_value_only(value: str) -> None:
    """A value of the run never decides what a model is told (ADR 0217)."""
    step = GATED.replace("system:", f"company_memory: {value}\n      system:")
    assert "FLOW-SCHEMA" in " ".join(_codes(with_steps(step)))
