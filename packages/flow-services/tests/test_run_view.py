"""The run view: identity, duration, writing flag and plain error per step
(FL-07; FLO-08-A1, FLO-08-A2, FLO-08-A5; D-06). No database."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import pytest

from papaia_flow_engine.interface import RunView, StepView
from papaia_flow_services import run_view
from papaia_flow_services.run_view import (
    CONNECTION_WITHDRAWN,
    STEP_FAILED,
    STEP_UNAPPROVED,
    TARGET_FORBIDDEN,
    TARGET_UNREACHABLE,
)

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
D1 = "svc-flow-d1"
T0 = dt.datetime(2026, 11, 22, 9, 14, tzinfo=dt.UTC)


def _step(sid: str, status: str = "succeeded", **kw: Any) -> StepView:
    base: dict[str, Any] = {
        "attempts": 1,
        "not_sent": 0,
        "output": None,
        "started_at": T0,
        "finished_at": T0 + dt.timedelta(seconds=2.25),
    }
    return StepView(sid, status, **(base | kw))


def _view(*steps: StepView, identity: dict[str, Any] | None, **kw: Any) -> RunView:
    base: dict[str, Any] = {
        "run_id": 42,
        "workflow": "w",
        "folder": "f",
        "deployment_digest": "sha256:" + "a" * 64,
        "state_format": 1,
        "state": "succeeded",
        "position": len(steps),
        "wait_reason": None,
        "finished": True,
        "steps": steps,
        "compensation_pending": (),
        "compensated": (),
        "leased": False,
        "queue_state": None,
        "identity": identity,
    }
    return RunView(**(base | kw))


def _person_run(*steps: StepView, **kw: Any) -> RunView:
    identity = {
        "trigger": "manual",
        "identity_kind": "person",
        "subject": ANNA,
        "initiator": {"module_azp": "flow-console", "sub": ANNA},
    }
    return _view(*steps, identity=identity, started_by=ANNA, run_mode="caller", **kw)


def _service_run(*steps: StepView, **kw: Any) -> RunView:
    identity = {
        "trigger": "schedule",
        "identity_kind": "service",
        "subject": D1,
        "initiator": {"module_azp": "flow-engine", "sub": None},
    }
    return _view(*steps, identity=identity, run_mode="service", **kw)


def _decorated(view: RunView, **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "run_id": view.run_id,
        "steps": [{"id": s.id, "status": s.status, "error": s.error} for s in view.steps],
    }
    options: dict[str, Any] = {
        "names": {ANNA: "Anna Beispiel"},
        "effects": {},
        "actions": (),
    }
    return run_view.decorate(out, view, **(options | kw))


# -- identity per step (FLO-08-A1, D-06) ---------------------------------------------


def test_identity_column_names_the_person_of_a_person_run() -> None:
    out = _decorated(_person_run(_step("read"), _step("write")))
    assert [s["identity"] for s in out["steps"]] == [
        {"kind": "person", "subject": ANNA, "name": "Anna Beispiel"},
        {"kind": "person", "subject": ANNA, "name": "Anna Beispiel"},
    ]
    assert out["identity"] == {"kind": "person", "subject": ANNA, "name": "Anna Beispiel"}
    assert out["origin"] == {"trigger": "manual", "module": "flow-console"}


def test_identity_column_names_the_service_account_of_a_service_run() -> None:
    out = _decorated(_service_run(_step("read"), _step("write")))
    assert [s["identity"] for s in out["steps"]] == [
        {"kind": "service", "subject": D1, "name": D1},
        {"kind": "service", "subject": D1, "name": D1},
    ]
    assert out["origin"] == {"trigger": "schedule", "module": "flow-engine"}


def test_a_person_without_a_display_name_is_shown_by_a_short_id_never_a_mail() -> None:
    out = _decorated(_person_run(_step("a")), names={ANNA: "anna@example.org"})
    assert out["steps"][0]["identity"]["name"] == "Person 5f0c1e2a"
    out = _decorated(_person_run(_step("a")), names={})
    assert out["steps"][0]["identity"]["name"] == "Person 5f0c1e2a"


def test_a_run_from_before_named_identities_falls_back_to_its_start() -> None:
    old = _view(_step("a"), identity=None, started_by=ANNA, run_mode="caller")
    assert _decorated(old)["steps"][0]["identity"]["kind"] == "person"
    unnamed = _view(_step("a"), identity=None, started_by="", run_mode="service")
    assert _decorated(unnamed)["steps"][0]["identity"] is None
    assert _decorated(unnamed)["origin"] is None


def test_persons_lists_the_person_whose_name_the_view_needs() -> None:
    assert run_view.persons(_person_run(_step("a"))) == {ANNA}
    assert run_view.persons(_service_run(_step("a"))) == set()


# -- duration and writing flag (FLO-08-A1) ------------------------------------------


def test_duration_is_the_time_between_start_and_end_of_a_step() -> None:
    running = _step("b", "claimed", finished_at=None)
    out = _decorated(_person_run(_step("a"), running, _step("c", "pending", started_at=None)))
    assert [s["duration_s"] for s in out["steps"]] == [2.2, None, None]


EFFECTS = {"archive/read@1": "read", "archive/store@1": "write", "archive/mail@1": "send"}


def test_writing_steps_are_flagged_from_the_effect_of_their_capability() -> None:
    steps = (
        _step("r", type="archive/read@1", provider="archive", capability="read"),
        _step("w", type="archive/store@1", provider="archive", capability="store"),
        _step("s", type="archive/mail@1", provider="archive", capability="mail"),
        # Undeclared counts as writing (SE-70); a computed step calls nobody.
        _step("u", type="archive/gone@1", provider="archive", capability="gone"),
        _step("c", type="set@1"),
    )
    out = _decorated(_person_run(*steps), effects=EFFECTS)
    assert [s["writes"] for s in out["steps"]] == [False, True, True, True, False]


def test_an_mcp_step_has_the_declared_effect_of_its_tool() -> None:
    # As the planner plans it: provider and capability are the provider
    # names of server and tool; the registry knows the tool as
    # ``server/tool@1`` (capability_type).
    effects = {"tickets/list_tickets@1": "read", "tickets/close_ticket@1": "write"}
    steps = (
        _step("l", type="mcp@1", provider="tickets", capability="list_tickets"),
        _step("c", type="mcp@1", provider="tickets", capability="close_ticket"),
        _step("u", type="mcp@1", provider="tickets", capability="drop_all"),
        _step("x", type="mcp@1", provider="unknown_server", capability="list_tickets"),
    )
    out = _decorated(_service_run(*steps), effects=effects)
    assert [s["writes"] for s in out["steps"]] == [False, True, True, True]


@pytest.mark.parametrize("kind", ["llm", "state.get", "artifact.get"])
def test_reading_built_in_steps_are_not_flagged(kind: str) -> None:
    # The planner gives every effect step a provider, for a built-in its kind.
    step = _step("b", type=f"{kind}@1", provider=kind)
    assert _decorated(_person_run(step))["steps"][0]["writes"] is False


@pytest.mark.parametrize(
    "kind", ["state.set", "artifact.put", "notify", "emit", "answer", "approval", "future.kind"]
)
def test_other_built_in_steps_are_flagged_as_writing(kind: str) -> None:
    step = _step("b", type=f"{kind}@1", provider=kind)
    assert _decorated(_person_run(step))["steps"][0]["writes"] is True


def test_declared_names_the_capability_whose_effect_a_step_has() -> None:
    assert run_view.declared(_step("a", type="archive/read@2", provider="archive")) == (
        "archive",
        "archive/read@2",
    )
    mcp = _step("m", type="mcp@1", provider="tickets", capability="list_tickets")
    assert run_view.declared(mcp) == ("tickets", "tickets/list_tickets@1")
    assert run_view.declared(_step("l", type="llm@1", provider="llm")) is None
    assert run_view.declared(_step("c", type="set@1")) is None


def _manifest(provider: str, actions: dict[str, str]) -> dict[str, Any]:
    return {
        "metadata": {"name": provider, "version": "1.0.0"},
        "spec": {
            "actions": [
                {"name": n, "version": 1, "effect": e, "retry": "idempotent"}
                for n, e in actions.items()
            ]
        },
    }


async def _effects_of(view: RunView, manifests: dict[str, Any]) -> dict[str, str]:
    asked: list[str] = []

    async def manifest_of(name: str) -> dict[str, Any]:
        asked.append(name)
        found = manifests[name]
        if isinstance(found, Exception):
            raise found
        return dict(found)

    out = await run_view.effects(view, manifest_of)
    # Only the providers of the run's steps are looked up, each once.
    assert sorted(asked) == sorted(set(asked))
    return out


def test_effects_are_looked_up_only_for_the_providers_of_the_run() -> None:
    import asyncio  # noqa: PLC0415

    view = _person_run(
        _step("r", type="archive/read@1", provider="archive", capability="read"),
        _step("s", type="archive/store@1", provider="archive", capability="store"),
        _step("m", type="mcp@1", provider="tickets", capability="list_tickets"),
        _step("l", type="llm@1", provider="llm"),
    )
    manifests = {
        "archive": _manifest("archive", {"read": "read", "store": "write", "other": "send"}),
        "tickets": _manifest("tickets", {"list_tickets": "read"}),
    }
    got = asyncio.run(_effects_of(view, manifests))
    assert got == {
        "archive/read@1": "read",
        "archive/store@1": "write",
        "tickets/list_tickets@1": "read",
    }


def test_a_failing_catalogue_leaves_the_effect_undeclared_and_the_step_writing() -> None:
    import asyncio  # noqa: PLC0415

    view = _person_run(
        _step("r", type="archive/read@1", provider="archive", capability="read"),
        _step("m", type="mcp@1", provider="tickets", capability="list_tickets"),
    )
    manifests = {
        "archive": RuntimeError("catalogue down"),
        "tickets": _manifest("tickets", {"list_tickets": "read"}),
    }
    got = asyncio.run(_effects_of(view, manifests))
    assert got == {"tickets/list_tickets@1": "read"}
    out = _decorated(view, effects=got)
    assert [s["writes"] for s in out["steps"]] == [True, False]


# -- actions (FLO-08-A5) -------------------------------------------------------------


def _failed_run(make: Callable[..., RunView]) -> RunView:
    failed = _step("store", "failed", error={"class": "not_sent"})
    return make(failed, state="failed", failed_step="store")


def test_resume_of_a_caller_run_needs_a_person() -> None:
    view = _failed_run(_person_run)
    assert run_view.resumable(view, person=ANNA, service=False) is True
    # flow-api refuses it otherwise (FLOW-IDENTITY-SUBJECT-REFUSED).
    assert run_view.resumable(view, person=None, service=False) is False
    assert run_view.resumable(view, person=ANNA, service=True) is False


def test_resume_of_a_service_run_needs_no_person() -> None:
    view = _failed_run(_service_run)
    assert run_view.resumable(view, person=None, service=True) is True


def test_resume_needs_a_finished_failed_run_that_is_neither_erased_nor_restricted() -> None:
    assert run_view.resumable(_person_run(_step("a")), person=ANNA, service=False) is False
    running = _failed_run(lambda *s, **kw: _person_run(*s, **(kw | {"finished": False})))
    assert run_view.resumable(running, person=ANNA, service=False) is False
    erased = _failed_run(lambda *s, **kw: _person_run(*s, erased_at=T0, **kw))
    assert run_view.resumable(erased, person=ANNA, service=False) is False
    restricted = _failed_run(lambda *s, **kw: _person_run(*s, restricted=True, **kw))
    assert run_view.resumable(restricted, person=ANNA, service=False) is False


# -- plain error (FLO-08-A2) ---------------------------------------------------------


@pytest.mark.parametrize("cls", ["not_sent", "unknown_outcome", "retryable", "rate_limited"])
def test_an_unreachable_target_is_said_in_plain_words_with_attempts(cls: str) -> None:
    failed = _step("store", "failed", attempts=3, error={"class": cls, "detail": {"http": 503}})
    view = _person_run(failed, state="failed", failed_step="store")
    out = _decorated(view, actions=("resume", "cancel"))
    problem = out["steps"][0]["problem"]
    assert problem == {"code": TARGET_UNREACHABLE, "attempts": 3, "next": "resume"}
    assert out["problem"] == problem | {"step": "store"}


def test_the_next_action_without_the_right_to_resume_is_to_ask_the_operators() -> None:
    failed = _step("store", "failed", attempts=2, error={"class": "not_sent"})
    out = _decorated(_person_run(failed, state="failed"))
    assert out["steps"][0]["problem"]["next"] == "ask_operator"


def test_a_refusal_of_the_target_names_the_target_and_never_another_identity() -> None:
    failed = _step("store", "failed", error={"class": "forbidden", "detail": {"http": 403}})
    out = _decorated(_service_run(failed, state="failed"), actions=("resume",))
    assert out["steps"][0]["problem"] == {
        "code": TARGET_FORBIDDEN,
        "attempts": 1,
        "next": "ask_target_owner",
    }


def test_other_failures_have_a_general_code_and_no_detail() -> None:
    failed = _step("x", "failed", error={"class": "permanent", "detail": "Traceback (most ..."})
    out = _decorated(_person_run(failed, state="failed"))
    problem = out["steps"][0]["problem"]
    # The plain error carries code, attempts and next action only; the
    # technical detail stays in ``error``, shaped by the payload rights.
    assert problem == {"code": STEP_FAILED, "attempts": 1, "next": "ask_operator"}
    assert "Traceback" not in repr(problem)


def test_a_run_halted_by_a_withdrawn_connection_says_so_in_plain_words() -> None:
    """FLO-33-A2: the run halts before the step with the plain text
    "Verbindung nicht mehr freigegeben" (FLOW-CONNECTION-WITHDRAWN); the
    next action is to ask the owner of the connection."""
    done = _step("read")
    waiting = _step("store", "pending", attempts=0, started_at=None, finished_at=None)
    view = _person_run(
        done, waiting, state="paused", finished=False, position=1, hold_cause="connection_withdrawn"
    )
    out = _decorated(view, actions=("cancel",))
    problem = {"code": CONNECTION_WITHDRAWN, "attempts": 0, "next": "ask_connection_owner"}
    assert out["steps"][1]["problem"] == problem
    assert out["steps"][0]["problem"] is None
    assert out["problem"] == problem | {"step": "store"}
    assert CONNECTION_WITHDRAWN == "FLOW-CONNECTION-WITHDRAWN"


def test_a_run_halted_before_a_changed_capability_says_what_to_do() -> None:
    """SE-11, ADR 0066: the capability of the step is no longer the one the
    version was approved with. The run page names the step and the way
    out, a new version; resuming alone would halt again."""
    waiting = _step("read", "pending", attempts=0, started_at=None, finished_at=None)
    later = _step("store", "pending", attempts=0, started_at=None, finished_at=None)
    view = _service_run(
        waiting, later, state="paused", finished=False, position=0, hold_cause="unapproved"
    )
    out = _decorated(view, actions=("cancel",))
    problem = {"code": STEP_UNAPPROVED, "attempts": 0, "next": "submit_version"}
    assert out["steps"][0]["problem"] == problem
    assert out["steps"][1]["problem"] is None
    assert out["problem"] == problem | {"step": "read"}
    assert STEP_UNAPPROVED == "FLOW-STEP-UNAPPROVED"


def test_a_step_failed_on_a_connection_it_may_never_use_says_so() -> None:
    """A registry account of another person: sharing again cannot help, so
    the step failed; the plain text is the same."""
    failed = _step("store", "failed", attempts=0, error={"class": "connection_withdrawn"})
    out = _decorated(_service_run(failed, state="failed"), actions=("resume",))
    assert out["steps"][0]["problem"] == {
        "code": CONNECTION_WITHDRAWN,
        "attempts": 0,
        "next": "ask_connection_owner",
    }


@pytest.mark.parametrize(
    ("state", "cause"),
    [("paused", "kill_switch"), ("paused", None), ("running", "connection_withdrawn")],
)
def test_other_holds_carry_no_connection_problem(state: str, cause: str | None) -> None:
    waiting = _step("store", "pending", attempts=0, started_at=None, finished_at=None)
    view = _person_run(waiting, state=state, finished=False, position=0, hold_cause=cause)
    assert _decorated(view)["problem"] is None


def test_succeeded_steps_have_no_problem_and_the_run_none_either() -> None:
    out = _decorated(_person_run(_step("a")))
    assert out["steps"][0]["problem"] is None
    assert out["problem"] is None


def test_a_run_that_failed_before_any_step_names_its_code_without_a_step() -> None:
    refused = "FLOW-IDENTITY-SUBJECT-REFUSED"
    out = _decorated(_person_run(state="failed", position=0, error_code=refused))
    assert out["problem"] == {
        "code": "FLOW-STEP-FAILED",
        "attempts": 0,
        "next": "ask_operator",
        "step": "",
        "reason": "FLOW-IDENTITY-SUBJECT-REFUSED",
    }
    plain = _decorated(_person_run(state="failed", position=0))
    assert plain["problem"]["reason"] is None


@pytest.mark.parametrize(
    ("code", "actions", "following"),
    [
        ("FLOW-EXPR-TIMEOUT", ("resume",), "resume"),
        ("FLOW-EXPR-TIMEOUT", (), "ask_operator"),
        ("FLOW-EXPR-MEMORY", ("resume",), "check_input"),
        ("FLOW-EXPR-FAILED", ("resume",), "check_input"),
    ],
)
@pytest.mark.parametrize("before", [(), ("read",)])
def test_a_run_an_expression_ended_names_the_step_and_the_reason(
    before: tuple[str, ...], code: str, actions: tuple[str, ...], following: str
) -> None:
    """#242: the step of the expression was never started, so no row names it;
    with a step before it the page said that no step had run."""
    view = _person_run(
        *(_step(name) for name in before),
        state="failed",
        failed_step="store",
        error_class="expression",
        error_code=code,
    )
    assert _decorated(view, actions=actions)["problem"] == {
        "code": STEP_FAILED,
        "attempts": 0,
        "next": following,
        "step": "store",
        "reason": code,
    }


def test_an_expression_failure_without_a_stored_reason_reads_as_before() -> None:
    view = _person_run(state="failed", failed_step="store", error_class="expression")
    assert _decorated(view)["problem"]["step"] == ""


def test_a_run_an_end_step_stopped_names_that_step_and_no_retry() -> None:
    """Round 2, no. 12: an end step in a branch stopped the run with
    "failed" as built; the page named it "failed before any step"."""
    view = _person_run(
        _step("check"),
        state="failed",
        failed_step="check[0]/too-high",
        error_class="ended_failed",
    )
    out = _decorated(view, actions=("resume",))
    assert out["problem"] == {
        "code": STEP_FAILED,
        "attempts": 0,
        "next": "ended",
        "step": "check[0]/too-high",
    }


def test_a_step_with_values_it_cannot_use_asks_to_check_them_not_to_resume() -> None:
    failed = _step("write", "failed", error={"class": "invalid_input"})
    out = _decorated(_service_run(failed, state="failed"), actions=("resume",))
    assert out["steps"][0]["problem"] == {"code": STEP_FAILED, "attempts": 1, "next": "check_input"}


def test_actions_are_the_ones_the_server_allows() -> None:
    out = _decorated(_person_run(_step("a")), actions=("cancel",))
    assert out["actions"] == ["cancel"]


# -- held runs (FL-41, FLO-31-A1/A2; ADR 0157) ----------------------------------------


def _held_run(**kw: Any) -> RunView:
    waiting = _step("store", "pending", attempts=3, error={"class": "retryable"})
    return _service_run(
        _step("read"),
        waiting,
        **(
            {
                "state": "paused",
                "finished": False,
                "held": True,
                "failed_step": "store",
                "error_code": "FLOW-TARGET-UNREACHABLE",
            }
            | kw
        ),
    )


def test_a_held_run_shows_the_step_it_waits_at_and_offers_resume() -> None:
    view = _held_run()
    assert run_view.resumable(view, person=None, service=True) is True
    out = _decorated(view, actions=("resume", "cancel"))
    assert out["problem"] == {
        "code": "FLOW-TARGET-UNREACHABLE",
        "attempts": 3,
        "next": "resume",
        "step": "store",
    }
    assert [s["problem"] for s in out["steps"]][0] is None
    assert out["actions"] == ["resume", "cancel"]


def test_a_held_run_shows_its_own_problem_not_a_withdrawn_connection() -> None:
    """A run held after the retries of its step (ADR 0157) is continued by a
    person; even with ``connection_withdrawn`` as the cause of its last move
    it never shows FLOW-CONNECTION-WITHDRAWN (ADR 0158)."""
    view = _held_run(position=1, hold_cause="connection_withdrawn")
    out = _decorated(view, actions=("resume",))
    assert out["problem"]["code"] == "FLOW-TARGET-UNREACHABLE"
    assert [s["problem"] for s in out["steps"]][1]["code"] == "FLOW-TARGET-UNREACHABLE"


def test_a_held_run_without_the_right_asks_the_operators() -> None:
    out = _decorated(_held_run(), actions=("cancel",))
    assert out["problem"]["next"] == "ask_operator"


def test_a_restricted_or_erased_held_run_is_not_resumed() -> None:
    assert run_view.resumable(_held_run(restricted=True), person=None, service=True) is False
    assert run_view.resumable(_held_run(erased_at=T0), person=None, service=True) is False


# -- the run tree on the computed canvas (FL-07, FLOW-066) ---------------------------

TREE_DEFINITION = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: invoice, folder: demo, title: Rechnungseingang}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
      title: Von Hand
      config: {secret_hint: never-shown}
  steps:
    - id: read
      type: http/get@1
      title: Rechnung lesen
      input: {url: "https://erp.example/invoices/4711"}
    - id: guard
      type: try@1
      steps:
        - id: store
          type: archive/put@1
          input: {iban: DE00123456780000000000}
      catch:
        - id: tell
          type: notify@1
          input: {text: "Betrag 1234 EUR"}
    - id: route
      type: switch@1
      cases:
        - when: "${input.amount > 1000}"
          steps:
            - {id: approve, type: approval@1}
      default:
        - {id: book, type: set@1, values: {booked: true}}
"""


