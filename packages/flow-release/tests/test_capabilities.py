"""Capability list of a definition (AR-12, R5, SE-58)."""

from __future__ import annotations

import dataclasses

import pytest

from papaia_flow_release.capabilities import derive
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_release.lock import build
from release_cases import descriptor, environment, fixture, registry

R3_EXPECTED = [
    "connection:helpdesk-db:read",
    "llm:model-small:data",
    "tool:schedule/cron:read",
    "tool:sql/query:read",
]
A5_EXPECTED = [
    "connection:invoice-share:write",
    "tool:files/move_file:write",
    "tool:files/new_file:read",
]
# Part 1.7, X1, step 3 of the walkthrough.
X1_EXPECTED = [
    "connection:cmms-db:write",
    "connection:plc-halle2:read",
    "tool:opcua/datachange:read",
    "tool:sql/execute:write",
    "tool:sql/query:read",
]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("r3-schedule-digest.yaml", R3_EXPECTED),
        ("a5-file-intake.yaml", A5_EXPECTED),
        ("x1-machine-signal.yaml", X1_EXPECTED),
    ],
)
def test_expected_capability_lists(name: str, expected: list[str]) -> None:
    result = derive(fixture(name), registry(), environment())
    assert result.issues == []
    assert result.capabilities == expected


HEAD = """apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: t, folder: f}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-sa}
  triggers: [{id: go, type: manual@1}]
  steps:
"""


def caps(steps: str, **env: object) -> tuple[list[str], list[str]]:
    result = derive(HEAD + steps, registry(), environment(**env))
    return result.capabilities, [i.code for i in result.issues]


def test_llm_without_run_data_has_no_data_suffix() -> None:
    assert caps("    - {id: a, type: llm@1, model: fixed-model, prompt: hello}\n") == (
        ["llm:fixed-model"],
        [],
    )


def test_llm_with_trigger_data_is_marked() -> None:
    steps = "    - {id: a, type: llm@1, model: m, prompt: 'x ${trigger.data.text}'}\n"
    assert caps(steps)[0] == ["llm:m:data"]


def test_llm_model_from_unknown_variable_is_an_issue() -> None:
    assert caps("    - {id: a, type: llm@1, model: '${env.missing}'}\n")[1] == [
        "FLOW-REL-UNRESOLVED-VARIABLE"
    ]


def test_state_scope() -> None:
    steps = (
        "    - {id: a, type: state.get@1, scope: folder, key: k}\n"
        "    - {id: b, type: state.set@1, scope: workflow, key: k, value: 1}\n"
    )
    assert caps(steps) == (["state:folder", "state:workflow"], [])


def test_mcp_tool_uses_server_as_provider() -> None:
    # ADR 0075: the registry knows the server under its provider name.
    extra = descriptor("tickets_mcp", "open_ticket", effect="send")
    result = derive(
        HEAD + "    - {id: a, type: mcp@1, server: tickets-mcp, tool: open_ticket}\n",
        registry(extra),
        environment(),
    )
    assert result.capabilities == ["tool:tickets_mcp/open_ticket:send"]


def test_mcp_tool_unknown() -> None:
    assert caps("    - {id: a, type: mcp@1, server: s, tool: t}\n")[1] == [
        "FLOW-REL-UNKNOWN-CAPABILITY"
    ]


def test_builtin_steps_without_capability() -> None:
    steps = (
        "    - {id: a, type: notify@1, to: {groups: [r]}, text: hi}\n"
        "    - {id: b, type: artifact.put@1, content: x}\n"
        "    - {id: c, type: set@1, values: {x: 1}}\n"
    )
    assert caps(steps) == ([], [])


def test_unknown_provider_capability() -> None:
    assert caps("    - {id: a, type: nope/thing@1}\n")[1] == ["FLOW-REL-UNKNOWN-CAPABILITY"]


