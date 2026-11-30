"""A person run backed by the delegation flow.run may wait (FLO-20, D-06;
ADR 0137 and its addendum).

``ValidatorSettings.delegated_person_runs`` is off by default: a ``caller``
run is one section of at most 600 s that cannot wait (ADR 0055). The service
turns it on only where the delegation key is configured; then a person run
has no section and an approval stays a step of the person's run.
"""

from __future__ import annotations

import pytest

from definition_cases import with_steps
from papaia_flow_definition.sections import sections, step_mode
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidatorSettings, validate_text

DELEGATED = ValidatorSettings(delegated_person_runs=True)
PERSON = "{mode: caller}"
WEBHOOK = "    - {id: call, type: webhook@1}\n"
# Webhook -> step -> approval by a second person -> completion (FLO-20-A1);
# every step with the default timeout of 300 s.
SMOKE = (
    "    - {id: take, type: set@1, values: {order: '${trigger.data.order}'}}\n"
    "    - id: approve\n"
    "      type: approval@1\n"
    "      assignees: {roles: [flow-check-approver]}\n"
    "      outcomes: [approved, rejected]\n"
    "    - {id: record, type: set@1, values: {decision: '${steps.approve.output.decision}'}}\n"
    "    - {id: done, type: end@1, outcome: succeeded}\n"
)


def _codes(text: str, settings: ValidatorSettings | None = None) -> list[str]:
    return [i.code for i in validate_text(text, settings).issues]


def test_the_setting_is_off_by_default() -> None:
    assert ValidatorSettings().delegated_person_runs is False


@pytest.mark.parametrize("settings", [None, ValidatorSettings()])
def test_without_the_delegation_a_waiting_person_run_is_refused_as_today(
    settings: ValidatorSettings | None,
) -> None:
    codes = _codes(with_steps(SMOKE, run_as=PERSON, triggers=WEBHOOK), settings)
    assert "FLOW-IDENTITY-CALLER-WAITING" in codes
    assert "FLOW-IDENTITY-SECTION-TOO-LONG" in codes


def test_with_the_delegation_the_smoke_workflow_passes_and_stays_a_person_run() -> None:
    text = with_steps(SMOKE, run_as=PERSON, triggers=WEBHOOK)
    report = validate_text(text, DELEGATED)
    assert report.ok, report.issues
    # No section, so no hint about its length either.
    assert report.warnings == []
    # One identity from the webhook to the end: the person, no service block.
    assert report.to_dict()["sections"] == [
        {"mode": "caller", "steps": ["take", "approve", "record", "done"]}
    ]
    data = load(text).data
    for step in ("take", "approve", "record", "done"):
        assert step_mode(data, step) == {"mode": "caller"}
    assert sections(data) == report.sections


@pytest.mark.parametrize(
    "step",
    [
        "    - {id: w, type: wait@1, duration: 1h}\n",
        '    - {id: w, type: wait_signal@1, signal: reply, correlation: "${trigger.id}"}\n',
        "    - {id: w, type: approval@1, assignees: {groups: [r]}, outcomes: [ok]}\n",
        "    - id: t\n      type: try@1\n      steps: [{id: w, type: wait@1, duration: 1h}]\n",
    ],
)
def test_with_the_delegation_every_waiting_step_is_allowed(step: str) -> None:
    text = with_steps(step, run_as=PERSON)
    assert "FLOW-IDENTITY-CALLER-WAITING" in _codes(text)
    assert _codes(text, DELEGATED) == []


def test_with_the_delegation_the_step_timeouts_are_not_bounded_by_a_section() -> None:
    steps = "".join(f"    - {{id: s{i}, type: set@1, values: {{}}}}\n" for i in range(5))
    text = with_steps(steps, run_as=PERSON)
    assert _codes(text) == ["FLOW-IDENTITY-SECTION-TOO-LONG"]
    report = validate_text(text, DELEGATED)
    assert report.ok and report.warnings == []


@pytest.mark.parametrize(
    "step",
    [
        "    - id: rows\n      type: batch@1\n      items: '${trigger.data.rows}'\n"
        "      steps: [{id: x, type: set@1, values: {}}]\n",
        "    - {id: child, type: subflow@1, workflow: other, channel: stable}\n",
    ],
)
def test_batches_and_subflows_stay_refused_in_a_person_run(step: str) -> None:
    """Their runs would need the person's delegation handed on; that is not
    part of ADR 0137."""
    assert "FLOW-IDENTITY-CALLER-WAITING" in _codes(with_steps(step, run_as=PERSON), DELEGATED)


def test_the_other_identity_rules_stay_with_the_delegation() -> None:
    service = (
        "    - id: later\n      type: block@1\n      as: service\n"
        "      steps: [{id: tidy, type: set@1, values: {}}]\n"
    )
    # A service section still needs a declared account and comes last.
    assert _codes(with_steps(service, run_as=PERSON), DELEGATED) == [
        "FLOW-IDENTITY-SERVICE-IDENTITY"
    ]
    after = service + "    - {id: again, type: set@1, values: {}}\n"
    assert "FLOW-IDENTITY-SECTION-ORDER" in _codes(
        with_steps(after, run_as="{mode: caller, identity: svc-flow-demo}"), DELEGATED
    )
    # A person's webhook never starts a service run (no fallback, FLO-28-A4).
    assert "FLOW-IDENTITY-WEBHOOK-PERSON" in _codes(with_steps(SMOKE, triggers=WEBHOOK), DELEGATED)
    # A schedule still needs a service account (FLO-28-A2).
    schedule = "    - {id: tick, type: schedule/cron@1, cron: '0 6 * * *'}\n"
    assert "FLOW-SCHEDULE-NO-SA" in _codes(
        with_steps("    - {id: a, type: set@1, values: {}}\n", run_as=PERSON, triggers=schedule),
        DELEGATED,
    )


def test_the_setting_comes_from_the_installation_not_from_the_definition() -> None:
    """A definition cannot claim the delegation: there is no field for it."""
    text = with_steps(SMOKE, run_as="{mode: caller, delegated: true}", triggers=WEBHOOK)
    codes = _codes(text, DELEGATED)
    assert codes and all(c.startswith("FLOW-SCHEMA") for c in codes)