def test_the_tree_keeps_ids_types_titles_and_nesting_only() -> None:
    tree = run_view.tree(TREE_DEFINITION)
    assert tree == {
        "triggers": [{"id": "start", "type": "manual@1", "title": "Von Hand"}],
        "steps": [
            {"id": "read", "type": "http/get@1", "title": "Rechnung lesen"},
            {
                "id": "guard",
                "type": "try@1",
                "steps": [{"id": "store", "type": "archive/put@1"}],
                "catch": [{"id": "tell", "type": "notify@1"}],
            },
            {
                "id": "route",
                "type": "switch@1",
                "cases": [{"steps": [{"id": "approve", "type": "approval@1"}]}],
                "default": [{"id": "book", "type": "set@1"}],
            },
        ],
    }
    shown = repr(tree)
    for value in ("erp.example", "DE00", "1234", "never-shown", "amount", "booked"):
        assert value not in shown


def test_the_tree_of_a_definition_that_does_not_load_is_none() -> None:
    assert run_view.tree("spec: [unclosed") is None
    assert run_view.tree("") is None


def test_the_tree_leaves_out_overlong_titles_and_odd_ids() -> None:
    long_title = "x" * 300
    text = TREE_DEFINITION.replace("title: Rechnung lesen", f"title: {long_title}")
    tree = run_view.tree(text)
    assert tree is not None
    assert "title" not in tree["steps"][0]


