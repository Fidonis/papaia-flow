"""``flowctl smoke`` (FLO-20, SA-05).

The list holds every checkpoint of FLO-20-A1 in order; a checkpoint that
fails is named "nicht bestanden" with its reason, the later ones that need
it "nicht geprüft", and the exit code is not 0 (FLO-20-A2). The counts of
persons, workflows and connections are the same before and after
(FLO-20-A3, "Bestand unverändert"). The check persons are removed in every
case, also after a failure and after an interrupt.
"""

from __future__ import annotations

import json
import signal
import socket
from typing import Any

import pytest
from harness import HEALTHY, Delivery

OK, FAILED, REFUSED = 0, 1, 3
EVERY_CHECKPOINT = [
    "services",
    "readiness",
    "edge",
    "http-redirect",
    "api-without-token",
    "default-passwords",
    "roles",
    "directory",
    "check-persons",
    "code-sign-in",
    "example",
    "webhook-without-token",
    "schedule-without-sa",
    "self-approval",
    "chain",
    "secrets",
    "inventory",
    "check-persons-removed",
]
FUNCTIONAL = [
    "example",
    "webhook-without-token",
    "schedule-without-sa",
    "self-approval",
    "inventory",
]


def _installed(delivery: Delivery) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    done = delivery.run("install", "--host", "flow.example.com", "--port", str(port))
    assert done.code == OK, done.err


def _protocol(delivery: Delivery) -> list[dict[str, Any]]:
    files = sorted((delivery.home / "logs").glob("smoke-*.jsonl"))
    assert files, "no protocol of the smoke test"
    return [json.loads(line) for line in files[-1].read_text().splitlines()]


def test_smoke_passes_and_lists_every_checkpoint(delivery: Delivery) -> None:
    _installed(delivery)
    done = delivery.run("smoke")
    assert done.code == OK, done.out + done.err
    lines = _protocol(delivery)
    head, checkpoints = lines[0], lines[1:]
    assert head["version"] == (delivery.home / "VERSION").read_text().strip()
    assert [c["checkpoint"] for c in checkpoints] == EVERY_CHECKPOINT
    assert {c["result"] for c in checkpoints} == {"bestanden"}
    titles = [c["title"] for c in checkpoints]
    for title in (
        "Anmeldung einer Person über den Code-Weg",
        "Beispielablauf Webhook → Schritt → Freigabe durch zweite Person → Abschluss",
        "Webhook ohne Token 401",
        "Zeitplan ohne Dienstkonto abgelehnt",
        "Selbstfreigabe abgelehnt",
        "Prüfkette verifiziert",
        "Bestand unverändert",
        "Verzeichnis gefüllt",
        "Geheimnisse wie im Vertrag",
    ):
        assert title in titles
    for checkpoint in checkpoints:
        assert checkpoint["title"] in done.out
    assert "nicht bestanden" not in done.out


