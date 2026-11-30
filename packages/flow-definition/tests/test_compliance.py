"""Compliance fields of a workflow (review panel items 7 and 16, ADR 0073)."""

from __future__ import annotations

import pytest

from papaia_flow_definition.compliance import (
    MANDATORY_FORBIDDEN_PURPOSES,
    Codetermination,
    PolicyError,
    route,
)
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidatorSettings, validate_text

COMPLETE = (
    "{purpose: Rechnungen prüfen, legal_basis: contract, data_subjects: [suppliers],"
    " retention: {class: buchungsbeleg}, ai_act: not_ai}"
)
APPROVAL = "    - {id: ok, type: approval@1, assignees: {groups: [reviewer]}, outcomes: [ok]}\n"
LLM = "    - id: summary\n      type: llm@1\n      model: small\n      prompt: Fasse zusammen.\n"


def _doc(data_class: str, compliance: str | None, steps: str | None = None) -> str:
    block = f"  compliance: {compliance}\n" if compliance is not None else ""
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: case, folder: demo}\n"
        "spec:\n"
        f"  data_class: {data_class}\n"
        f"{block}"
        "  run_as: {mode: service, identity: svc-flow-demo}\n"
        "  triggers:\n"
        "    - {id: start, type: manual@1}\n"
        "  steps:\n" + (steps or "    - {id: a, type: set@1, values: {x: 1}}\n")
    )


def _codes(
    text: str, *, release: bool = False, policy: Codetermination | None = None
) -> tuple[list[str], list[str]]:
    settings = ValidatorSettings(release=release, codetermination=policy or Codetermination())
    r = validate_text(text, settings)
    return [i.code for i in r.issues], [w.code for w in r.warnings]


def _with(extra: str, data_class: str = "personal", steps: str | None = None) -> str:
    """COMPLETE plus ``extra`` fields (``extra`` replaces fields of the same name)."""
    fields = dict(part.split(": ", 1) for part in _split(COMPLETE[1:-1]))
    for part in _split(extra):
        key, value = part.split(": ", 1)
        fields[key] = value
    return _doc(data_class, "{" + ", ".join(f"{k}: {v}" for k, v in fields.items()) + "}", steps)


def _split(text: str) -> list[str]:
    """Split flow-mapping entries at top-level commas."""
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += ch in "[{"
        depth -= ch in "]}"
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


# -- base fields -----------------------------------------------------------------------


def test_complete_fields_pass_also_at_release() -> None:
    assert _codes(_doc("personal", COMPLETE), release=True) == ([], [])


def test_fields_are_optional_without_personal_data() -> None:
    assert _codes(_doc("internal", None), release=True) == ([], [])


@pytest.mark.parametrize(
    "compliance",
    [None, "{purpose: x}", "{legal_basis: contract}"],
    ids=["none", "basis", "purpose"],
)
def test_missing_statements_warn_while_editing_and_block_the_release(
    compliance: str | None,
) -> None:
    assert _codes(_doc("personal", compliance)) == ([], ["FLOW-COMPLIANCE-MISSING"])
    assert _codes(_doc("personal", compliance), release=True) == (
        ["FLOW-COMPLIANCE-MISSING"],
        [],
    )


def test_missing_lists_every_absent_field() -> None:
    report = validate_text(_doc("personal", "{purpose: x}"))
    assert report.warnings[0].message.endswith("legal_basis, data_subjects, retention")


def test_not_personal_contradicts_a_personal_data_class() -> None:
    issues, _ = _codes(_with("legal_basis: not_personal"))
    assert issues == ["FLOW-COMPLIANCE-BASIS-CONFLICT"]


@pytest.mark.parametrize(
    ("extra", "needed"),
    [
        ("legal_basis: legal_obligation", "legal_reference: § 147 AO"),
        ("legal_basis: public_task", "legal_reference: Art. 4 BayDSG"),
        ("legal_basis: legitimate_interests", "balancing_reference: DS-2026-14"),
        ("legal_basis: consent", "consent_reference: CRM consent log"),
    ],
    ids=["obligation", "public-task", "interests", "consent"],
)
def test_bases_that_need_a_reference(extra: str, needed: str) -> None:
    assert _codes(_with(extra), release=True)[0] == ["FLOW-COMPLIANCE-REFERENCE-MISSING"]
    assert _codes(_with(f"{extra}, {needed}"), release=True) == ([], [])