def test_unknown_major_version() -> None:
    assert caps("    - {id: a, type: sql/query@2, connection: helpdesk-db}\n")[1] == [
        "FLOW-REL-UNKNOWN-CAPABILITY"
    ]


def test_trigger_capability_used_as_step() -> None:
    assert caps("    - {id: a, type: schedule/cron@1}\n")[1] == ["FLOW-REL-KIND-MISMATCH"]


def test_action_capability_used_as_trigger() -> None:
    text = HEAD.replace("type: manual@1", "type: sql/query@1") + (
        "    - {id: a, type: set@1, values: {}}\n"
    )
    result = derive(text, registry(), environment())
    assert [i.code for i in result.issues] == ["FLOW-REL-KIND-MISMATCH"]


def test_unknown_connection() -> None:
    assert caps("    - {id: a, type: sql/query@1, connection: other}\n")[1] == [
        "FLOW-REL-UNKNOWN-CONNECTION"
    ]


def test_nested_and_compensation_steps_count() -> None:
    steps = (
        "    - id: t\n"
        "      type: try@1\n"
        "      steps:\n"
        "        - id: a\n"
        "          type: sql/execute@1\n"
        "          connection: cmms-db\n"
        "          compensate:\n"
        "            - {id: undo, type: tickets/create@1}\n"
        "      catch:\n"
        "        - {id: c, type: sql/query@1, connection: helpdesk-db}\n"
    )
    assert caps(steps) == (
        [
            "connection:cmms-db:write",
            "connection:helpdesk-db:read",
            "tool:sql/execute:write",
            "tool:sql/query:read",
            "tool:tickets/create:write",
        ],
        [],
    )


def test_read_and_send_on_one_connection_keep_both_non_read() -> None:
    extra = descriptor("sql", "notify", effect="send")
    steps = (
        "    - {id: a, type: sql/execute@1, connection: cmms-db}\n"
        "    - {id: b, type: sql/notify@1, connection: cmms-db}\n"
        "    - {id: c, type: sql/query@1, connection: cmms-db}\n"
    )
    result = derive(HEAD + steps, registry(extra), environment())
    assert [c for c in result.capabilities if c.startswith("connection:")] == [
        "connection:cmms-db:send",
        "connection:cmms-db:write",
    ]


def test_invalid_definition_is_reported_not_derived() -> None:
    result = derive("apiVersion: [", registry(), environment())
    assert result.capabilities == []
    assert result.issues
    assert result.issues[0].code.startswith("FLOW-")


def test_model_built_from_run_data_is_rejected() -> None:
    steps = "    - {id: a, type: llm@1, model: 'm-${trigger.data.size}'}\n"
    result = derive(HEAD + steps, registry(), environment())
    assert [(i.code, i.path) for i in result.issues] == [
        ("FLOW-REL-DYNAMIC-MODEL", "/spec/steps/0/model")
    ]
    assert result.issues[0].to_dict()["code"] == "FLOW-REL-DYNAMIC-MODEL"


def _bound(**binding: str) -> dict[str, ConnectionBinding]:
    return {"crm": ConnectionBinding("crm", "sql@1", "db.internal", **binding)}


def test_approved_connection_is_bound_to_its_provider() -> None:
    """SE-58, SE-93: a connection of provider sql is not usable by files."""
    step = "    - {id: a, type: files/move_file@1, connection: crm}\n"
    assert caps(step, connections=_bound(provider="sql", effect="write"))[1] == [
        "FLOW-REL-CONNECTION-PROVIDER"
    ]


def test_connection_effect_class_limits_the_step() -> None:
    """SE-58: one account per effect class; a reading connection does not write."""
    write = "    - {id: a, type: sql/execute@1, connection: crm}\n"
    read = "    - {id: a, type: sql/query@1, connection: crm}\n"
    assert caps(write, connections=_bound(provider="sql", effect="read"))[1] == [
        "FLOW-REL-CONNECTION-EFFECT"
    ]
    assert caps(read, connections=_bound(provider="sql", effect="write")) == (
        ["connection:crm:read", "tool:sql/query:read"],
        [],
    )
    assert caps(write, connections=_bound(provider="sql", effect="write"))[1] == []


