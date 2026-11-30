"""AR-06 for A11: a short 'caller' section, then declared 'service' (ADR 0092)."""

from __future__ import annotations

import pytest

from definition_cases import read, with_steps
from papaia_flow_definition.sections import sections, step_mode
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text

CALLER = "{mode: caller, identity: svc-flow-demo}"
SECTION = "    - {id: look, type: set@1, values: {}, timeout: 60s}\n"
SERVICE = (
    "    - id: later\n      type: block@1\n      as: service\n"
    "      steps:\n"
    "        - {id: pause, type: wait@1, duration: 1h}\n"
    "        - {id: tidy, type: set@1, values: {}}\n"
)


def _codes(text: str) -> list[str]:
    return [i.code for i in validate_text(text).issues]


def test_a11_shows_the_split_into_caller_and_service_steps() -> None:
    report = validate_text(read("valid/a11-chat-request.yaml"))
    assert report.ok, report.issues
    assert report.to_dict()["sections"] == [
        {"mode": "caller", "steps": ["budget"]},
        {"mode": "service", "identity": "svc-flow-purchasing", "steps": ["approve", "record"]},
    ]


def test_waiting_steps_and_long_steps_are_allowed_in_the_service_section() -> None:
    text = with_steps(SECTION + SERVICE, run_as=CALLER)
    report = validate_text(text)
    assert report.ok, report.issues
    assert report.warnings == []
    data = load(text).data
    assert step_mode(data, "look") == {"mode": "caller"}
    assert step_mode(data, "later/pause") == {"mode": "service", "identity": "svc-flow-demo"}


def test_the_service_section_needs_an_identity() -> None:
    text = with_steps(SECTION + SERVICE, run_as="{mode: caller}")
    assert _codes(text) == ["FLOW-IDENTITY-SERVICE-IDENTITY"]


def test_no_caller_step_after_the_service_section() -> None:
    text = with_steps(SECTION + SERVICE + SECTION.replace("look", "again"), run_as=CALLER)
    assert _codes(text) == ["FLOW-IDENTITY-SECTION-ORDER"]
    ending = with_steps(
        SECTION + SERVICE + "    - {id: done, type: end@1, outcome: succeeded}\n", run_as=CALLER
    )
    assert validate_text(ending).ok


def test_a_service_section_is_a_block_at_the_top() -> None:
    nested = (
        "    - id: t\n      type: try@1\n      steps:\n"
        "        - id: later\n          type: block@1\n          as: service\n"
        "          steps: [{id: tidy, type: set@1, values: {}}]\n"
    )
    assert "FLOW-IDENTITY-SECTION-ORDER" in _codes(with_steps(nested, run_as=CALLER))


def test_waiting_in_the_caller_section_is_still_rejected() -> None:
    text = with_steps("    - {id: w, type: wait@1, duration: 1h}\n" + SERVICE, run_as=CALLER)
    assert "FLOW-IDENTITY-CALLER-WAITING" in _codes(text)


@pytest.mark.parametrize(
    "step",
    [
        "        - id: rows\n          type: batch@1\n          items: '${trigger.data.rows}'\n"
        "          steps: [{id: x, type: set@1, values: {}}]\n",
        "        - {id: child, type: subflow@1, workflow: other, channel: stable}\n",
    ],
)
def test_batch_and_subflow_stay_out_of_runs_started_by_a_person_token(step: str) -> None:
    service = "    - id: later\n      type: block@1\n      as: service\n      steps:\n" + step
    assert "FLOW-IDENTITY-CALLER-WAITING" in _codes(with_steps(SECTION + service, run_as=CALLER))


def test_only_the_caller_section_counts_towards_p05() -> None:
    long_service = SERVICE + "".join(
        f"        - {{id: s{i}, type: set@1, values: {{}}}}\n" for i in range(4)
    )
    assert validate_text(with_steps(SECTION + long_service, run_as=CALLER)).ok


def test_sections_of_a_service_run() -> None:
    data = load(with_steps(SECTION)).data
    assert sections(data) == [{"mode": "service", "identity": "svc-flow-demo", "steps": ["look"]}]
    assert step_mode(data, "look") == {"mode": "service", "identity": "svc-flow-demo"}
