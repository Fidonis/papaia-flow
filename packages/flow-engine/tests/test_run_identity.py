"""Every run acts as a named person or a declared service account (FL-14,
D-06; FLO-28, PLT-15). A start without one creates no run."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest

from papaia_flow_engine.interface import RunStart
from papaia_flow_engine.pg import PgExecutionLayer
from papaia_flow_engine.run_identity import (
    EVENT_NO_SA,
    EVENTS_ACCOUNT,
    MISSING,
    SCHEDULE_NO_SA,
    RunIdentity,
    RunIdentityError,
    for_run,
)

DIGEST = "sha256:" + "a" * 64
ANNA = "5f0c1e2a-1111-4222-8333-944455556666"


def _start(**kw: Any) -> RunStart:
    return RunStart(workflow="w", folder="f", deployment_digest=DIGEST, **kw)


class _NoPool:
    """A pool that fails the test when the layer touches the database."""

    def acquire(self) -> Any:
        raise AssertionError("a start without identity reached the database")


def test_a_run_without_identity_is_refused_with_a_plain_message() -> None:
    layer = PgExecutionLayer(_NoPool(), 1, planner=object())  # type: ignore[arg-type]
    with pytest.raises(RunIdentityError) as caught:
        asyncio.run(layer.start(_start()))
    assert caught.value.code == MISSING
    assert caught.value.text_de == (
        "Dieser Lauf hat keine benannte Identität und wird nicht gestartet."
    )
    assert caught.value.text_en == "This run has no named identity and is not started."


@pytest.mark.parametrize(
    ("trigger", "code", "text"),
    [
        ("schedule", SCHEDULE_NO_SA, "Zeitgesteuerte Abläufe brauchen ein Dienstkonto."),
        ("event", EVENT_NO_SA, "Abläufe, die von selbst starten, laufen unter einem Dienstkonto."),
        ("manual", MISSING, "Dieser Lauf hat keine benannte Identität und wird nicht gestartet."),
    ],
)
def test_a_service_run_without_a_declared_account_is_refused(
    trigger: str, code: str, text: str
) -> None:
    with pytest.raises(RunIdentityError) as caught:
        for_run(trigger, "service", service_account=None)
    assert (caught.value.code, caught.value.text_de) == (code, text)


@pytest.mark.parametrize("trigger", ["schedule", "event"])
def test_a_run_no_person_started_never_acts_as_a_person(trigger: str) -> None:
    with pytest.raises(RunIdentityError):
        for_run(trigger, "caller", person=ANNA)
    # Only as the owner stored with the release (ADR 0214), never as a
    # person the event names.
    with pytest.raises(RunIdentityError, match="names no owner"):
        for_run(trigger, "owner", person=ANNA)
    identity = for_run(trigger, "owner", owner=ANNA)
    assert (identity.identity_kind, identity.subject) == ("person", ANNA)


def test_only_the_owner_starts_a_run_as_the_owner_by_hand() -> None:
    assert for_run("manual", "owner", person=ANNA, owner=ANNA).subject == ANNA
    with pytest.raises(RunIdentityError) as caught:
        for_run("manual", "owner", person="P-ben", owner=ANNA)
    assert caught.value.code == "FLOW-OWNER-ONLY"
    with pytest.raises(RunIdentityError, match="names no owner"):
        for_run("schedule", "owner", owner="svc-flow-reports")


def test_a_caller_run_acts_as_the_person_who_started_it() -> None:
    identity = for_run(
        "module", "caller", person=ANNA, initiator_azp="papaia-studio-gateway", initiator_sub=ANNA
    )
    assert identity.as_record() == {
        "trigger": "module",
        "identity_kind": "person",
        "subject": ANNA,
        "initiator": {"module_azp": "papaia-studio-gateway", "sub": ANNA},
    }
    with pytest.raises(RunIdentityError, match="no person"):
        for_run("manual", "caller", person="")


def test_a_run_started_in_the_assistant_has_the_origin_assistant() -> None:
    # FL-26, FLO-39-A1: the person is the identity, the assistant's client
    # the initiator, "assistant" the origin.
    identity = for_run(
        "assistant", "caller", person=ANNA, initiator_azp="papaia-assist", initiator_sub=ANNA
    )
    assert identity.as_record()["trigger"] == "assistant"
    assert identity.identity_kind == "person"
    assert RunIdentity.from_record(identity.as_record()) == identity
    service = for_run("assistant", "service", service_account="svc-flow-sales", person=ANNA)
    assert (service.trigger, service.subject) == ("assistant", "svc-flow-sales")


def test_an_event_run_acts_as_its_declared_account() -> None:
    identity = for_run("event", "service", service_account=EVENTS_ACCOUNT)
    assert (identity.identity_kind, identity.subject) == ("service", "svc-flow-events")


@pytest.mark.parametrize(
    "subject", ["", "system", "SYSTEM", "flow", "admin", "anonymous", " ", "a b", "x" * 256]
)
def test_a_subject_is_never_empty_or_collective(subject: str) -> None:
    with pytest.raises(RunIdentityError):
        RunIdentity("manual", "person", subject)


@pytest.mark.parametrize(
    "account", ["flow-sa-office", "svc-flow-", "svc-studio-x", "svc-flow-Upper", "system"]
)
def test_a_service_account_is_named_svc_flow_purpose(account: str) -> None:
    with pytest.raises(RunIdentityError, match="svc-flow-<purpose>|names nobody"):
        RunIdentity("webhook", "service", account)


def test_a_person_is_not_a_service_account_and_modes_without_identity_are_refused() -> None:
    with pytest.raises(RunIdentityError, match="not a service account"):
        RunIdentity("manual", "person", "svc-flow-reports")
    for mode in ("approver", ""):
        with pytest.raises(RunIdentityError, match="names no identity"):
            for_run("manual", mode, person=ANNA, service_account="svc-flow-reports")
    with pytest.raises(RunIdentityError, match="unknown trigger"):
        RunIdentity("cron", "service", "svc-flow-reports")
    with pytest.raises(RunIdentityError, match="person or service"):
        RunIdentity("manual", "group", ANNA)


def test_the_plain_form_round_trips_and_unknown_fields_are_refused() -> None:
    identity = for_run("webhook", "service", service_account="svc-flow-orders")
    assert RunIdentity.of(dataclasses.asdict(identity)) == identity
    with pytest.raises(RunIdentityError, match="unknown fields"):
        RunIdentity.of({**dataclasses.asdict(identity), "fallback": "system"})
    with pytest.raises(RunIdentityError, match="trigger, identity_kind and subject"):
        RunIdentity.of({"trigger": "webhook"})
    with pytest.raises(RunIdentityError) as caught:
        RunIdentity.of(None, "schedule")
    assert caught.value.code == SCHEDULE_NO_SA
    with pytest.raises(RunIdentityError, match="initiator_azp"):
        RunIdentity("manual", "person", ANNA, initiator_azp="a\nb")


def test_the_start_carries_an_identity_that_matches_its_mode_and_person() -> None:
    person = for_run("manual", "caller", person=ANNA)
    start = _start(run_mode="caller", started_by=ANNA, identity=dataclasses.asdict(person))
    assert start.identity == person
    assert RunStart(**dataclasses.asdict(start)) == start
    with pytest.raises(ValueError, match="started_by"):
        _start(run_mode="caller", started_by="someone-else", identity=person)
    with pytest.raises(ValueError, match="run mode"):
        _start(run_mode="service", started_by=ANNA, identity=person)
    service = for_run("schedule", "service", service_account="svc-flow-reports")
    with pytest.raises(ValueError, match="run mode"):
        _start(run_mode="caller", started_by=ANNA, identity=service)
    assert _start(identity=service).identity == service