def test_lock_names_the_effect_class_of_an_approved_connection() -> None:
    text = HEAD + "    - {id: a, type: sql/query@1, connection: crm}\n"
    result = build(text, registry(), environment(connections=_bound(provider="sql", effect="read")))
    assert result.lock is not None
    assert result.lock.connections["crm"]["effect"] == "read"
    plain = build(text, registry(), environment(connections=_bound()))
    assert plain.lock is not None
    assert "effect" not in plain.lock.connections["crm"]


def test_dynamic_mcp_step_lists_its_pinned_sources() -> None:
    """C7, ADR 0072: every source in ``allow`` is a capability of the release, so a
    new source is a change of behaviour and needs a release."""
    wiki = descriptor("wiki", "search_pages")
    docs = descriptor("paperless", "search_documents")
    steps = (
        "    - id: a\n      type: mcp@1\n"
        "      server: '${trigger.data.server}'\n      tool: '${trigger.data.tool}'\n"
        "      allow: [Wiki/search_pages, Paperless/search_documents]\n"
    )
    result = derive(HEAD + steps, registry(wiki, docs), environment())
    assert result.issues == []
    assert result.capabilities == [
        "tool:paperless/search_documents:read",
        "tool:wiki/search_pages:read",
    ]


def test_pinned_source_must_be_registered() -> None:
    steps = (
        "    - id: a\n      type: mcp@1\n"
        "      server: '${trigger.data.server}'\n      tool: search\n"
        "      allow: [Unknown/search]\n"
    )
    assert caps(steps)[1] == ["FLOW-REL-UNKNOWN-CAPABILITY"]


def test_a_failure_handler_is_a_capability_of_the_workflow() -> None:
    # ADR 0116: a release that adds or changes the handler shows it in the
    # capability difference.
    text = (
        HEAD.replace("  triggers:", "  on_failure: {workflow: tell-ops}\n  triggers:")
        + "    - {id: w, type: wait@1, duration: 1m}\n"
    )
    result = derive(text, registry(), environment())
    assert result.issues == []
    assert result.capabilities == ["workflow:tell-ops:on_failure"]


def test_an_urgent_notification_is_a_capability_of_the_workflow() -> None:
    # ADR 0119: an urgent message passes the quiet hours of a person; a
    # release that starts to send one shows it in the capability difference.
    step = "    - {id: tell, type: notify@1, to: {persons: [P-1]}, text: now%s}\n"
    assert caps(step % "") == ([], [])
    assert caps(step % ", urgency: action") == ([], [])
    assert caps(step % ", urgency: urgent") == (["notify:urgent"], [])


def test_an_emitted_event_is_a_capability_of_the_workflow() -> None:
    # ADR 0119: other workflows may start on it, so a release shows it.
    step = "    - {id: say, type: emit@1, event_type: order.placed, data: {no: 1}}\n"
    assert caps(step) == (["emit:order.placed"], [])


def test_an_answer_to_a_webhook_caller_is_a_capability_of_the_workflow() -> None:
    # ADR 0121: data of the run goes back to the caller, so a release shows it.
    text = (
        HEAD.replace(
            "triggers: [{id: go, type: manual@1}]",
            "triggers:\n    - id: go\n      type: webhook/receive@1\n"
            "      config: {path: contact-form-0001}\n"
            "      answer: {mode: step, data_class: internal}",
        )
        + "    - {id: reply, type: answer@1, status: 201, body: {ticket: T-1}}\n"
    )
    result = derive(text, registry(descriptor("webhook", "receive", kind="trigger")), environment())
    assert [i.code for i in result.issues] == []
    assert result.capabilities == ["tool:webhook/receive:read", "webhook:answer"]