def test_the_tree_stops_at_its_size_limit() -> None:
    steps = "\n".join(f"    - {{id: s{i}, type: set@1}}" for i in range(run_view.TREE_MAX + 5))
    text = TREE_DEFINITION.split("  steps:\n", 1)[0] + "  steps:\n" + steps + "\n"
    assert run_view.tree(text) is None


# -- technical details for flow-admin (FLO-08-A2, FLOW-066) --------------------------


def test_details_name_ids_attempts_timings_and_codes() -> None:
    failed = _step(
        "store",
        "failed",
        attempts=3,
        not_sent=1,
        type="archive/put@1",
        provider="archive",
        capability="put",
        error={"class": "retryable", "code": "HTTP-503", "message": "IBAN DE00 refused"},
    )
    view = _person_run(
        _step("read", type="http/get@1", provider="http"),
        failed,
        state="failed",
        failed_step="store",
        error_class="retryable",
        error_code="HTTP-503",
        correlation_id="c0ffee00-1111-4222-8333-944455556666",
        traceparent="00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        retry_of=41,
        origin_run=40,
        started_at=T0,
        input={"iban": "DE00"},
        output={"secret": "x"},
    )
    out = run_view.details(view)
    assert out["run_id"] == 42
    assert out["correlation_id"] == "c0ffee00-1111-4222-8333-944455556666"
    assert out["trace_id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert out["deployment_digest"] == "sha256:" + "a" * 64
    assert (out["retry_of"], out["origin_run"]) == (41, 40)
    assert (out["failed_step"], out["error_class"], out["error_code"]) == (
        "store",
        "retryable",
        "HTTP-503",
    )
    assert out["started_at"] == T0.isoformat()
    second = out["steps"][1]
    assert second == {
        "id": "store",
        "status": "failed",
        "type": "archive/put@1",
        "provider": "archive",
        "capability": "put",
        "attempts": 3,
        "not_sent": 1,
        "started_at": T0.isoformat(),
        "finished_at": (T0 + dt.timedelta(seconds=2.25)).isoformat(),
        "duration_s": 2.2,
        "error_class": "retryable",
        "error_code": "HTTP-503",
        "error_reason": None,
    }
    assert out["error_reason"] is None


def test_details_name_the_reason_code_of_a_refused_step() -> None:
    """FLOW-112: the reason code a provider names for a refusal is shown next
    to the error class, for the step and for the run; a reason that is no
    code (free text, a value) is left out."""
    refused = _step(
        "write",
        "failed",
        provider="files",
        capability="write_file",
        # As the engine keeps it: the worker's output is the detail.
        error={
            "class": "auth",
            "detail": {"class": "auth", "message": "secret_unredeemable",
                       "reason": "secret_unredeemable"},
        },
    )  # fmt: skip
    view = _person_run(refused, state="failed", failed_step="write", error_class="auth")
    out = run_view.details(view)
    assert out["steps"][0]["error_class"] == "auth"
    assert out["steps"][0]["error_reason"] == "secret_unredeemable"
    assert (out["error_class"], out["error_reason"]) == ("auth", "secret_unredeemable")
    leaked = _step(
        "write", "failed", error={"class": "auth", "detail": {"reason": "token eyJabc of anna"}}
    )
    shown = run_view.details(_person_run(leaked, state="failed", failed_step="write"))
    assert shown["steps"][0]["error_reason"] is None
    assert shown["error_reason"] is None


def test_details_never_carry_payload_or_messages() -> None:
    failed = _step(
        "store",
        "failed",
        output={"iban": "DE00123456780000000000"},
        error={
            "class": "permanent",
            "code": "anna@example.org refused",
            "message": "Betrag 1234 EUR",
            "detail": {"trace": "Traceback ..."},
        },
    )
    view = _person_run(
        failed,
        state="failed",
        error_code="see payload: DE00123456780000000000",
        stuck_reason="free text with Betrag 1234",
        input={"iban": "DE00123456780000000000"},
        output={"total": 1234},
    )
    out = run_view.details(view)
    shown = repr(out)
    for value in ("DE00", "1234", "anna@", "Traceback", "message", "iban", "input", "output"):
        assert value not in shown
    assert out["steps"][0]["error_class"] == "permanent"
    assert out["steps"][0]["error_code"] is None
    assert out["error_code"] is None
    assert out["stuck_reason"] is None


# -- the waiting step (issue 291, ADR 0236) ------------------------------------------

WAITING = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: w, folder: f}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-d1}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: release
      title: "  Purchase\\n approval  "
      type: approval@1
      assignees: {persons: [P-ben]}
      outcomes: [ok]
      details: {Item: "${trigger.data.item}"}
    - id: route
      type: switch@1
      cases:
        - when: "true"
          steps:
            - id: fill
              type: approval@1
              title: Cost centre
              assignees: {persons: [P-ben]}
              outcomes: [ok]
              form: {schema: {type: object, properties: {cc: {type: string}}}}
    - {id: pause, type: wait@1, duration: PT1H}
