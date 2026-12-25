"""Semantic checks of the validator: AR-06, AR-07, AR-12, AR-49, FA-22, FA-32."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from definition_cases import VALID, read, with_steps
from papaia_flow_definition.validator import ValidatorSettings, validate_text


def _codes(text: str) -> list[str]:
    return [i.code for i in validate_text(text).issues]


@pytest.mark.parametrize("path", VALID, ids=lambda p: p.name)
def test_valid_fixtures(path: Path) -> None:
    report = validate_text(path.read_text(encoding="utf-8"))
    assert report.ok, report.issues
    assert report.definition_digest.startswith("sha256:")
    assert report.behaviour_digest.startswith("sha256:")


def test_r1_is_rejected_for_the_approver_block_and_the_map_calls() -> None:
    """ADR 0011: fallback SE-39 d, `approver` is not offered in 1.0. ADR 0072:
    a service run does not call the map (C3) and reports no outcome (C4)."""
    report = validate_text(read("r1-inbox-reply.yaml"))
    assert [(i.code, i.path) for i in report.issues] == [
        ("FLOW-IDENTITY-MODE-UNAVAILABLE", "/spec/steps/7/as"),
        ("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/2"),
        ("FLOW-KNOWLEDGE-NEEDS-PERSON", "/spec/steps/8"),
        ("FLOW-KNOWLEDGE-NO-FEEDBACK", "/spec/steps/8/tool"),
    ]


def test_every_expression_lists_its_paths() -> None:
    """AR-07: the API returns the referenced paths of each expression."""
    report = validate_text(read("valid/x1-machine-signal.yaml"))
    by_path = {(e.path, e.source): e.reads for e in report.expressions}
    assert by_path[("/spec/steps/1/input/machine_id", "steps.machine.output.rows[0].id")] == {
        "steps.machine.output.rows[0].id"
    }
    assert by_path[
        ("/spec/triggers/0/when", "trigger.data.value == true && trigger.data.status == 'Good'")
    ] == {
        "trigger.data.value",
        "trigger.data.status",
    }
    assert len(report.expressions) == 13


def test_report_as_dict_is_json() -> None:
    report = validate_text(with_steps('    - {id: a, type: set@1, values: {x: "${secret.x}"}}\n'))
    data = json.loads(json.dumps(report.to_dict()))
    assert data["ok"] is False
    issue = data["issues"][0]
    assert issue == {
        "code": "FLOW-EXPR-UNDECLARED",
        "path": "/spec/steps/0/values/x",
        "line": 10,
        "column": 49,  # the select operator CEL reports
        "message": issue["message"],
    }
    assert data["definition_digest"].startswith("sha256:")


def test_yaml_error_gives_report_without_digest() -> None:
    report = validate_text("a: 1\na: 2\n")
    assert [i.code for i in report.issues] == ["FLOW-YAML-DUPLICATE-KEY"]
    assert report.definition_digest == ""


@pytest.mark.parametrize(
    ("steps", "code"),
    [
        (
            "    - {id: a, type: set@1, values: {}}\n    - {id: a, type: set@1, values: {}}\n",
            "FLOW-DEF-DUPLICATE-ID",
        ),
        (
            '    - {id: a, type: set@1, values: {x: "${steps.zz.output}"}}\n',
            "FLOW-EXPR-UNKNOWN-STEP",
        ),
        (
            '    - {id: a, type: set@1, values: {x: "${steps.b.output}"}}\n'
            "    - {id: b, type: set@1, values: {}}\n",
            "FLOW-EXPR-FORWARD-REFERENCE",
        ),
        (
            '    - {id: a, type: set@1, values: {x: "${steps.a.output}"}}\n',
            "FLOW-EXPR-FORWARD-REFERENCE",
        ),
        ('    - {id: a, type: set@1, values: {x: "${item}"}}\n', "FLOW-EXPR-ITEM-OUTSIDE"),
        ('    - {id: a, type: set@1, values: {x: "${input.v}"}}\n', "FLOW-EXPR-INPUT-OUTSIDE"),
        ('    - {id: a, type: set@1, values: {x: "${trigger.x"}}\n', "FLOW-EXPR-UNTERMINATED"),
        (
            '    - {id: a, type: set@1, values: {x: "${[1].all(v, v > 0)}"}}\n',
            "FLOW-EXPR-OUTSIDE-SUBSET",
        ),
    ],
)
def test_reference_rules(steps: str, code: str) -> None:
    assert code in _codes(with_steps(steps))


def test_nested_references() -> None:
    steps = (
        "    - {id: a, type: set@1, values: {}}\n"
        '    - id: loop\n      type: for@1\n      items: "${steps.a.output.list}"\n'
        "      steps:\n"
        '        - {id: inner, type: set@1, values: {v: "${item}", w: "${steps.a.output}"}}\n'
        '        - {id: inner2, type: set@1, values: {v: "${steps.inner.output}"}}\n'
        '    - {id: after, type: set@1, values: {v: "${steps.inner2.output}"}}\n'
    )
    assert validate_text(with_steps(steps)).ok


def test_item_in_the_operations_of_data_but_not_in_its_input_or_with() -> None:
    ok = (
        "    - {id: a, type: set@1, values: {list: [1]}}\n"
        '    - id: d\n      type: data@1\n      input: "${steps.a.output.list}"\n'
        "      ops:\n"
        '        - filter: "${item > 0}"\n'
        '        - join: {with: "${steps.a.output.list}", left: "${item}", right: "${item}"}\n'
    )
    assert validate_text(with_steps(ok)).ok
    for bad in (
        ok.replace('input: "${steps.a.output.list}"', 'input: "${item}"'),
        ok.replace('with: "${steps.a.output.list}"', 'with: "${item}"'),
    ):
        assert "FLOW-EXPR-ITEM-OUTSIDE" in _codes(with_steps(bad))


def test_notes_read_the_trigger_and_steps_only() -> None:
    """ADR 0187."""
    steps = "    - {id: a, type: set@1, values: {x: 1}}\n"
    good = with_steps(steps).replace(
        "  steps:\n", '  notes: {x: "${steps.a.output.x} ${trigger.data.y}"}\n  steps:\n', 1
    )
    assert validate_text(good).ok
    bad = good.replace("${trigger.data.y}", "${item}")
    assert "FLOW-NOTES-SCOPE" in _codes(bad)
    unknown = good.replace("steps.a.output", "steps.zz.output")
    assert "FLOW-EXPR-UNKNOWN-STEP" in _codes(unknown)


def test_a_step_id_with_a_dash_is_read_by_index() -> None:
    """The editor names new steps after their block (``docs-pdf_text``). After a
    dot the dash is a subtraction; the index form reads the step and is checked
    like any other step reference."""
    first = "    - {id: docs-pdf_text, type: set@1, values: {text: hallo}}\n"

    def reading(ref: str) -> str:
        return with_steps(first + f'    - {{id: b, type: set@1, values: {{x: "${{{ref}}}"}}}}\n')

    assert validate_text(reading("steps['docs-pdf_text'].output.text")).ok
    assert _codes(reading("steps.docs-pdf_text.output.text")) == ["FLOW-EXPR-UNDECLARED"]
    assert _codes(reading("steps['docs-other'].output.text")) == ["FLOW-EXPR-UNKNOWN-STEP"]
    later = with_steps(
        "    - {id: b, type: set@1, values: {x: \"${steps['docs-pdf_text'].output.text}\"}}\n"
        + first
    )
    assert _codes(later) == ["FLOW-EXPR-FORWARD-REFERENCE"]


def test_container_cannot_read_its_own_children_in_its_header() -> None:
    steps = (
        "    - id: loop\n      type: repeat@1\n      max: 3\n"
        '      until: "${steps.inner.output.done}"\n'
        "      steps:\n        - {id: inner, type: set@1, values: {done: true}}\n"
    )
    assert validate_text(with_steps(steps)).ok


def test_compensation_may_read_its_own_step() -> None:
    steps = (
        "    - id: a\n      type: set@1\n      values: {}\n"
        '      compensate:\n        - {id: undo, type: set@1, values: {v: "${steps.a.output}"}}\n'
    )
    assert validate_text(with_steps(steps)).ok


def test_validate_rules_may_read_input() -> None:
    steps = (
        "    - id: gate\n      type: validate@1\n      input: {v: 1}\n"
        '      schema: {type: object}\n      rules: ["${input.v > 0}"]\n      on_reject: fail\n'
    )
    assert validate_text(with_steps(steps)).ok


# AR-12 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "https://erp.example.com/api",
        "sftp://files",
        "db01.corp.internal",
        "mail.example.de",
        "10.20.30.40",
        "-----BEGIN PRIVATE KEY-----",
        "AKIAABCDEFGHIJKLMNOP",
        "password=hunter22",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl",
    ],
)
def test_hosts_and_secrets_are_rejected(value: str) -> None:
    text = with_steps(f"    - {{id: a, type: x/y@1, input: {{v: '{value}'}}}}\n")
    assert any(c in ("FLOW-DEF-HOST", "FLOW-DEF-SECRET") for c in _codes(text))


@pytest.mark.parametrize(
    "value",
    [
        "anna@firma.example.de",
        "a.b@firma.example.com, buchhaltung@firma.de",
        "Fragen an info@firma.de",
    ],
)
def test_a_mail_address_is_no_host(value: str) -> None:
    """A recipient names a mailbox; the mail step sends through its connection."""
    text = with_steps(
        f"    - {{id: a, type: mail/send@1, connection: m, input: {{to: '{value}'}}}}\n"
    )
    assert "FLOW-DEF-HOST" not in _codes(text)


def test_a_host_beside_a_mail_address_is_still_rejected() -> None:
    text = with_steps("    - {id: a, type: x/y@1, input: {v: 'info@firma.de via mail.firma.de'}}\n")
    assert "FLOW-DEF-HOST" in _codes(text)


@pytest.mark.parametrize(
    "value", ["urn:ec.europa.eu:taxud:vies:services:checkVat:types", "http://tempuri.org/"]
)
def test_the_namespace_and_action_of_a_soap_step_are_xml_names_not_hosts(value: str) -> None:
    text = with_steps(
        "    - {id: a, type: soap/call@1, connection: erp,"
        f" input: {{operation: Get, namespace: '{value}', soap_action: '{value}'}}}}\n"
    )
    assert "FLOW-DEF-HOST" not in _codes(text)


def test_a_host_elsewhere_in_a_soap_step_is_still_rejected() -> None:
    text = with_steps(
        "    - {id: a, type: soap/call@1, connection: erp,"
        " input: {operation: Get, namespace: 'urn:x', params: {url: 'https://erp.example.com'}}}\n"
    )
    assert "FLOW-DEF-HOST" in _codes(text)


def test_a_secret_in_the_namespace_of_a_soap_step_is_still_rejected() -> None:
    text = with_steps(
        "    - {id: a, type: soap/call@1, connection: erp,"
        " input: {operation: Get, namespace: 'password=hunter22'}}\n"
    )
    assert "FLOW-DEF-SECRET" in _codes(text)


def test_the_operation_of_a_soap_lookup_is_fixed_text() -> None:
    step = (
        "    - {id: a, type: soap/lookup@1, connection: erp,"
        " input: {operation: '${trigger.data.op}', namespace: 'urn:x'}}\n"
    )
    assert "FLOW-SOAP-OPERATION-DYNAMIC" in _codes(with_steps(step))
    fixed = (
        "    - {id: a, type: soap/lookup@1, connection: erp,"
        " input: {operation: Get, namespace: 'urn:x'}}\n"
    )
    assert "FLOW-SOAP-OPERATION-DYNAMIC" not in _codes(with_steps(fixed))


def test_the_operation_of_a_soap_call_may_be_an_expression() -> None:
    step = (
        "    - {id: a, type: soap/call@1, connection: erp,"
        " input: {operation: '${trigger.data.op}', namespace: 'urn:x'}}\n"
    )
    assert "FLOW-SOAP-OPERATION-DYNAMIC" not in _codes(with_steps(step))


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT id FROM billing.info WHERE id = :id",
        "SELECT o.de FROM orders o",
        "UPDATE crm.corp SET seen = true WHERE id = :id",
    ],
)
def test_a_dotted_name_in_a_sql_statement_is_not_a_host(statement: str) -> None:
    text = with_steps(
        f"    - {{id: a, type: sql/query@1, connection: db, input: {{statement: '{statement}'}}}}\n"
    )
    assert "FLOW-DEF-HOST" not in _codes(text)


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT id FROM t WHERE url = 'https://erp.example.com'",
        "SELECT id FROM t WHERE ip = '10.0.0.5'",
    ],
)
def test_a_url_or_address_in_a_sql_statement_is_still_rejected(statement: str) -> None:
    text = with_steps(
        f'    - {{id: a, type: sql/query@1, connection: db, input: {{statement: "{statement}"}}}}\n'
    )
    assert "FLOW-DEF-HOST" in _codes(text)


def test_a_dotted_host_outside_the_statement_of_a_sql_step_is_still_rejected() -> None:
    text = with_steps(
        "    - {id: a, type: sql/query@1, connection: db,"
        " input: {statement: 'SELECT 1', params: {h: 'erp.example.de'}}}\n"
    )
    assert "FLOW-DEF-HOST" in _codes(text)


def test_a_dotted_host_in_a_statement_of_another_provider_is_still_rejected() -> None:
    text = with_steps(
        "    - {id: a, type: x/y@1, input: {statement: 'SELECT id FROM billing.info'}}\n"
    )
    assert "FLOW-DEF-HOST" in _codes(text)


@pytest.mark.parametrize("key", ["password", "api_key", "client_secret", "token"])
def test_secret_keys_with_literal_values_are_rejected(key: str) -> None:
    text = with_steps(f"    - {{id: a, type: x/y@1, input: {{{key}: abcdef}}}}\n")
    assert "FLOW-DEF-SECRET" in _codes(text)


def test_secret_key_with_expression_is_allowed() -> None:
    text = with_steps('    - {id: a, type: x/y@1, input: {token: "${trigger.data.t}"}}\n')
    assert validate_text(text).ok


@pytest.mark.parametrize(
    "value",
    ["Press4.Alarm", "ns=2;s=Press4.Alarm", "v1.2.3", "Re: offer", "sales@example", "*.pdf"],
)
def test_harmless_text_passes(value: str) -> None:
    text = with_steps(f"    - {{id: a, type: x/y@1, input: {{v: '{value}'}}}}\n")
    assert validate_text(text).ok, _codes(text)


# FA-32, FA-22, AR-49 ---------------------------------------------------------------


def test_repeat_without_upper_bound_is_rejected() -> None:
    steps = (
        '    - id: r\n      type: repeat@1\n      until: "${true}"\n'
        "      steps: [{id: a, type: set@1, values: {}}]\n"
    )
    assert "FLOW-SCHEMA-REQUIRED" in _codes(with_steps(steps))


def test_repeat_bound_above_limit_is_rejected() -> None:
    steps = (
        '    - id: r\n      type: repeat@1\n      max: 10001\n      until: "${true}"\n'
        "      steps: [{id: a, type: set@1, values: {}}]\n"
    )
    assert "FLOW-SCHEMA-RANGE" in _codes(with_steps(steps))


@pytest.mark.parametrize(
    ("body", "ok"),
    [
        ("workflow: invoice-check, channel: stable", True),
        ("digest: 'sha256:" + "a" * 64 + "'", True),
        ("workflow: invoice-check", False),
        ("digest: latest", False),
    ],
)
def test_subflow_by_channel_or_digest(body: str, ok: bool) -> None:
    """FA-22: only a digest or a channel that is resolved to a digest at submission."""
    text = with_steps(f"    - {{id: s, type: subflow@1, {body}}}\n")
    assert validate_text(text).ok is ok


def test_synchronous_step_above_limit_is_rejected() -> None:
    """AR-49 with GW-21 (default 5 min)."""
    text = with_steps("    - {id: a, type: mcp@1, server: S, tool: t, timeout: 6m}\n")
    assert _codes(text) == ["FLOW-STEP-SYNC-TIMEOUT"]
    settings = ValidatorSettings(sync_timeout_limit_s=15 * 60)
    assert validate_text(text, settings).ok


def test_waiting_step_may_have_long_timeout() -> None:
    text = with_steps("    - {id: w, type: wait@1, duration: 2d, timeout: 3d}\n")
    assert validate_text(text).ok


# AR-06 with the fallback of ADR 0011 --------------------------------------------------

CALLER = "{mode: caller}"


def test_caller_synchronous_section_is_allowed() -> None:
    text = with_steps("    - {id: a, type: mcp@1, server: S, tool: t}\n", run_as=CALLER)
    assert validate_text(text).ok


def test_caller_section_longer_than_p05_is_rejected() -> None:
    """T-74: three steps with the default timeout of 300 s exceed 600 s."""
    steps = "".join(f"    - {{id: s{i}, type: mcp@1, server: S, tool: t}}\n" for i in range(3))
    assert "FLOW-IDENTITY-SECTION-TOO-LONG" in _codes(with_steps(steps, run_as=CALLER))
    short = "".join(
        f"    - {{id: s{i}, type: mcp@1, server: S, tool: t, timeout: 60s}}\n" for i in range(3)
    )
    assert "FLOW-IDENTITY-SECTION-TOO-LONG" not in _codes(with_steps(short, run_as=CALLER))


def test_caller_section_counts_only_steps_the_planner_plans() -> None:
    """Value steps, ends and containers take no time of their own: a guard
    (a try with a value step or an end) leaves a short section short."""
    guarded = (
        "    - id: guard\n"
        "      type: try@1\n"
        "      steps: [{id: call, type: mcp@1, server: S, tool: t}]\n"
        "      catch:\n"
        "        - {id: note, type: set@1, values: {failed: true}}\n"
        "        - {id: stop, type: end@1, outcome: failed}\n"
        "    - {id: keep, type: set@1, values: {}}\n"
        "    - {id: shape, type: transform@1, output: {}}\n"
        "    - {id: call2, type: mcp@1, server: S, tool: t}\n"
    )
    assert "FLOW-IDENTITY-SECTION-TOO-LONG" not in _codes(with_steps(guarded, run_as=CALLER))
    values = "".join(f"    - {{id: s{i}, type: set@1, values: {{}}}}\n" for i in range(5))
    assert validate_text(with_steps(values, run_as=CALLER)).warnings == []


def test_caller_section_above_300_s_gets_a_warning() -> None:
    """T-74: a section that can outlast a fresh 300 s token is valid but flagged."""
    steps = "".join(
        f"    - {{id: s{i}, type: mcp@1, server: S, tool: t, timeout: 120s}}\n" for i in range(3)
    )
    report = validate_text(with_steps(steps, run_as=CALLER))
    assert report.ok
    assert [w.code for w in report.warnings] == ["FLOW-IDENTITY-SECTION-LONG"]
    assert report.to_dict()["warnings"] == [w.to_dict() for w in report.warnings]
    short = "".join(
        f"    - {{id: s{i}, type: mcp@1, server: S, tool: t, timeout: 100s}}\n" for i in range(3)
    )
    assert validate_text(with_steps(short, run_as=CALLER)).warnings == []
    service = with_steps(steps, run_as="{mode: service, identity: svc-flow-x}")
    assert validate_text(service).warnings == []


@pytest.mark.parametrize(
    "step",
    [
        "    - {id: w, type: wait@1, duration: 1h}\n",
        '    - {id: w, type: wait_signal@1, signal: reply, correlation: "${trigger.id}"}\n',
        "    - {id: w, type: approval@1, assignees: {groups: [r]}, outcomes: [ok]}\n",
        "    - id: t\n      type: try@1\n      steps: [{id: w, type: wait@1, duration: 1h}]\n",
    ],
)
def test_caller_with_waiting_step_is_rejected(step: str) -> None:
    assert "FLOW-IDENTITY-CALLER-WAITING" in _codes(with_steps(step, run_as=CALLER))


@pytest.mark.parametrize(
    "trigger",
    [
        "    - {id: t, type: files/new_file@1, connection: share}\n",
        # ADR 0123: an event of an add-on has no person either.
        "    - {id: t, type: paperless/document_added@1}\n",
    ],
)
def test_caller_started_by_provider_is_rejected(trigger: str) -> None:
    # FL-14: a run started by an event needs a service account (FLO-28-A3).
    text = with_steps("    - {id: a, type: set@1, values: {}}\n", run_as=CALLER, triggers=trigger)
    assert "FLOW-EVENT-NO-SA" in _codes(text)


@pytest.mark.parametrize("run_as", [CALLER, "{mode: service}"])
def test_a_schedule_without_a_service_account_is_refused_in_plain_words(run_as: str) -> None:
    # FLO-28-A2: refused at submission and activation, with the plain text.
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        run_as=run_as,
        triggers="    - {id: t, type: schedule/cron@1}\n",
    )
    issues = [i for i in validate_text(text).issues if i.code == "FLOW-SCHEDULE-NO-SA"]
    assert [(i.path, i.message) for i in issues] == [
        ("/spec/triggers/0", "Zeitgesteuerte Abläufe brauchen ein Dienstkonto")
    ]


def test_an_event_without_a_service_account_is_refused() -> None:
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        run_as="{mode: service}",
        triggers="    - {id: t, type: paperless/document_added@1}\n",
    )
    assert "FLOW-EVENT-NO-SA" in _codes(text)


def test_a_webhook_or_a_workflow_started_by_a_caller_still_needs_service() -> None:
    for trigger in ("webhook/receive@1", "workflow@1"):
        text = with_steps(
            "    - {id: a, type: set@1, values: {}}\n",
            run_as=CALLER,
            triggers=f"    - {{id: t, type: {trigger}}}\n",
        )
        assert "FLOW-IDENTITY-SERVICE-REQUIRED" in _codes(text), trigger


def test_a_webhook_with_a_persons_token_runs_as_that_person() -> None:
    """FLO-28-A4 (a), ADR 0169: the built-in trigger ``webhook@1`` is called
    with a person's token and starts a ``caller`` run of that person."""
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        run_as=CALLER,
        triggers="    - {id: t, type: webhook@1}\n",
    )
    assert validate_text(text).ok, _codes(text)