def test_a_stopped_database_fails_the_smoke_and_names_the_checkpoint(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    services = {**HEALTHY, "flow-db": ["exited", ""], "flow-control": ["running", "unhealthy"]}
    delivery.scenario(services=services, exec={"flow-control": 1, "flow-api": 1})
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = {c["checkpoint"]: c for c in _protocol(delivery)[1:] if c["result"] != "bestanden"}
    assert failed["services"]["result"] == "nicht bestanden"
    assert "flow-db" in failed["services"]["detail"]
    assert "flow-control" in failed["readiness"]["detail"]
    assert "nicht bestanden  Dienste bereit" in done.out
    # The checkpoints that need the database are not checked; nothing is created.
    for name in (
        "roles", "directory", "check-persons", "code-sign-in", *FUNCTIONAL, "chain", "secrets",
    ):  # fmt: skip
        assert failed[name]["result"] == "nicht geprüft", name
    assert "nicht geprüft    Prüfkette verifiziert" in done.out
    assert delivery.scenario()["check_persons"] == 0


def test_a_missing_service_fails_the_smoke(delivery: Delivery) -> None:
    _installed(delivery)
    services = {k: v for k, v in HEALTHY.items() if k != "flow-worker"}
    delivery.scenario(services=services)
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = [c for c in _protocol(delivery)[1:] if c["result"] == "nicht bestanden"]
    assert [c["checkpoint"] for c in failed] == ["services"]
    assert "flow-worker" in failed[0]["detail"]
    unchecked = [c["checkpoint"] for c in _protocol(delivery)[1:] if c["result"] == "nicht geprüft"]
    # Nothing that needs the services is tried: no check person, no sign-in.
    assert unchecked == [
        "roles", "directory", "check-persons", "code-sign-in", *FUNCTIONAL[:-1], "chain",
        "secrets", "inventory",
    ]  # fmt: skip


def test_smoke_creates_nothing_in_the_installation(delivery: Delivery) -> None:
    """Persons, workflows and connections stay as they were (FLO-20-A3): the
    one action is the check persons, created for the run and removed."""
    _installed(delivery)
    before = len(delivery.calls())
    assert delivery.run("smoke").code == OK
    assert delivery.scenario()["check_persons"] == 0
    sign_ins = 0
    for call in delivery.calls()[before:]:
        verbs = [a for a in call if a in ("up", "run", "down", "exec", "ps")][:1]
        if "/opt/flow-smoke/smoke_flow.py" in call:
            # The functional checkpoints act in the check folder only, as
            # the check persons; their objects stay there (ADR 0176).
            continue
        if verbs == ["run"]:
            # The check persons, and the read of the realm roles.
            assert call[call.index("flow-idp-setup") + 1] in ("check-persons", "check-roles"), call
            continue
        assert verbs in (["ps"], ["exec"]), call
        # A probe reads: no request method that writes appears in it. The one
        # exception is the sign-in with default passwords, which goes to the
        # token endpoint only and has to be refused (FLO-18-A1).
        text = " ".join(call)
        assert not any(word in text for word in ("PUT", "DELETE", "PATCH"))
        if "POST" in text:
            assert "/realms/master/protocol/openid-connect/token" in text
            assert "grant_type" in text
            sign_ins += 1
    assert sign_ins == 1


def test_smoke_needs_an_installation(delivery: Delivery) -> None:
    done = delivery.run("smoke")
    assert done.code == REFUSED
    assert delivery.verbs() == []
    assert not (delivery.home / "logs").exists()


def test_smoke_in_english_keeps_the_result_words_of_the_protocol(delivery: Delivery) -> None:
    _installed(delivery)
    done = delivery.run("smoke", env={"FLOWCTL_LANG": "en"})
    assert done.code == OK
    assert "passed" in done.out
    assert {c["result"] for c in _protocol(delivery)[1:]} == {"bestanden"}


def test_a_failing_sign_in_names_it_and_leaves_the_functional_checkpoints_unchecked(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    delivery.scenario(sign_in=[3])
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert results["code-sign-in"]["result"] == "nicht bestanden"
    assert "Kennwort abgelehnt" in results["code-sign-in"]["detail"]
    for name in FUNCTIONAL:
        assert results[name]["result"] == "nicht geprüft", name
        assert "code-sign-in" in results[name]["detail"]
    # The chain needs no person: it is checked all the same.
    assert results["chain"]["result"] == "bestanden"
    assert not (delivery.bin / "smoke-flow.log").exists()
    assert delivery.scenario()["check_persons"] == 0
    assert "Anmeldung einer Person über den Code-Weg: flow-check-1: Kennwort abgelehnt" in done.out


def test_a_failed_example_names_it_and_the_dependent_part_is_unchecked(delivery: Delivery) -> None:
    _installed(delivery)
    delivery.scenario(
        smoke_flow={
            "example": ["failed", "Lauf / run failed"],
            "self-approval": ["skipped", "example"],
        }
    )
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert (results["example"]["result"], results["example"]["detail"]) == (
        "nicht bestanden",
        "Lauf / run failed",
    )
    assert results["self-approval"]["result"] == "nicht geprüft"
    for name in ("webhook-without-token", "schedule-without-sa", "chain", "inventory"):
        assert results[name]["result"] == "bestanden", name
    assert "nicht bestanden  Beispielablauf" in done.out
    assert "Rauchtest nicht bestanden: 2 Prüfpunkt(e)." in done.out
    assert delivery.scenario()["check_persons"] == 0


def test_a_count_difference_fails_the_inventory_and_names_the_counts(delivery: Delivery) -> None:
    _installed(delivery)
    shown = "persons 4→5, workflows 2→2, connections 1→1"
    delivery.scenario(smoke_flow={"inventory": ["failed", shown]})
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert (results["inventory"]["result"], results["inventory"]["detail"]) == (
        "nicht bestanden",
        shown,
    )
    assert f"Bestand unverändert: {shown}" in done.out


@pytest.mark.parametrize(("code", "word"), [(1, "Befunde"), (2, "nicht prüfbar")])
def test_a_chain_that_does_not_verify_fails(delivery: Delivery, code: int, word: str) -> None:
    _installed(delivery)
    delivery.scenario(chain=code)
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert results["chain"]["result"] == "nicht bestanden"
    assert word in results["chain"]["detail"]
    chain = [c for c in delivery.calls() if "--chain" in c]
    assert chain
    assert chain[0][chain[0].index("-T") + 1 :] == ["flow-control", "flow-doctor", "--chain"]


def test_a_secret_the_contract_does_not_declare_fails_by_name(delivery: Delivery) -> None:
    """FLOW-112: a connection that holds a secret its contract does not
    declare (stored before the delivery refused it) is named with the
    secret's name, never its value; the rest of the smoke test runs."""
    _installed(delivery)
    delivery.scenario(secrets=1)
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert results["secrets"]["title"] == "Geheimnisse wie im Vertrag"
    assert results["secrets"]["result"] == "nicht bestanden"
    assert (
        results["secrets"]["detail"] == "sa-stock-files: token (Vertrag files@1 sieht es nicht vor)"
    )
    assert results["inventory"]["result"] == "bestanden"
    doctor = [c for c in delivery.calls() if "--secrets" in c]
    assert doctor[0][doctor[0].index("-T") + 1 :] == ["flow-control", "flow-doctor", "--secrets"]
    delivery.scenario(secrets=2)
    done = delivery.run("smoke")
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert results["secrets"]["result"] == "nicht bestanden"
    assert "nicht prüfbar" in results["secrets"]["detail"]


def test_the_three_persons_reach_the_helper_on_stdin_only(delivery: Delivery) -> None:
    _installed(delivery)
    done = delivery.run("smoke")
    assert done.code == OK
    (given,) = [
        json.loads(line) for line in (delivery.bin / "smoke-flow.log").read_text().splitlines()
    ]
    drawn = (delivery.bin / "drawn.log").read_text().split()
    assert given == "".join(f"flow-check-{n}\n{p}\n" for n, p in enumerate(drawn, 1))
    call = next(c for c in delivery.calls() if "/opt/flow-smoke/smoke_flow.py" in c)
    assert call[call.index("-T") + 1 :][:3] == [
        "flow-api",
        "python3",
        "/opt/flow-smoke/smoke_flow.py",
    ]
    printed = (
        done.out + done.err + "\n".join(p.read_text() for p in (delivery.home / "logs").rglob("*"))
    )
    assert not any(p in printed or p in json.dumps(delivery.calls()) for p in drawn)


def test_the_directory_is_reconciled_before_the_check_persons_act(delivery: Delivery) -> None:
    _installed(delivery)
    assert delivery.run("smoke").code == OK
    calls = delivery.calls()
    create = next(i for i, c in enumerate(calls) if "check-persons" in c and "create" in c)
    reconcile = next(i for i, c in enumerate(calls) if "reconcile-directory" in c)
    sign_in = next(i for i, c in enumerate(calls) if "/opt/flow-smoke/sign_in.py" in c)
    assert create < reconcile < sign_in
    assert calls[reconcile][calls[reconcile].index("-T") + 1 :] == [
        "flow-control",
        "flow-control",
        "reconcile-directory",
    ]


def test_a_failed_reconciliation_fails_the_check_persons_and_removes_them(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    delivery.scenario(reconcile=1)
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert results["check-persons"]["result"] == "nicht bestanden"
    assert "reconcile-directory" in results["check-persons"]["detail"]
    assert results["code-sign-in"]["result"] == "nicht geprüft"
    assert delivery.scenario()["check_persons"] == 0


def test_an_interrupt_during_the_functional_checkpoints_removes_the_check_persons(
    delivery: Delivery,
) -> None:
    _installed(delivery)
    # flowctl smoke takes no lock; the stand-in signals the flowctl above it.
    delivery.scenario(kill={"verb": "smoke-flow", "signal": int(signal.SIGTERM), "parent": True})
    done = delivery.run("smoke")
    assert done.code != OK
    assert delivery.scenario()["check_persons"] == 0
    assert not list((delivery.home / "run").glob("*"))


def test_a_filled_directory_passes_by_the_doctor_alone(delivery: Delivery) -> None:
    """The first pass of flow-control filled the directory: the checkpoint
    reads it with flow-doctor --directory and reconciles nothing itself."""
    _installed(delivery)
    assert delivery.run("smoke").code == OK
    calls = delivery.calls()
    doctor = [i for i, c in enumerate(calls) if "--directory" in c]
    assert len(doctor) == 1
    assert calls[doctor[0]][calls[doctor[0]].index("-T") + 1 :] == [
        "flow-control",
        "flow-doctor",
        "--directory",
    ]
    create = next(i for i, c in enumerate(calls) if "check-persons" in c and "create" in c)
    assert doctor[0] < create
    assert not any("reconcile-directory" in c for c in calls[: doctor[0]])


def test_an_empty_directory_fails_the_checkpoint_by_name(delivery: Delivery) -> None:
    """No active person after a pass of its own: "Verzeichnis gefüllt" fails
    in plain text; what needs the directory is not checked."""
    _installed(delivery)
    delivery.scenario(directory=1)
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    assert results["directory"]["title"] == "Verzeichnis gefüllt"
    assert results["directory"]["result"] == "nicht bestanden"
    assert "keine aktive Person" in results["directory"]["detail"]
    assert "nicht bestanden  Verzeichnis gefüllt: keine aktive Person" in done.out
    # It tried one reconciliation of its own before it judged.
    calls = delivery.calls()
    doctor = [i for i, c in enumerate(calls) if "--directory" in c]
    assert len(doctor) == 2  # noqa: PLR2004
    assert any("reconcile-directory" in c for c in calls[doctor[0] : doctor[1]])
    assert results["check-persons"]["result"] == "nicht geprüft"
    assert delivery.scenario()["check_persons"] == 0


def test_a_refused_reconciliation_names_status_and_address(delivery: Delivery) -> None:
    """The reason of an empty directory reaches the operator: the status of
    the administration API and its address, never a token."""
    _installed(delivery)
    delivery.scenario(directory=1, reconcile=1)
    done = delivery.run("smoke")
    assert done.code == FAILED
    results = {c["checkpoint"]: c for c in _protocol(delivery)[1:]}
    detail = results["directory"]["detail"]
    assert "HTTP 401" in detail
    assert "https://flow-idp:8443/idp/admin/realms/flow" in detail
    assert "Bearer" not in detail