def test_consent_of_employees_is_advised_against_even_at_release() -> None:
    text = _with(
        "legal_basis: consent, consent_reference: HR file, data_subjects: [employees],"
        " purpose_category: training_overview_aggregated",
        "employee",
    )
    assert _codes(text, release=True) == ([], ["FLOW-COMPLIANCE-CONSENT-EMPLOYMENT"])


def test_section_26_bdsg_alone_is_advised_against() -> None:
    text = _with(
        "legal_basis: contract, legal_reference: '§ 26 Abs. 1 Satz 1 BDSG'",
    )
    assert _codes(text, release=True) == ([], ["FLOW-COMPLIANCE-BDSG26"])


def test_employees_need_the_employee_class() -> None:
    issues, _ = _codes(_with("data_subjects: [employees]"))
    assert issues == ["FLOW-COMPLIANCE-SUBJECTS-CLASS"]


# -- Art. 9 ------------------------------------------------------------------------------


def test_special_categories_need_a_condition() -> None:
    assert _codes(_doc("special", COMPLETE), release=True)[0] == [
        "FLOW-COMPLIANCE-SPECIAL-CONDITION",
        "FLOW-COMPLIANCE-DPIA-MISSING",
    ]


def test_condition_without_special_class_is_an_error() -> None:
    issues, _ = _codes(_with("special_condition: health_care"))
    assert issues == ["FLOW-COMPLIANCE-SPECIAL-CONDITION"]


@pytest.mark.parametrize(
    ("condition", "reference", "ok"),
    [
        ("health_care", "", False),
        ("health_care", ", legal_reference: '§ 22 (1) no. 1 b BDSG'", True),
        ("explicit_consent", "", False),
        ("explicit_consent", ", consent_reference: Einwilligungen 2026", True),
        ("legal_claims", "", True),
    ],
)
def test_special_conditions_and_their_references(condition: str, reference: str, ok: bool) -> None:
    text = _with(
        f"special_condition: {condition}{reference}, dpia: {{status: done, reference: DSFA-7}}",
        "special",
    )
    issues = _codes(text, release=True)[0]
    assert issues == ([] if ok else ["FLOW-COMPLIANCE-REFERENCE-MISSING"])


# -- Art. 22 -----------------------------------------------------------------------------

DPIA = "dpia: {status: done, reference: DSFA-3}"


def test_automated_decision_without_person_step_needs_an_exception() -> None:
    text = _with(f"automated_decision: {{legal_effect: true}}, {DPIA}")
    assert _codes(text, release=True)[0] == ["FLOW-COMPLIANCE-AUTOMATED-DECISION"]
    with_person = _with(
        f"automated_decision: {{legal_effect: true}}, {DPIA}",
        steps="    - {id: a, type: set@1, values: {x: 1}}\n" + APPROVAL,
    )
    assert _codes(with_person, release=True) == ([], [])


def test_administrative_act_by_law_needs_the_provision() -> None:
    bare = _with(f"automated_decision: {{legal_effect: true, exception: law}}, {DPIA}")
    assert _codes(bare, release=True)[0] == ["FLOW-COMPLIANCE-REFERENCE-MISSING"]
    named = _with(
        "automated_decision: {legal_effect: true, exception: law,"
        f" reference: '§ 35a VwVfG, § 155 (4) AO'}}, {DPIA}"
    )
    assert _codes(named, release=True) == ([], [])


def test_special_categories_allow_no_contract_exception() -> None:
    text = _with(
        "automated_decision: {legal_effect: true, exception: contract},"
        f" special_condition: legal_claims, {DPIA}",
        "special",
    )
    assert _codes(text)[0] == ["FLOW-COMPLIANCE-AUTOMATED-DECISION"]