"""


def _waiting(step_id: str, reason: str | None, state: str = "waiting") -> RunView:
    steps = (_step("release", "succeeded"), _step(step_id, "waiting"))
    return _view(*steps, identity=None, state=state, position=1, wait_reason=reason, finished=False)


def test_a_waiting_run_names_its_step_with_title_and_kind() -> None:
    view = _view(
        _step("release", "waiting"),
        identity=None,
        state="waiting",
        position=0,
        wait_reason="approval",
        finished=False,
    )
    assert run_view.waiting_step(view, WAITING) == {
        "id": "release",
        "title": "Purchase approval",
        "kind": "approval",
    }


def test_a_step_in_a_branch_is_found_by_the_last_part_of_its_path() -> None:
    assert run_view.waiting_step(_waiting("route[0]/fill", "approval"), WAITING) == {
        "id": "route[0]/fill",
        "title": "Cost centre",
        "kind": "form",
    }


def test_without_a_title_the_id_of_the_step_is_shown() -> None:
    assert run_view.waiting_step(_waiting("pause", "timer"), WAITING) == {
        "id": "pause",
        "title": "pause",
        "kind": "timer",
    }
    # A step the definition does not know (or no definition) keeps its run id.
    assert run_view.waiting_step(_waiting("gone[1]/x", "signal"), WAITING) == {
        "id": "gone[1]/x",
        "title": "gone[1]/x",
        "kind": "signal",
    }
    assert run_view.waiting_step(_waiting("pause", "backoff"), None) == {
        "id": "pause",
        "title": "pause",
        "kind": "retry",
    }
    odd = run_view.waiting_step(_waiting("pause", "odd"), "not: [yaml")
    assert odd is not None and odd["kind"] == "other"


def test_only_a_waiting_run_names_a_waiting_step() -> None:
    for state in ("running", "paused", "succeeded", "needs_reauth"):
        assert run_view.waiting_step(_waiting("pause", "timer", state=state), WAITING) is None
    out_of_range = _view(identity=None, state="waiting", position=3, wait_reason="timer")
    assert run_view.waiting_step(out_of_range, WAITING) is None


def test_the_waiting_step_carries_no_settings_of_the_step() -> None:
    shown = run_view.waiting_step(_waiting("release", "approval"), WAITING)
    assert shown is not None
    assert set(shown) == {"id", "title", "kind"}
    assert "trigger.data" not in str(shown) and "P-ben" not in str(shown)