def test_a_webhook_with_a_persons_token_never_runs_as_a_service_account() -> None:
    """No fallback from a person to a service account: a person's token
    never starts a run that acts as an account."""
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        run_as="{mode: service, identity: svc-flow-ops}",
        triggers="    - {id: t, type: webhook@1}\n",
    )
    assert _codes(text) == ["FLOW-IDENTITY-WEBHOOK-PERSON"]


@pytest.mark.parametrize("identity", ["flow-sa-demo", "svc-studio-demo", "reports", "svc-flow"])
def test_a_service_account_of_a_run_is_named_svc_flow_purpose(identity: str) -> None:
    # D-06, V-12: service accounts of Flow are svc-flow-<purpose>.
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        run_as=f"{{mode: service, identity: {identity}}}",
    )
    assert _codes(text) == ["FLOW-IDENTITY-SERVICE-NAME"]


def test_an_events_account_is_a_valid_service_account() -> None:
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        run_as="{mode: service, identity: svc-flow-events}",
        triggers="    - {id: t, type: paperless/document_added@1}\n",
    )
    assert validate_text(text).ok


@pytest.mark.parametrize("mode", ["approver", "owner"])
def test_modes_not_offered_in_1_0(mode: str) -> None:
    text = with_steps("    - {id: a, type: set@1, values: {}}\n", run_as=f"{{mode: {mode}}}")
    assert _codes(text) == ["FLOW-IDENTITY-MODE-UNAVAILABLE"]


