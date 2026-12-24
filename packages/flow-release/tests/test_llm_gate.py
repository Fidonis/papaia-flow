"""Release gate of language-model steps: lock pins, suite model routes, test
set checks, gate and drift (roadmap item 15, FA-06, SE-50, SE-70, DS-06;
ADR 0083, ADR 0084)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from papaia_flow_definition.strict_yaml import load
from papaia_flow_release import evaluation as ev
from papaia_flow_release.drift import detect
from papaia_flow_release.environment import Environment
from papaia_flow_release.lock import LockFile, build, effective_budget
from papaia_flow_release.risk import classify
from papaia_flow_release.routes import (
    CLASS,
    FORBIDDEN,
    PRESETS,
    UNKNOWN,
    RoutePolicy,
    RoutePolicyError,
    check_floors,
    policy_from,
)
from release_cases import registry

LOCAL = {"alias": "local-small", "location": "local", "max_class": "professional_secret"}
EU = {"alias": "eu-large", "location": "eu", "max_class": "confidential"}
WORLD = {"alias": "world", "location": "third_country", "max_class": "public"}

STEP = """\
    - id: classify
      type: llm@1
      model: {model}
      system: "Classify the request."
      input: {text: "${trigger.data.text}"}
      output_schema:
        type: object
        required: [intent]
        properties: {intent: {enum: [offer, question]}}
      tests:
        min_pass: 0.5
        cases:
          - input: {text: "Offer for 20 chairs, please."}
            expect: {schema: true, fields: {intent: offer}}
          - input: {text: "When do you open?"}
            expect: {schema: true, fields: {intent: question}}