def _answering(steps: str, audience: str = "internal", own: str = "internal") -> str:
    """A workflow of class ``own`` that answers callers of class ``audience``
    with what ``steps`` fetched."""
    return (
        HEAD.replace("data_class: internal", f"data_class: {own}").replace(
            "triggers: [{id: go, type: manual@1}]",
            "triggers:\n    - id: go\n      type: webhook/receive@1\n"
            "      config: {path: contact-form-0001}\n"
            f"      answer: {{mode: step, data_class: {audience}}}",
        )
        + steps
        + "    - {id: reply, type: answer@1, status: 200, body: {ticket: T-1}}\n"
    )


def _answer_issues(steps: str, audience: str = "internal", **classes: str) -> list[str]:
    bound = {
        name: ConnectionBinding(name, "sql@1", "db.internal", data_class=data_class)
        for name, data_class in classes.items()
    }
    result = derive(
        # The workflow itself is classified as its audience allows.
        _answering(steps, audience, own=audience),
        registry(descriptor("webhook", "receive", kind="trigger"), *LINKED),
        environment(connections=bound),
    )
    return [f"{i.code}@{i.path}" for i in result.issues]


LINKED = (
    dataclasses.replace(
        descriptor("crm_standin", "find_customer"), identity="service", data_class_max="personal"
    ),
    dataclasses.replace(
        descriptor("crm_standin", "count_open"), identity="service", data_class_max="internal"
    ),
    dataclasses.replace(
        descriptor("crm_standin", "find_open"), identity="service", data_class_max=""
    ),
)
QUERY = "    - {id: fetch, type: sql/query@1, connection: crm-db, input: {statement: s}}\n"


def test_an_answer_takes_data_only_from_sources_at_or_below_its_audience() -> None:
    # ADR 0121, amendment: the class the author gave the workflow is not
    # enough; every source of the run must be at or below the audience.
    assert _answer_issues(QUERY, **{"crm-db": "internal"}) == []
    assert _answer_issues(QUERY, audience="public", **{"crm-db": "public"}) == []
    code = "FLOW-REL-ANSWER-SOURCE-CLASS"
    # A connection that holds personal data, or one without a class.
    assert _answer_issues(QUERY, **{"crm-db": "personal"}) == [f"{code}@/spec/steps/0/connection"]
    assert _answer_issues(QUERY, audience="public", **{"crm-db": "internal"}) == [
        f"{code}@/spec/steps/0/connection"
    ]
    assert _answer_issues(QUERY, **{"crm-db": ""}) == [f"{code}@/spec/steps/0/connection"]
    # Actions of a link: the class the approved declaration names.
    link = "    - {id: fetch, type: crm_standin/%s@1, input: {q: x}}\n"
    assert _answer_issues(link % "count_open") == []
    assert _answer_issues(link % "find_customer") == [f"{code}@/spec/steps/0/type"]
    assert _answer_issues(link % "find_open") == [f"{code}@/spec/steps/0/type"]
    # An action of a provider with neither a link nor a connection class.
    assert _answer_issues("    - {id: t, type: tickets/create@1, input: {statement: s}}\n") == [
        f"{code}@/spec/steps/0/type"
    ]
    # Steps that only shape what the run has are no source.
    assert _answer_issues("    - {id: n, type: notify@1, to: {groups: [desk]}, text: new}\n") == []


def test_a_workflow_without_an_answer_keeps_its_sources() -> None:
    bound = {"crm-db": ConnectionBinding("crm-db", "sql@1", "db.internal", data_class="personal")}
    result = derive(HEAD + QUERY, registry(), environment(connections=bound))
    assert result.issues == []


CHILD = "sha256:" + "c" * 64
GRANDCHILD = "sha256:" + "d" * 64


def _child(steps: str, own: str = "internal") -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\nkind: Workflow\n"
        "metadata: {name: child, folder: f}\n"
        f"spec:\n  data_class: {own}\n  run_as: {{mode: service, identity: svc-flow-sa}}\n"
        "  triggers: [{id: go, type: manual@1}]\n"
        f"  steps:\n{steps}"
    )