DELEGATED = ValidatorSettings(delegated_person_runs=True)
OWNER = "{mode: owner}"


def _owner_codes(steps: str, triggers: str) -> list[str]:
    text = with_steps(steps, run_as=OWNER, triggers=triggers)
    return [i.code for i in validate_text(text, DELEGATED).issues]


@pytest.mark.parametrize(
    "trigger",
    [
        "schedule/cron@1",
        "paperless/document_added@1",
        "manual@1",
        "form@1",
    ],
)
def test_the_owner_runs_what_starts_by_itself_with_the_delegation(trigger: str) -> None:
    # ADR 0214: no service account for a schedule or an event run as the owner.
    steps = "    - {id: a, type: set@1, values: {}}\n    - {id: w, type: wait@1, duration: 1h}\n"
    assert _owner_codes(steps, f"    - {{id: t, type: {trigger}}}\n") == []


@pytest.mark.parametrize(
    "trigger", ["webhook@1", "acme/webhook@1", "webhook/receive@1", "workflow@1"]
)
def test_no_webhook_and_no_workflow_starts_a_run_as_the_owner(trigger: str) -> None:
    steps = "    - {id: a, type: set@1, values: {}}\n"
    codes = _owner_codes(steps, f"    - {{id: t, type: {trigger}}}\n")
    if trigger == "acme/webhook@1":  # an event of a provider, not a webhook
        assert codes == []
    else:
        assert codes == ["FLOW-IDENTITY-SERVICE-REQUIRED"]