# -- Art. 35 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        "data_subjects: [children]",
        "automated_decision: {legal_effect: true, exception: contract}",
    ],
    ids=["children", "automated"],
)
def test_dpia_triggers(extra: str) -> None:
    assert _codes(_with(extra), release=True)[0] == ["FLOW-COMPLIANCE-DPIA-MISSING"]
    negative = _with(f"{extra}, dpia: {{status: not_required, reference: Schwellwert 2026-3}}")
    assert _codes(negative, release=True) == ([], [])


def test_language_model_with_employee_data_triggers_the_dpia() -> None:
    text = _with(
        "data_subjects: [employees], purpose_category: shift_coverage_aggregated, ai_act: minimal",
        "employee",
        LLM,
    )
    assert _codes(text, release=True)[0] == ["FLOW-COMPLIANCE-DPIA-MISSING"]


# -- transfers ---------------------------------------------------------------------------


def test_third_country_needs_a_mechanism() -> None:
    bare = _with("transfers: {third_country: true, countries: [US]}")
    assert _codes(bare, release=True)[0] == ["FLOW-COMPLIANCE-TRANSFER-MECHANISM"]
    named = _with("transfers: {third_country: true, mechanism: adequacy, countries: [US]}")
    assert _codes(named, release=True) == ([], [])


# -- Regulation (EU) 2024/1689 --------------------------------------------------------------


def test_prohibited_practice_is_refused() -> None:
    issues, _ = _codes(_doc("internal", "{ai_act: prohibited}"))
    assert issues == ["FLOW-COMPLIANCE-PROHIBITED"]


@pytest.mark.parametrize(
    "compliance",
    ["{ai_act: high_risk}", "{ai_act: minimal, annex_iii_area: employment}"],
    ids=["area-missing", "area-without-high-risk"],
)
def test_annex_iii_area_goes_with_high_risk(compliance: str) -> None:
    assert "FLOW-COMPLIANCE-ANNEX-AREA" in _codes(_doc("internal", compliance))[0]


def test_high_risk_needs_a_person_step_and_an_impact_assessment() -> None:
    bare = _doc("internal", "{ai_act: high_risk, annex_iii_area: education}")
    assert _codes(bare, release=True)[0] == [
        "FLOW-COMPLIANCE-DPIA-MISSING",
        "FLOW-COMPLIANCE-HUMAN-OVERSIGHT",
    ]
    full = _doc(
        "internal",
        "{ai_act: high_risk, annex_iii_area: education, dpia: {status: done, reference: D-1}}",
        "    - {id: a, type: set@1, values: {x: 1}}\n" + APPROVAL,
    )
    assert _codes(full, release=True) == ([], [])


def test_language_model_step_needs_an_ai_act_category() -> None:
    assert _codes(_doc("internal", None, LLM)) == ([], ["FLOW-COMPLIANCE-CATEGORY-MISSING"])
    assert _codes(_doc("internal", None, LLM), release=True)[0] == [
        "FLOW-COMPLIANCE-CATEGORY-MISSING"
    ]
    assert _codes(_doc("internal", "{ai_act: minimal}", LLM)) == ([], [])


def test_not_ai_contradicts_a_language_model_step() -> None:
    issues, _ = _codes(_doc("internal", "{ai_act: not_ai}", LLM))
    assert issues == ["FLOW-COMPLIANCE-CATEGORY-CONFLICT"]


def test_transparency_needs_the_disclosure() -> None:
    assert _codes(_doc("internal", "{ai_act: transparency}", LLM), release=True)[0] == [
        "FLOW-COMPLIANCE-DISCLOSURE"
    ]
    told = _doc("internal", "{ai_act: transparency, ai_disclosure: true}", LLM)
    assert _codes(told, release=True) == ([], [])


# -- retention ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "retention",
    ["{class: custom}", "{class: default, years: 3}", "{class: aktenplan}"],
    ids=["custom-without-years", "years-without-custom", "aktenplan-without-reference"],
)
def test_retention_details(retention: str) -> None:
    issues, _ = _codes(_doc("internal", f"{{retention: {retention}}}"))
    assert issues == ["FLOW-COMPLIANCE-RETENTION"]


