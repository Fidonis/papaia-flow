"""Knowledge lookup steps (review panel item 6, decisions C3, C4, C7; ADR 0070, ADR 0072)."""

from __future__ import annotations

import pytest

from papaia_flow_definition.validator import ValidatorSettings, validate_text

LOCATE = (
    "    - {id: locate, type: mcp@1, server: KnowledgeMap, tool: find_knowledge_source,\n"
    "       input: {need: Wartungsvertrag, domain: sales, k: 2}}\n"
)
LOOKUP = (
    "    - id: lookup\n"
    "      type: mcp@1\n"
    '      server: "${steps.locate.output.sources[0].access[0].target}"\n'
    '      tool: "${steps.locate.output.sources[0].access[0].key_tools[0]}"\n'
    "{allow}"
    "      input: {query: Wartungsvertrag}\n"
)


def _doc(steps: str, run_as: str = "{mode: caller}") -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: case, folder: demo}\n"
        "spec:\n"
        "  data_class: internal\n"
        f"  run_as: {run_as}\n"
        "  triggers:\n"
        "    - {id: start, type: manual@1}\n"
        "  steps:\n" + steps
    )


def _issues(text: str, settings: ValidatorSettings | None = None) -> list[tuple[str, str]]:
    return [(i.code, i.path) for i in validate_text(text, settings).issues]


SERVICE = "{mode: service, identity: svc-flow-demo}"


def test_lookup_in_a_caller_run_passes() -> None:
    allow = "      allow: [Wiki/search_pages, Paperless/search_documents]\n"
    assert _issues(_doc(LOCATE + LOOKUP.replace("{allow}", allow))) == []


def test_map_lookup_in_a_service_run_is_refused() -> None:
    assert _issues(_doc(LOCATE, SERVICE)) == [("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/0")]


def test_map_lookup_in_a_service_block_of_a_caller_run_is_refused() -> None:
    steps = "    - id: b\n      type: block@1\n      as: service\n      steps:\n" + "".join(
        "    " + line + "\n" for line in LOCATE.splitlines()
    )
    text = _doc(steps, run_as="{mode: caller, identity: svc-flow-demo}")
    assert _issues(text) == [("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/0/steps/0")]


def test_service_principals_of_the_map_lift_the_rule() -> None:
    """C3: once the map accepts per-workflow service principals (KM-P04 to KM-P07)."""
    settings = ValidatorSettings(knowledge_service_principals=True)
    assert _issues(_doc(LOCATE, SERVICE), settings) == []


def test_other_installation_name_of_the_map() -> None:
    settings = ValidatorSettings(knowledge_servers=frozenset({"Wissen"}))
    steps = LOCATE.replace("KnowledgeMap", "Wissen")
    assert _issues(_doc(steps, SERVICE), settings) == [
        ("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/0")
    ]
    assert _issues(_doc(LOCATE, SERVICE), settings) == []


def test_runs_report_no_outcome_to_the_map() -> None:
    """C4: feedback reaches the map offline, never from a run."""
    steps = (
        "    - {id: fb, type: mcp@1, server: KnowledgeMap, tool: report_outcome,\n"
        "       input: {need: x, source_id: y, outcome: answered}}\n"
    )
    assert _issues(_doc(steps)) == [("FLOW-KNOWLEDGE-NO-FEEDBACK", "/spec/steps/0/tool")]


def test_dynamic_target_needs_pinned_sources() -> None:
    """C7: the sources a run may reach are fixed at release."""
    assert _issues(_doc(LOCATE + LOOKUP.replace("{allow}", ""))) == [
        ("FLOW-MCP-UNPINNED", "/spec/steps/1")
    ]


@pytest.mark.parametrize("entry", ["Wiki", "${env.server}/search", "Wiki/search/x", "/search"])
def test_pinned_source_is_a_literal_server_and_tool(entry: str) -> None:
    allow = f'      allow: ["{entry}"]\n'
    assert _issues(_doc(LOCATE + LOOKUP.replace("{allow}", allow))) == [
        ("FLOW-MCP-UNPINNED", "/spec/steps/1/allow/0")
    ]


def test_dynamic_step_that_may_reach_the_map_is_caller_only() -> None:
    """A pinned source on the map counts like a literal map step (ADR 0075)."""
    allow = "      allow: [Wiki/search_pages, KnowledgeMap/find_knowledge_source]\n"
    text = _doc(LOOKUP.replace("{allow}", allow).replace("steps.locate", "trigger"), SERVICE)
    assert _issues(text) == [("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/0/allow/1")]


def test_feedback_tool_of_the_map_is_refused_in_allow_too() -> None:
    allow = "      allow: [KnowledgeMap/report_outcome]\n"
    text = _doc(LOOKUP.replace("{allow}", allow).replace("steps.locate", "trigger"))
    assert _issues(text) == [("FLOW-KNOWLEDGE-NO-FEEDBACK", "/spec/steps/0/allow/0")]


def test_map_is_recognised_under_its_provider_name() -> None:
    steps = LOCATE.replace("server: KnowledgeMap", "server: knowledgemap")
    assert _issues(_doc(steps, SERVICE)) == [("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/0")]


def test_t21_lookup_as_a_service_account_is_refused_at_the_check() -> None:
    """T21, FLO-46-A3, FL-33: the map answers persons only. A workflow that
    would look up as its declared service account (FLOW-018) is refused when
    it is checked, in plain words, never at run time; as the person it passes."""
    as_account = "{mode: service, identity: svc-flow-d1}"
    report = validate_text(_doc(LOCATE, as_account))
    assert [(i.code, i.path) for i in report.issues] == [
        ("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/0")
    ]
    assert "person" in report.issues[0].message
    assert validate_text(_doc(LOCATE)).issues == []