def test_a_run_as_the_owner_has_no_service_section_and_no_batch() -> None:
    steps = (
        "    - id: b\n      type: block@1\n      as: service\n"
        "      steps: [{id: a, type: set@1, values: {}}]\n"
        "    - {id: s, type: subflow@1, digest: 'sha256:" + "a" * 64 + "'}\n"
    )
    codes = _owner_codes(steps, "    - {id: t, type: schedule/cron@1}\n")
    assert "FLOW-IDENTITY-SECTION-ORDER" in codes
    assert "FLOW-IDENTITY-CALLER-WAITING" in codes


def test_an_approval_lends_no_rights() -> None:
    """RE-58: there is no mode that acts with the rights of the approving
    person; a step that needs rights after an approval runs as a service
    account under the write-pairing approval."""
    for where, text in (
        (
            "/spec/run_as/mode",
            with_steps("    - {id: a, type: set@1, values: {}}\n", run_as="{mode: approver}"),
        ),
        (
            "/spec/steps/0/as",
            with_steps(
                "    - id: b\n      type: block@1\n      as: approver\n"
                "      steps: [{id: a, type: set@1, values: {}}]\n"
            ),
        ),
    ):
        (issue,) = validate_text(text).issues
        assert (issue.code, issue.path) == ("FLOW-IDENTITY-MODE-UNAVAILABLE", where)
        assert "does not exist" in issue.message
        assert "service" in issue.message