"""


def definition(
    model: str = "local-small",
    data_class: str = "personal",
    *,
    title: str = "Case",
    extra: str = "",
    step: str = STEP,
) -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        f"metadata: {{name: gate-case, folder: ops, title: {title}}}\n"
        "spec:\n"
        f"  data_class: {data_class}\n"
        f"{extra}"
        "  run_as: {mode: service, identity: svc-flow-sa}\n"
        "  triggers:\n"
        "    - {id: go, type: api@1}\n"
        "  steps:\n" + step.replace("{model}", model)
    )


def env(
    preset: str = "midsize", models: tuple[dict[str, str], ...] = (LOCAL, EU, WORLD)
) -> Environment:
    return Environment(
        "production",
        model_routes=policy_from({"preset": preset, "models": list(models)}),
        llm_budget={"run_tokens": 8000, "period_tokens": 100_000, "period": "month"},
    )


def lock_of(text: str, environment: Environment | None = None) -> dict[str, Any]:
    result = build(text, registry(), environment or env())
    assert result.issues == [], result.issues
    assert result.lock is not None
    return result.lock.to_dict()


# -- suite model routes ------------------------------------------------------------


def test_default_policy_is_local_only_and_knows_no_route() -> None:
    """SE-70: LLM local by default."""
    policy = RoutePolicy()
    assert not policy.relaxed
    assert policy.refusal("local-small", "public") == UNKNOWN
    assert set(policy.routing.values()) == {("local",)}


@pytest.mark.parametrize(
    ("model", "data_class", "reason"),
    [
        ("local-small", "professional_secret", ""),
        ("eu-large", "confidential", ""),
        ("eu-large", "special", FORBIDDEN),  # T-54, SE-50: special only local
        ("world", "public", ""),
        ("world", "internal", FORBIDDEN),  # third country only for public
        ("eu-large", "unknown-class", FORBIDDEN),  # SE-50: unknown is highest
        ("missing", "public", UNKNOWN),
    ],
)
def test_midsize_routes_by_data_class(model: str, data_class: str, reason: str) -> None:
    assert env().model_routes.refusal(model, data_class) == reason


def test_max_class_of_a_route_caps_the_class() -> None:
    policy = policy_from({"preset": "midsize", "models": [{**EU, "max_class": "internal"}]})
    assert policy.refusal("eu-large", "internal") == ""
    assert policy.refusal("eu-large", "personal") == CLASS


def test_a_class_above_the_alias_is_refused_at_the_check() -> None:
    """FLO-45-A8: a workflow of a class above the route of its alias is
    refused when it is checked, with its own code, not when it runs."""
    capped = env(models=(LOCAL, {**EU, "max_class": "internal"}))
    result = build(definition(model="eu-large"), registry(), capped)
    assert [(i.code, i.path) for i in result.issues] == [
        ("FLOW-MODEL-CLASS", "/spec/steps/0/model")
    ]
    assert "internal" in result.issues[0].message


@pytest.mark.parametrize("name", sorted(PRESETS))
def test_every_shipped_preset_keeps_the_floors(name: str) -> None:
    check_floors(PRESETS[name])


@pytest.mark.parametrize(
    "routing",
    [
        {"special": ["local", "eu"]},  # DS-06
        {"personal": ["local", "eu", "third_country"]},
        {"public": ["local"], "internal": ["local", "eu"]},  # not monotonic
    ],
)
def test_a_policy_below_the_floors_is_refused(routing: dict[str, list[str]]) -> None:
    table = {k: list(v) for k, v in PRESETS["midsize"].items()} | routing
    with pytest.raises(RoutePolicyError):
        policy_from({"routing": table})


@pytest.mark.parametrize(
    "data",
    [
        {"preset": "lavish"},
        {"models": [{"alias": "x", "location": "moon", "max_class": "public"}]},
        {"models": [{"alias": "x", "location": "local", "max_class": "secret"}]},
        {"models": [LOCAL, LOCAL]},
    ],
)
def test_malformed_policies_are_refused(data: dict[str, Any]) -> None:
    with pytest.raises(RoutePolicyError):
        policy_from(data)


def test_relaxation_is_visible() -> None:
    assert env().model_routes.relaxed
    assert env().model_routes.digest != env("local").model_routes.digest


# -- lock pins -----------------------------------------------------------------------


def test_lock_pins_prompt_route_and_test_set() -> None:
    lock = lock_of(definition())
    entry = lock["llm"]["steps"]["/spec/steps/0"]
    assert entry["model"] == "local-small"
    assert entry["route"]["location"] == "local"
    assert entry["route"]["digest"].startswith("sha256:")
    assert entry["prompt"].startswith("sha256:")
    assert entry["tests"].startswith("sha256:")
    assert (entry["cases"], entry["min_pass"], entry["dynamic"]) == (2, 0.5, False)
    assert lock["llm"]["budget"] == {
        "run_tokens": 8000,
        "period_tokens": 100_000,
        "period": "month",
    }


def test_lock_without_llm_step_has_no_llm_component() -> None:
    text = definition(step="    - {id: n, type: notify@1, to: {groups: [r]}, text: x}\n")
    assert "llm" not in lock_of(text)
    assert LockFile.from_dict(lock_of(definition())).llm


def test_prompt_change_changes_the_prompt_pin() -> None:
    a = lock_of(definition())["llm"]["steps"]["/spec/steps/0"]
    b = lock_of(definition().replace("Classify the request.", "Classify it."))
    assert b["llm"]["steps"]["/spec/steps/0"]["prompt"] != a["prompt"]


def test_unknown_route_is_pinned_as_none() -> None:
    entry = lock_of(definition(model="unlisted"))["llm"]["steps"]["/spec/steps/0"]
    assert entry["route"] is None


def test_llm_step_without_a_model_gateway_is_a_release_issue() -> None:
    """FLO-24-A2: without a model gateway the check refuses, not the run."""
    result = build(definition(), registry(), replace(env(), model_gateway=False))
    assert [(i.code, i.path) for i in result.issues] == [
        ("FLOW-REL-MODEL-NOT-CONFIGURED", "/spec/steps/0")
    ]
    assert result.lock is None
    # A listed route does not help: nothing would be called.
    assert build(definition(), registry(), env()).issues == []


def test_a_workflow_without_llm_step_needs_no_model_gateway() -> None:
    text = definition(step="    - {id: n, type: notify@1, to: {groups: [r]}, text: x}\n")
    assert build(text, registry(), replace(env(), model_gateway=False)).issues == []


def test_forbidden_route_is_a_release_issue() -> None:
    """FA-06: a class `personal` run never reaches a model not allowed for it."""
    result = build(definition(model="world"), registry(), env())
    assert [(i.code, i.path) for i in result.issues] == [
        ("FLOW-REL-MODEL-ROUTE-FORBIDDEN", "/spec/steps/0/model")
    ]


def test_budget_is_capped_by_the_installation() -> None:
    extra = "  llm_budget: {run_tokens: 20000, period_tokens: 5000, period: day, run_cost: 2}\n"
    budget = lock_of(definition(extra=extra))["llm"]["budget"]
    assert budget == {"run_tokens": 8000, "period_tokens": 5000, "run_cost": 2, "period": "day"}
    assert effective_budget(None, None) == {"period": "month"}


# -- evaluation key, checks and gate ---------------------------------------------------


def test_cosmetic_change_keeps_the_evaluation_key() -> None:
    a = ev.evaluation_key(lock_of(definition()))
    assert a is not None
    assert ev.evaluation_key(lock_of(definition(title="Other title"))) == a
    changed = definition().replace("min_pass: 0.5", "min_pass: 1")
    assert ev.evaluation_key(lock_of(changed)) != a
    assert ev.evaluation_key(lock_of(definition(model="eu-large"))) != a
    assert ev.evaluation_key({"llm": {}}) is None


SCHEMA = {"type": "object", "required": ["intent"], "properties": {"intent": {"enum": ["a"]}}}


@pytest.mark.parametrize(
    ("expect", "answer", "failed"),
    [
        ({"schema": True}, {"text": "{}", "data": {"intent": "a"}}, ""),
        ({"schema": True}, {"text": "x", "data": None}, "schema"),
        ({"schema": True}, {"text": "{}", "data": {"intent": "b"}}, "schema"),
        ({"contains": ["Offer"]}, {"text": "an offer"}, ""),
        ({"contains": ["offer"]}, {"text": "a question"}, "contains"),
        ({"excludes": ["offer"]}, {"text": "An OFFER"}, "excludes"),
        ({"equals": "yes"}, {"text": " yes \n"}, ""),
        ({"equals": {"intent": "a"}}, {"text": "", "data": {"intent": "a"}}, ""),
        ({"fields": {"intent": "a"}}, {"text": "", "data": {"intent": "b"}}, "fields"),
        ({"fields": {"intent": "a"}}, {"text": "a"}, "fields"),
    ],
)
def test_checks_of_a_case(expect: dict[str, Any], answer: dict[str, Any], failed: str) -> None:
    assert ev.check(expect, answer, SCHEMA) == failed


def test_pass_share() -> None:
    assert ev.passed([True, False], 0.5)
    assert not ev.passed([True, False], 1)
    assert not ev.passed([], 0)


def test_gate_codes() -> None:
    good = lock_of(definition())
    passed = {"state": "passed", "standin": False}
    assert ev.refusal({"llm": {}}, None) == ""
    assert ev.refusal(good, passed) == ""
    assert ev.refusal(good, None) == ev.EVALUATION_REQUIRED
    assert ev.refusal(good, {"state": "failed"}) == ev.EVALUATION_REQUIRED
    assert ev.refusal(good, {"state": "passed", "standin": True}) == ev.EVALUATION_STANDIN
    assert ev.refusal(good, {"state": "passed", "standin": True}, accept_standin=True) == ""
    unknown = lock_of(definition(model="unlisted"))
    assert ev.refusal(unknown, passed) == ev.ROUTE_UNKNOWN
    dynamic = lock_of(
        definition().replace("Classify the request.", "Classify ${trigger.data.text}")
    )
    assert ev.refusal(dynamic, passed) == ev.PROMPT_DYNAMIC
    untested = lock_of(definition().split("      tests:\n")[0] + "\n")
    assert ev.refusal(untested, passed) == ev.TESTSET_MISSING


# -- drift and risk ------------------------------------------------------------------


def test_route_change_is_drift() -> None:
    lock = LockFile.from_dict(lock_of(definition()))
    assert detect(lock, registry(), env()).ok
    moved = env(models=({**LOCAL, "location": "eu"}, EU))
    report = detect(lock, registry(), moved)
    assert [(e.component, e.key, e.reason) for e in report.entries] == [
        ("llm", "/spec/steps/0", "model route changed")
    ]
    assert report.affected_steps == ["/spec/steps/0"]
    gone = detect(lock, registry(), env(models=(EU,)))
    assert gone.entries[0].reason == "model route no longer listed"


def test_an_llm_step_is_never_self_approved() -> None:
    """ADR 0083: level G has no reviewer, so an llm step lifts it to T."""
    text = definition(data_class="internal").replace(
        "  run_as: {mode: service, identity: svc-flow-sa}\n", "  run_as: {mode: caller}\n"
    )
    assessment = classify(load(text).data, ["llm:local-small"], private_folder=True)
    assert assessment.level == "T"
    assert "llm_step" in assessment.reasons


def test_the_company_memory_is_pinned_and_needs_a_test_set_run_of_its_own() -> None:
    """ADR 0217: the lock names it when it is on; off leaves the pins of an
    earlier release as they are."""
    on = STEP.replace("model: {model}", "model: {model}\n      company_memory: true")
    off = on.replace("company_memory: true", "company_memory: false")
    before = lock_of(definition())
    pinned = lock_of(definition(step=on))
    assert pinned["llm"]["steps"]["/spec/steps/0"]["company_memory"] is True
    assert ev.evaluation_key(pinned) != ev.evaluation_key(before)
    assert lock_of(definition(step=off))["llm"] == before["llm"]
    assert "company_memory" not in before["llm"]["steps"]["/spec/steps/0"]