def test_retention_out_of_range_is_a_schema_error() -> None:
    issues, _ = _codes(_doc("internal", "{retention: {class: custom, years: 31}}"))
    assert issues and all(not c.startswith("FLOW-COMPLIANCE") for c in issues)


# -- co-determination --------------------------------------------------------------------

POLICY = Codetermination(
    enabled=True,
    allowed=frozenset({"absence_statistics_aggregated"}),
    case_by_case=frozenset({"workforce_planning"}),
    forbidden=MANDATORY_FORBIDDEN_PURPOSES | {"behaviour_monitoring"},
)
EMPLOYEE = (
    "{{purpose: x, legal_basis: contract, data_subjects: [employees],"
    " retention: {{class: default}}{extra}}}"
)


def _employee(extra: str = "", steps: str | None = None) -> str:
    return _doc("employee", EMPLOYEE.format(extra=extra), steps)


@pytest.mark.parametrize("purpose", sorted(MANDATORY_FORBIDDEN_PURPOSES))
def test_studio_floor_is_forbidden_without_any_policy(purpose: str) -> None:
    issues, _ = _codes(_employee(f", purpose_category: {purpose}"))
    assert issues == ["FLOW-COMPLIANCE-PURPOSE-FORBIDDEN"]


def test_installation_forbidden_purpose() -> None:
    text = _employee(", purpose_category: behaviour_monitoring")
    assert _codes(text, policy=POLICY)[0] == ["FLOW-COMPLIANCE-PURPOSE-FORBIDDEN"]
    assert _codes(text)[0] == []


def test_employee_data_needs_a_purpose_category_at_release() -> None:
    assert _codes(_employee()) == ([], ["FLOW-COMPLIANCE-PURPOSE-CATEGORY"])
    assert _codes(_employee(), release=True)[0] == ["FLOW-COMPLIANCE-PURPOSE-CATEGORY"]


def _route(text: str, policy: Codetermination, *, llm: bool = False) -> str:
    return route(load(text).data["spec"], policy, llm=llm)


@pytest.mark.parametrize(
    ("purpose", "llm", "expected"),
    [
        ("absence_statistics_aggregated", False, "info"),
        ("absence_statistics_aggregated", True, "approval"),
        ("workforce_planning", False, "approval"),
        ("something_new", False, "approval"),
        ("employee_scoring", False, "forbidden"),
    ],
)
def test_route_follows_studio(purpose: str, llm: bool, expected: str) -> None:
    assert _route(_employee(f", purpose_category: {purpose}"), POLICY, llm=llm) == expected


def test_route_without_works_council_or_employee_data() -> None:
    text = _employee(", purpose_category: workforce_planning")
    assert _route(text, Codetermination()) == "not_required"
    assert _route(_doc("personal", COMPLETE), POLICY) == "not_required"
    assert _route(_employee(", purpose_category: employee_ranking"), Codetermination()) == (
        "forbidden"
    )


def test_high_risk_in_employment_always_needs_the_works_council() -> None:
    text = _employee(
        ", purpose_category: absence_statistics_aggregated, ai_act: high_risk,"
        " annex_iii_area: employment"
    )
    assert _route(text, POLICY) == "approval"


def test_policy_floor_and_consistency() -> None:
    with pytest.raises(PolicyError, match="must include"):
        Codetermination(forbidden=frozenset({"employee_ranking"}))
    with pytest.raises(PolicyError, match="only one category"):
        Codetermination(allowed=frozenset({"x"}), case_by_case=frozenset({"x"}))
    with pytest.raises(PolicyError, match="unknown keys"):
        Codetermination.from_mapping({"feed": True})
    loaded = Codetermination.from_mapping(
        {"enabled": True, "allowed": ["a"], "forbidden": sorted(MANDATORY_FORBIDDEN_PURPOSES)}
    )
    assert loaded.enabled and loaded.category_of("a") == "allowed"