def test_service_needs_identity() -> None:
    text = with_steps("    - {id: a, type: set@1, values: {}}\n", run_as="{mode: service}")
    assert _codes(text) == ["FLOW-IDENTITY-SERVICE-IDENTITY"]


def test_block_as_caller_is_rejected() -> None:
    steps = (
        "    - id: b\n      type: block@1\n      as: caller\n"
        "      steps: [{id: a, type: set@1, values: {}}]\n"
    )
    assert _codes(with_steps(steps)) == ["FLOW-IDENTITY-MODE-UNAVAILABLE"]


def test_block_as_service_is_allowed() -> None:
    steps = (
        "    - id: b\n      type: block@1\n      as: service\n"
        "      steps: [{id: a, type: set@1, values: {}}]\n"
    )
    assert validate_text(with_steps(steps)).ok


def _batch(
    extra: str = "",
    body: str = "        - {id: put, type: crm/upsert@1, input: {record: '${item}'}}\n",
) -> str:
    return with_steps(
        "    - id: rows\n      type: batch@1\n      items: '${trigger.data.rows}'\n"
        f"{extra}      steps:\n{body}"
    )


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ("      size: 5000\n      parallel: 32\n      max_errors: 0\n", None),
        ("      size: 5001\n", "FLOW-SCHEMA-RANGE"),
        ("      size: 0\n", "FLOW-SCHEMA-RANGE"),
        ("      parallel: 33\n", "FLOW-SCHEMA-RANGE"),
        ("      parallel: 0\n", "FLOW-SCHEMA-RANGE"),
    ],
)
def test_batch_bounds_follow_gw_16(extra: str, code: str | None) -> None:
    codes = _codes(_batch(extra))
    assert codes == [] if code is None else code in codes