def _with_children(steps: str, definitions: dict[str, str], **classes: str) -> list[str]:
    bound = {
        name: ConnectionBinding(name, "sql@1", "db.internal", data_class=data_class)
        for name, data_class in classes.items()
    }
    result = derive(
        _answering(steps),
        registry(descriptor("webhook", "receive", kind="trigger"), *LINKED),
        environment(connections=bound, definitions=definitions),
    )
    return [f"{i.code}@{i.path}" for i in result.issues]


SUB = f'    - {{id: sub, type: subflow@1, digest: "{CHILD}"}}\n'
CODE = "FLOW-REL-ANSWER-SOURCE-CLASS"


def test_a_subflow_of_an_answer_is_held_to_its_sources_transitively() -> None:
    fine = _child(QUERY)
    assert _with_children(SUB, {CHILD: fine}, **{"crm-db": "internal"}) == []
    # The child reads personal data: the parent may not answer with it.
    assert _with_children(SUB, {CHILD: fine}, **{"crm-db": "personal"}) == [f"{CODE}@/spec/steps/0"]
    # A child classified above the audience, or one Flow does not know.
    assert _with_children(SUB, {CHILD: _child(QUERY, own="personal")}, **{"crm-db": "public"}) == [
        f"{CODE}@/spec/steps/0"
    ]
    assert _with_children(SUB, {}) == [f"{CODE}@/spec/steps/0"]
    # Transitively: the grandchild's source counts.
    nested = _child(f'    - {{id: deeper, type: subflow@1, digest: "{GRANDCHILD}"}}\n')
    link = "    - {id: fetch, type: crm_standin/find_customer@1, input: {q: x}}\n"
    assert _with_children(SUB, {CHILD: nested, GRANDCHILD: _child(link)}) == [
        f"{CODE}@/spec/steps/0"
    ]
    assert (
        _with_children(SUB, {CHILD: nested, GRANDCHILD: _child(QUERY)}, **{"crm-db": "internal"})
        == []
    )
    # A child step that does not resolve here was checked by nobody: refused.
    unknown = _child("    - {id: x, type: nowhere/thing@1, input: {}}\n")
    assert _with_children(SUB, {CHILD: unknown}) == [f"{CODE}@/spec/steps/0"]
    # A cycle or a chain deeper than the bound is refused, never followed for ever.
    loop = _child(SUB)
    assert _with_children(SUB, {CHILD: loop}) == [f"{CODE}@/spec/steps/0"]


def test_state_of_an_answer_has_the_class_of_its_namespace() -> None:
    # The workflow's own namespace is written by its runs only: its class.
    own = "    - {id: s, type: state.get@1, scope: workflow, key: last}\n"
    assert _answer_issues(own) == []
    # The folder's namespace is shared and has no class of its own: refused.
    shared = "    - {id: s, type: state.get@1, scope: folder, key: last}\n"
    assert _answer_issues(shared) == [f"{CODE}@/spec/steps/0/scope"]
    # A child's own namespace counts with the child's class.
    child = _child(own)
    assert _with_children(SUB, {CHILD: child}) == []
    assert _with_children(SUB, {CHILD: _child(shared)}) == [f"{CODE}@/spec/steps/0"]


def _batch(inner: str) -> str:
    return (
        "    - id: rows\n      type: batch@1\n"
        '      items: "${trigger.data.body.rows}"\n'
        f"      steps:\n{inner}"
    )


