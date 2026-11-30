"""A step as the person against an OIDC target needs token exchange (FLO-18-A3, RFC 8693)."""

from __future__ import annotations

from papaia_flow_release.capabilities import NO_EXCHANGE_TEXT
from papaia_flow_release.lock import build
from release_cases import environment, registry

CODE = "FLOW-IDENTITY-NO-TOKEN-EXCHANGE"


def definition(run_as: str, steps: str) -> str:
    return (
        "apiVersion: flow.papaia/v1beta1\n"
        "kind: Workflow\n"
        "metadata: {name: t, folder: f}\n"
        "spec:\n"
        "  data_class: internal\n"
        f"  run_as: {run_as}\n"
        "  triggers: [{id: go, type: manual@1}]\n"
        "  steps:\n" + steps
    )


TICKET = "{id: a, type: tickets/create@1, timeout: 30s}"
PERSON_STEP = definition("{mode: caller}", f"    - {TICKET}\n")


def test_with_token_exchange_the_person_step_is_planned() -> None:
    """The identity provider exchanges tokens: the step runs as the person."""
    result = build(PERSON_STEP, registry(), environment())
    assert result.issues == []
    assert result.lock is not None


def test_without_token_exchange_the_person_step_is_refused_in_plain_text() -> None:
    env = environment(person_token_closed=frozenset({"tickets"}))
    result = build(PERSON_STEP, registry(), env)
    assert [(i.code, i.path) for i in result.issues] == [(CODE, "/spec/steps/0")]
    # No lock, so no deployment and no run under another identity.
    assert result.lock is None
    message = result.issues[0].message
    assert message == NO_EXCHANGE_TEXT
    assert "Verbindung" in message and "Dienstkonto" in message


def test_a_target_that_is_no_oidc_target_stays_open() -> None:
    env = environment(person_token_closed=frozenset({"sql"}))
    assert build(PERSON_STEP, registry(), env).issues == []


def test_the_same_step_under_a_service_account_is_planned() -> None:
    env = environment(person_token_closed=frozenset({"tickets"}))
    service = definition("{mode: service, identity: svc-flow-sa}", f"    - {TICKET}\n")
    assert build(service, registry(), env).issues == []
    block = definition(
        "{mode: caller, identity: svc-flow-sa}",
        f"    - {{id: b, type: block@1, as: service, steps: [{TICKET}]}}\n",
    )
    assert build(block, registry(), env).issues == []