def test_batch_inside_a_batch_is_rejected() -> None:
    inner = (
        "        - id: inner\n          type: batch@1\n          items: '${item.lines}'\n"
        "          steps:\n"
        "            - {id: put, type: crm/upsert@1, input: {record: '${item}'}}\n"
    )
    assert _codes(_batch(body=inner)) == ["FLOW-BATCH-NESTED"]


def test_end_inside_a_batch_is_rejected() -> None:
    body = (
        "        - {id: put, type: crm/upsert@1, input: {record: '${item}'}}\n"
        "        - {id: stop, type: end@1, outcome: succeeded}\n"
    )
    assert _codes(_batch(body=body)) == ["FLOW-BATCH-END"]


def test_a_review_names_who_decides_and_a_rejecting_escalation_has_a_reject_outcome() -> None:
    # ADR 0094: otherwise nobody could decide the review, and an escalation
    # would deliver a decision the step does not know.
    gate = (
        "    - id: gate\n"
        "      type: validate@1\n"
        "      input: {n: 1}\n"
        "      schema: {type: object}\n"
        "      on_reject: approval\n"
    )
    assert _codes(with_steps(gate)) == ["FLOW-VALIDATE-REVIEW-MISSING"]
    assert _codes(with_steps(gate + "      review: {assignees: {groups: [ops]}}\n")) == []
    ask = (
        "    - id: ask\n"
        "      type: approval@1\n"
        "      assignees: {groups: [lead]}\n"
        "      outcomes: [yes, no]\n"
        "      escalation: [{after: 2d, then: reject}]\n"
    )
    assert _codes(with_steps(ask)) == ["FLOW-APPROVAL-REJECT-OUTCOME"]
    assert _codes(with_steps(ask.replace("[yes, no]", "[approved, rejected]"))) == []


def test_a_signalling_trigger_feeds_a_wait_of_its_workflow() -> None:
    # ADR 0095.
    wait = "    - {id: answer, type: wait_signal@1, signal: reply, correlation: x}\n"
    mail = (
        "    - {id: start, type: manual@1}\n"
        "    - id: replies\n"
        "      type: mail/received@1\n"
        "      connection: inbox\n"
        '      signal: {name: NAME, correlation: "${trigger.data.in_reply_to}"}\n'
    )
    assert _codes(with_steps(wait, triggers=mail.replace("NAME", "reply"))) == []
    assert _codes(with_steps(wait, triggers=mail.replace("NAME", "other"))) == [
        "FLOW-SIGNAL-UNKNOWN"
    ]
    form = "    - id: f\n      type: manual@1\n      signal: {name: reply, correlation: x}\n"
    assert _codes(with_steps(wait, triggers=form)) == ["FLOW-SIGNAL-TRIGGER-TYPE"]


STARTED_BY = '    - {id: a, type: notify@1, to: {persons: ["${trigger.started_by}"]}, text: hi}\n'


@pytest.mark.parametrize(
    "triggers",
    [
        "    - {id: start, type: manual@1}\n",
        "    - {id: start, type: manual@1}\n    - {id: chat, type: mcp@1}\n",
        "    - {id: start, type: api@1}\n    - {id: form, type: form@1}\n",
    ],
)
def test_a_start_by_a_person_carries_who_started_it(triggers: str) -> None:
    # ADR 0104: the start event of the API names the person, by id only.
    report = validate_text(with_steps(STARTED_BY, triggers=triggers))
    assert report.ok, report.issues