def test_the_steps_of_a_batch_in_an_answer_are_sources_like_any_other() -> None:
    inner = "      - {id: fetch, type: sql/query@1, connection: crm-db, input: {statement: s}}\n"
    assert _answer_issues(_batch(inner), **{"crm-db": "internal"}) == []
    assert _answer_issues(_batch(inner), **{"crm-db": "personal"}) == [
        f"{CODE}@/spec/steps/0/steps/0/connection"
    ]
    shared = "      - {id: s, type: state.get@1, scope: folder, key: last}\n"
    assert _answer_issues(_batch(shared)) == [f"{CODE}@/spec/steps/0/steps/0/scope"]
    # A subflow a batch starts counts with its child, transitively.
    sub = f'      - {{id: sub, type: subflow@1, digest: "{CHILD}"}}\n'
    assert _with_children(_batch(sub), {CHILD: _child(QUERY)}, **{"crm-db": "internal"}) == []
    assert _with_children(_batch(sub), {CHILD: _child(QUERY)}, **{"crm-db": "personal"}) == [
        f"{CODE}@/spec/steps/0/steps/0"
    ]
    # A batch inside a child is followed too.
    nested = _child(_batch(inner).replace("trigger.data.body.rows", "trigger.data.rows"))
    assert _with_children(SUB, {CHILD: nested}, **{"crm-db": "personal"}) == [
        f"{CODE}@/spec/steps/0"
    ]


def test_an_artifact_read_in_an_answer_has_the_class_of_its_own_run() -> None:
    # ADR 0125: flow-control reads an artifact only for the run that put it
    # (or a run of its chain, or the event that started it), so what it
    # reads has the class of the run, held at or below the audience.
    step = "    - {id: a, type: artifact.get@1, ref: '${trigger.data.ref}'}\n"
    assert _answer_issues(step) == []
    assert _answer_issues(step, audience="public") == []
    # A workflow classified above its audience is refused before (validator).
    above = derive(
        _answering(step, audience="public", own="internal"),
        registry(descriptor("webhook", "receive", kind="trigger"), *LINKED),
        environment(),
    )
    assert [i.code for i in above.issues] == ["FLOW-ANSWER-CLASS-TOO-HIGH"]
    # In a child it counts with the child's class.
    assert _with_children(SUB, {CHILD: _child(step)}) == []
    assert _with_children(SUB, {CHILD: _child(step, own="personal")}) == [f"{CODE}@/spec/steps/0"]


def test_every_tool_of_a_model_with_tools_is_pinned_like_a_step() -> None:
    tools = (
        "    - id: a\n"
        "      type: llm.tools@1\n"
        "      model: fixed-model\n"
        "      prompt: hello\n"
        "      tools:\n"
        "        - {name: look, type: sql/query@1, effect: read, with: {connection: helpdesk-db}}\n"
        "        - {name: open, type: tickets/create@1}\n"
    )
    plain = (
        "    - {id: b, type: sql/query@1, connection: helpdesk-db}\n"
        "    - {id: c, type: tickets/create@1}\n"
    )
    found, issues = caps(tools)
    assert issues == []
    assert "llm:fixed-model" in found
    assert set(caps(plain)[0]) <= set(found)
    assert caps(tools.replace("sql/query@1", "nowhere/query@1"))[1]


def test_an_installation_may_let_a_model_call_reading_tools_only() -> None:
    steps = (
        "    - id: a\n"
        "      type: llm.tools@1\n"
        "      model: fixed-model\n"
        "      prompt: hello\n"
        "      assignees: {roles: [sales]}\n"
        "      tools:\n"
        "        - {name: look, type: sql/query@1, effect: read, with: {connection: helpdesk-db}}\n"
        "        - {name: open, type: tickets/create@1}\n"
    )
    assert caps(steps)[1] == []
    assert caps(steps, model_tools_write=False)[1] == ["FLOW-REL-MODEL-TOOL-WRITES"]


def test_a_tool_cannot_be_declared_milder_than_its_provider_registered_it() -> None:
    steps = (
        "    - id: a\n"
        "      type: llm.tools@1\n"
        "      model: fixed-model\n"
        "      prompt: hello\n"
        "      tools:\n"
        "        - {name: open, type: tickets/create@1, effect: read}\n"
    )
    assert caps(steps)[1] == ["FLOW-REL-MODEL-TOOL-EFFECT"]
    assert caps(steps.replace("effect: read", "effect: write"))[1] == []