@pytest.mark.parametrize(
    "triggers",
    [
        "    - {id: t, type: files/new_file@1, connection: share}\n",
        "    - {id: start, type: manual@1}\n    - {id: t, type: schedule/cron@1}\n",
        "    - {id: called, type: workflow@1}\n",
    ],
)
def test_who_started_is_unknown_when_a_trigger_starts_without_a_person(triggers: str) -> None:
    issues = validate_text(with_steps(STARTED_BY, triggers=triggers)).issues
    assert [(i.code, i.path) for i in issues] == [
        ("FLOW-EXPR-STARTED-BY-UNAVAILABLE", "/spec/steps/0/to/persons/0")
    ]
    index = "    - {id: a, type: set@1, values: {v: \"${trigger['started_by']}\"}}\n"
    codes = _codes(with_steps(index, triggers=triggers))
    assert codes == ["FLOW-EXPR-STARTED-BY-UNAVAILABLE"]


def _rounds(body: str, before: str = "", after: str = "") -> str:
    return with_steps(
        f"{before}"
        "    - id: loop\n      type: repeat@1\n      max: 3\n"
        '      until: "${steps.b.output.done}"\n'
        f"      steps:\n{body}{after}"
    )


def test_a_repeat_body_reads_the_round_before_as_previous() -> None:
    # ADR 0105: previous.<id> is a step of the body in the round before.
    body = (
        "        - id: a\n          type: set@1\n"
        "          values: {q: \"${'b' in previous ? previous.b.output.next : 'first'}\"}\n"
        "        - {id: b, type: set@1, values: {done: true, next: x}}\n"
        "        - id: inner\n          type: switch@1\n          cases:\n"
        '            - when: "${has(previous.a)}"\n'
        '              steps: [{id: c, type: set@1, values: {v: "${previous.c.output}"}}]\n'
    )
    report = validate_text(_rounds(body))
    assert report.ok, report.issues
    reads = {r for e in report.expressions for r in e.reads}
    assert {"previous", "previous.b.output.next", "previous.a", "previous.c.output"} <= reads


@pytest.mark.parametrize(
    ("text", "code"),
    [
        (
            with_steps('    - {id: a, type: set@1, values: {v: "${previous.a.output}"}}\n'),
            "FLOW-EXPR-PREVIOUS-OUTSIDE",
        ),
        (
            # The header of the repeat is not in a round.
            with_steps(
                "    - id: loop\n      type: repeat@1\n      max: 3\n"
                '      until: "${previous.b.output.done}"\n'
                "      steps: [{id: b, type: set@1, values: {}}]\n"
            ),
            "FLOW-EXPR-PREVIOUS-OUTSIDE",
        ),
        (
            _rounds(
                "        - {id: b, type: set@1, values: {}}\n",
                after='    - {id: z, type: set@1, values: {v: "${previous.b.output}"}}\n',
            ),
            "FLOW-EXPR-PREVIOUS-OUTSIDE",
        ),
        (
            _rounds(
                '        - {id: b, type: set@1, values: {v: "${previous.x.output}"}}\n',
                before="    - {id: x, type: set@1, values: {}}\n",
            ),
            "FLOW-EXPR-PREVIOUS-STEP",
        ),
        (
            _rounds('        - {id: b, type: set@1, values: {v: "${previous.nope}"}}\n'),
            "FLOW-EXPR-UNKNOWN-STEP",
        ),
        (
            # A batch body runs as chunk runs, which have no round before.
            _rounds(
                "        - {id: b, type: set@1, values: {}}\n"
                '        - id: each\n          type: batch@1\n          items: "${[1]}"\n'
                "          steps:\n"
                '            - {id: one, type: set@1, values: {v: "${previous.b.output}"}}\n'
            ),
            "FLOW-EXPR-PREVIOUS-OUTSIDE",
        ),
    ],
)
def test_previous_is_only_a_step_of_the_enclosing_repeat(text: str, code: str) -> None:
    assert code in _codes(text)


def test_a_later_step_of_the_body_is_still_a_forward_reference() -> None:
    body = (
        '        - {id: a, type: set@1, values: {v: "${steps.b.output}"}}\n'
        "        - {id: b, type: set@1, values: {done: true}}\n"
    )
    assert "FLOW-EXPR-FORWARD-REFERENCE" in _codes(_rounds(body))


def test_a_wait_names_one_signal_or_several() -> None:
    # Deferred choice (ADR 0116): the first of several signals wins.
    one = "    - {id: answer, type: wait_signal@1, signal: reply, correlation: x}\n"
    several = (
        "    - {id: answer, type: wait_signal@1, signals: [paid, cancelled],"
        " correlation: x, timeout: 2d}\n"
    )
    assert _codes(with_steps(one)) == []
    assert _codes(with_steps(several)) == []
    both = several.replace("signals:", "signal: paid, signals:")
    assert _codes(with_steps(both))[0] == "FLOW-SCHEMA-ONE-OF"
    neither = "    - {id: answer, type: wait_signal@1, correlation: x}\n"
    assert _codes(with_steps(neither))[0] == "FLOW-SCHEMA-ONE-OF"
    lone = several.replace("[paid, cancelled]", "[paid]")
    assert _codes(with_steps(lone))[0] == "FLOW-SCHEMA-RANGE"
    mail = (
        "    - {id: start, type: manual@1}\n"
        "    - id: payments\n"
        "      type: mail/received@1\n"
        "      connection: inbox\n"
        '      signal: {name: NAME, correlation: "${trigger.data.ref}", or_start: true}\n'
    )
    assert _codes(with_steps(several, triggers=mail.replace("NAME", "cancelled"))) == []
    assert _codes(with_steps(several, triggers=mail.replace("NAME", "refunded"))) == [
        "FLOW-SIGNAL-UNKNOWN"
    ]


def test_a_workflow_names_its_failure_handler() -> None:
    # ADR 0116: spec.on_failure, additive.
    step = "    - {id: go, type: wait@1, duration: 1m}\n"
    text = with_steps(step)
    handled = text.replace(
        "  triggers:", "  on_failure: {workflow: tell-ops, channel: ops-mail}\n  triggers:", 1
    )
    assert handled != text
    assert _codes(handled) == []
    bad = handled.replace("workflow: tell-ops", "workflow: Tell Ops")
    assert _codes(bad) == ["FLOW-SCHEMA-PATTERN"]
    extra = handled.replace("channel: ops-mail", "input: {x: 1}")
    assert _codes(extra) == ["FLOW-SCHEMA-UNKNOWN-FIELD"]
    # The handler changes what the workflow does: it is part of the behaviour.
    assert validate_text(handled).behaviour_digest != validate_text(text).behaviour_digest


SQL_PROBE = '"SELECT id FROM machines WHERE opc_node = :n"'


@pytest.mark.parametrize(
    "statement",
    [
        '"${trigger.data.query}"',
        '"SELECT id FROM machines WHERE ${trigger.data.column} = :n"',
        '"SELECT id FROM machines WHERE opc_node = :n ${trigger.data.tail}"',
    ],
)
def test_the_statement_of_a_sql_step_is_fixed_text(statement: str) -> None:
    """PLT-63-A1: an event, a form or a model never feeds the text of a SQL
    statement; values reach the provider as named parameters only."""
    text = read("valid/x1-machine-signal.yaml")
    probe = text.replace(SQL_PROBE, statement, 1)
    assert probe != text
    issues = validate_text(probe).issues
    assert [(i.code, i.path) for i in issues] == [
        ("FLOW-SQL-STATEMENT-DYNAMIC", "/spec/steps/0/input/statement")
    ]


def test_the_input_of_a_sql_step_is_not_one_expression() -> None:
    step = (
        "    - id: q\n      type: sql/query@1\n      connection: db\n"
        '      input: "${trigger.data}"\n'
    )
    assert "FLOW-SQL-STATEMENT-DYNAMIC" in _codes(with_steps(step))


def test_parameters_of_a_sql_step_and_other_providers_stay_expressions() -> None:
    sql = (
        "    - id: q\n      type: sql/execute@1\n      connection: db\n"
        '      input: {statement: "DELETE FROM t WHERE id = :i",\n'
        '              params: {i: "${trigger.data.id}"}}\n'
    )
    other = (
        "    - id: q\n      type: tickets/create@1\n      connection: desk\n"
        '      input: {statement: "${trigger.data.text}"}\n'
    )
    assert _codes(with_steps(sql)) == []
    assert _codes(with_steps(other)) == []


@pytest.mark.parametrize(
    ("steps", "pointer"),
    [
        (
            '    - {id: a, type: set@1, values: {}, when: "trigger.amount > 10"}\n',
            "/spec/steps/0/when",
        ),
        (
            "    - id: s\n      type: switch@1\n      cases:\n"
            '        - when: "amount ${trigger.amount}"\n'
            "          steps: [{id: a, type: set@1, values: {}}]\n",
            "/spec/steps/0/cases/0/when",
        ),
        (
            '    - id: r\n      type: repeat@1\n      max: 3\n      until: "true"\n'
            "      steps: [{id: a, type: set@1, values: {}}]\n",
            "/spec/steps/0/until",
        ),
        (
            '    - id: f\n      type: for@1\n      items: "a, b, c"\n'
            "      steps: [{id: a, type: set@1, values: {}}]\n",
            "/spec/steps/0/items",
        ),
    ],
)
def test_a_condition_or_list_is_one_whole_expression(steps: str, pointer: str) -> None:
    # Text instead of or around ${…} renders to a string: never true, no list.
    issues = validate_text(with_steps(steps)).issues
    assert [(i.code, i.path) for i in issues] == [("FLOW-EXPR-NOT-EXPRESSION", pointer)]


def test_a_condition_of_a_trigger_is_one_whole_expression() -> None:
    text = with_steps(
        "    - {id: a, type: set@1, values: {}}\n",
        triggers='    - {id: start, type: manual@1, when: "yes"}\n',
    )
    assert _codes(text) == ["FLOW-EXPR-NOT-EXPRESSION"]


@pytest.mark.parametrize(
    ("until", "ok"),
    [
        ("2027-01-04T08:00:00+01:00", True),
        ("2027-01-04T07:00:00Z", True),
        ("${now + duration('1h')}", True),
        ("2027-01-04T08:00:00", False),
        ("next monday", False),
    ],
)
def test_a_fixed_wait_until_is_a_time_with_its_zone(until: str, ok: bool) -> None:
    codes = _codes(with_steps(f'    - {{id: w, type: wait@1, until: "{until}"}}\n'))
    assert codes == ([] if ok else ["FLOW-WAIT-UNTIL-TIME"])


@pytest.mark.parametrize(
    "step",
    [
        "{id: ok, type: approval@1, assignees: {}, outcomes: [approve, reject]}",
        "{id: tell, type: notify@1, to: {}, text: Hello.}",
    ],
)
def test_an_empty_set_of_assignees_or_recipients_is_refused(step: str) -> None:
    assert "FLOW-SCHEMA-RANGE" in _codes(with_steps(f"    - {step}\n"))
