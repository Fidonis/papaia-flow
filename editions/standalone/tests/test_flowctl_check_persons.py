"""Check persons and check accounts of the smoke test (FLO-20-A1, A3; BE-33).

Bundled: the smoke test creates three check persons for its run and removes
them at its end; the passwords live in a file of its run directory (0600)
only while it runs. External: the operator enters three check accounts with
``flowctl check-accounts``; the smoke test signs them in and creates nothing;
upgrade and restore refuse to start without them.
"""

from __future__ import annotations

import json
import socket
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml
from harness import Delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
ISSUER = "https://id.example.org/realms/works"
PERSON = "7d3f0c1e-1111-4222-8333-444455556666"
PASSWORDS = (
    "first-check-password-of-the-test",
    "second-check-password-of-the-test",
    "third-check-password-of-the-test",
)
FUNCTIONAL = ["example", "webhook-without-token", "schedule-without-sa", "self-approval"]


def _port() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


def _bundled(delivery: Delivery) -> None:
    assert delivery.run("install", "--host", "flow.example.com", "--port", _port()).code == OK


def _external(delivery: Delivery) -> None:
    done = delivery.run(
        "install", "--host", "flow.example.com", "--port", _port(),
        "--idp=external", "--issuer", ISSUER, "--admin", PERSON,
    )  # fmt: skip
    assert done.code == OK, done.err
    assert "./flowctl check-accounts --file" in done.out


def _protocol(delivery: Delivery) -> list[dict[str, Any]]:
    files = sorted((delivery.home / "logs").glob("smoke-*.jsonl"))
    return [json.loads(line) for line in files[-1].read_text().splitlines()][1:]


def _sign_ins(delivery: Delivery) -> list[str]:
    log = delivery.bin / "sign-ins.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []


def _drawn(delivery: Delivery) -> list[str]:
    return (delivery.bin / "drawn.log").read_text().split()


def _everything_printed(delivery: Delivery, *results: Any) -> str:
    """Output, every protocol and log of the installation and every argument."""
    texts = [r.out + r.err for r in results]
    texts += [p.read_text() for p in (delivery.home / "logs").rglob("*") if p.is_file()]
    texts.append((delivery.bin / "calls.log").read_text())
    return "\n".join(texts)


def _accounts(tmp: Path, *, mode: int = 0o600, lines: list[str] | None = None) -> Path:
    for index, password in enumerate(PASSWORDS, 1):
        secret = tmp / f"check-{index}.password"
        secret.write_text(password + "\n")
        secret.chmod(0o600)
    path = tmp / "accounts"
    if lines is None:
        lines = [f"ops-check-{n}:{tmp / f'check-{n}.password'}" for n in (1, 2, 3)]
    path.write_text("".join(line + "\n" for line in lines))
    path.chmod(mode)
    return path


# --- bundled identity provider ---------------------------------------------------


def test_the_bundled_smoke_creates_signs_in_and_removes_the_check_persons(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    before = len(delivery.calls())
    done = delivery.run("smoke")
    assert done.code == OK, done.out + done.err
    checkpoints = [c["checkpoint"] for c in _protocol(delivery)]
    assert checkpoints[-10:] == [
        "check-persons", "code-sign-in", *FUNCTIONAL, "chain", "secrets", "inventory",
        "check-persons-removed",
    ]  # fmt: skip
    actions = [
        call[call.index("check-persons") + 1]
        for call in delivery.calls()[before:]
        if "check-persons" in call
    ]
    # A person left by a smoke test that crashed goes first.
    assert actions == ["remove", "create", "remove"]
    assert delivery.scenario()["check_persons"] == 0
    # The file of the passwords was the caller's own with 0600; nothing of
    # the run directory is left.
    assert delivery.scenario()["password_mode"] == 0o600
    assert not list((delivery.home / "run").glob("*"))
    # The three persons signed in with the password on stdin, never as an argument,
    # never printed, never in a protocol.
    drawn = _drawn(delivery)
    assert sorted(_sign_ins(delivery)) == sorted(
        f"flow-check-{n}\n{p}\n" for n, p in enumerate(drawn, 1)
    )
    printed = _everything_printed(delivery, done)
    assert not any(password in printed for password in drawn)


def test_the_passwords_leave_the_container_on_its_standard_output_only(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    assert delivery.run("smoke").code == OK
    create = next(c for c in delivery.calls() if "check-persons" in c and "create" in c)
    # No mount, no path, no password among the arguments; no log of the runtime.
    assert "-v" not in create
    assert create[create.index("flow-idp-setup") :] == ["flow-idp-setup", "check-persons", "create"]
    compose = yaml.safe_load((delivery.home / "docker-compose.yml").read_text())
    assert compose["services"]["flow-idp-setup"]["logging"] == {"driver": "none"}


def test_a_create_that_fails_leaves_no_person_and_no_file(delivery: Delivery) -> None:
    _bundled(delivery)
    delivery.scenario(check_persons_failing=["create"])
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = {c["checkpoint"]: c for c in _protocol(delivery) if c["result"] != "bestanden"}
    assert list(failed) == ["check-persons", "code-sign-in", *FUNCTIONAL, "inventory"]
    assert {failed[n]["result"] for n in list(failed)[1:]} == {"nicht geprüft"}
    assert _sign_ins(delivery) == []
    # Removed all the same, and nothing of the run directory is left.
    assert delivery.scenario()["check_persons"] == 0
    assert not list((delivery.home / "run").glob("*"))


def test_a_sign_in_with_more_steps_is_named_and_the_persons_are_removed(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    delivery.scenario(sign_in=[4])
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = {c["checkpoint"]: c for c in _protocol(delivery) if c["result"] != "bestanden"}
    assert list(failed) == ["code-sign-in", *FUNCTIONAL, "inventory"]
    assert "Anmeldung verlangt weitere Schritte" in failed["code-sign-in"]["detail"]
    # No retry: one sign-in for the first person, none for the second.
    assert len(_sign_ins(delivery)) == 1
    assert delivery.scenario()["check_persons"] == 0


@pytest.mark.parametrize(
    ("said", "detail"),
    [
        (
            "more-steps VERIFY_PROFILE",
            "flow-check-1: Anmeldung verlangt weitere Schritte (VERIFY_PROFILE)",
        ),
        (
            "more-steps UPDATE_PASSWORD",
            "flow-check-1: Anmeldung verlangt weitere Schritte (UPDATE_PASSWORD)",
        ),
        ("more-steps", "flow-check-1: Anmeldung verlangt weitere Schritte"),
        ("more-steps <b>x</b>", "flow-check-1: Anmeldung verlangt weitere Schritte"),
        ("more-steps " + "A" * 41, "flow-check-1: Anmeldung verlangt weitere Schritte"),
    ],
)
def test_the_required_action_of_the_provider_is_named_at_the_sign_in(
    delivery: Delivery, said: str, detail: str
) -> None:
    """A check person sent to a required action of the identity provider
    after the password (FLOW-105: VERIFY_PROFILE for a profile without email
    and name) is named by that action; anything but a name is left out."""
    _bundled(delivery)
    delivery.scenario(sign_in=[[4, said]])
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = {c["checkpoint"]: c for c in _protocol(delivery) if c["result"] != "bestanden"}
    assert failed["code-sign-in"]["detail"] == detail
    assert delivery.scenario()["check_persons"] == 0


def test_check_persons_that_cannot_be_removed_fail_the_smoke(delivery: Delivery) -> None:
    _bundled(delivery)
    delivery.scenario(check_persons_failing=["remove"])
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = [c["checkpoint"] for c in _protocol(delivery) if c["result"] != "bestanden"]
    assert "check-persons-removed" in failed
    assert not list((delivery.home / "run").glob("*"))


def test_check_accounts_are_not_entered_with_the_bundled_provider(
    delivery: Delivery, tmp_path: Path
) -> None:
    _bundled(delivery)
    done = delivery.run("check-accounts", "--file", str(_accounts(tmp_path)))
    assert done.code == REFUSED
    assert not (delivery.home / "config" / "check-accounts").exists()


# --- external issuer -----------------------------------------------------------------


def test_check_accounts_are_entered_and_the_smoke_signs_them_in(
    delivery: Delivery, tmp_path: Path
) -> None:
    _external(delivery)
    entered = delivery.run("check-accounts", "--file", str(_accounts(tmp_path)))
    assert entered.code == OK, entered.err
    stored = delivery.home / "config" / "check-accounts"
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600
    settings = (delivery.home / "config" / "install.env").read_text()
    assert "FLOW_CHECK_ACCOUNTS=ops-check-1,ops-check-2,ops-check-3\n" in settings
    shown = delivery.run("check-accounts")
    assert shown.code == OK
    assert "ops-check-1, ops-check-2, ops-check-3" in shown.out
    before = len(delivery.calls())
    done = delivery.run("smoke")
    assert done.code == OK, done.out + done.err
    checkpoints = [c["checkpoint"] for c in _protocol(delivery)]
    assert checkpoints[-9:] == [
        "check-persons", "code-sign-in", *FUNCTIONAL, "chain", "secrets", "inventory",
    ]  # fmt: skip
    # Nothing is created and nothing reconciled: no action container runs.
    assert not [c for c in delivery.calls()[before:] if "run" in c or "reconcile-directory" in c]
    # Signed in once at check-accounts and once by the smoke.
    signed = [f"ops-check-{n}\n{p}\n" for n, p in enumerate(PASSWORDS, 1)]
    assert _sign_ins(delivery) == signed + signed
    acted = (delivery.bin / "smoke-flow.log").read_text().splitlines()
    assert [json.loads(a) for a in acted] == [
        "".join(f"ops-check-{n}\n{p}\n" for n, p in enumerate(PASSWORDS, 1))
    ]
    printed = _everything_printed(delivery, entered, shown, done)
    assert not any(password in printed for password in PASSWORDS)
    operations = (delivery.home / "logs" / "operations.jsonl").read_text()
    assert '"operation": "check-accounts"' in operations


def _sign_in_calls(delivery: Delivery) -> list[list[str]]:
    return [c for c in delivery.calls() if "/opt/flow-smoke/sign_in.py" in c]


def test_a_check_person_whose_token_names_no_check_group_is_named_by_the_smoke(
    delivery: Delivery,
) -> None:
    """The task of the example goes to /flow-check: a token without the group
    is named at the sign-in, not found as an empty task list later."""
    _bundled(delivery)
    delivery.scenario(sign_in=[5])
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = {c["checkpoint"]: c for c in _protocol(delivery) if c["result"] != "bestanden"}
    assert list(failed) == ["code-sign-in", *FUNCTIONAL, "inventory"]
    assert failed["code-sign-in"]["detail"] == (
        "flow-check-1: Token ohne Gruppe /flow-check (Gruppen-Claim mit vollem Pfad)"
    )
    assert all("--check-group" in call for call in _sign_in_calls(delivery))
    assert delivery.scenario()["check_persons"] == 0


@pytest.mark.parametrize(
    ("answers", "named"),
    [
        ([0, 5], "ops-check-2: Das Token nennt die Gruppe /flow-check nicht"),
        ([0, 0, 3], "ops-check-3: Kennwort abgelehnt"),
        ([4], "ops-check-1: Anmeldung verlangt weitere Schritte"),
        (
            [[4, "more-steps VERIFY_PROFILE"]],
            "ops-check-1: Anmeldung verlangt weitere Schritte (VERIFY_PROFILE)",
        ),
        ([1], "ops-check-1: Anmeldung fehlgeschlagen"),
    ],
)
def test_check_accounts_that_cannot_act_are_refused_in_plain_text(
    delivery: Delivery, tmp_path: Path, answers: list[Any], named: str
) -> None:
    """check-accounts signs each account in and asks flow-api once; an
    account that cannot act is named and nothing is entered (FLOW-097)."""
    _external(delivery)
    delivery.scenario(sign_in=answers)
    done = delivery.run("check-accounts", "--file", str(_accounts(tmp_path)))
    assert done.code == REFUSED, done.out + done.err
    assert named in done.err
    assert "Die Prüfkonten wurden nicht eingetragen." in done.err
    if 5 in answers:  # noqa: PLR2004
        # What the operator does at the provider, in plain text.
        assert "Gruppe flow-check" in done.err
        assert "vollem Gruppenpfad" in done.err
        assert "Handbuch, Weg b" in done.err
    # No retry: the sign-ins stop at the account that failed.
    assert len(_sign_ins(delivery)) == len(answers)
    assert all("--check-group" in call for call in _sign_in_calls(delivery))
    assert not (delivery.home / "config" / "check-accounts").exists()
    settings = (delivery.home / "config" / "install.env").read_text()
    assert "FLOW_CHECK_ACCOUNTS=ops-check" not in settings
    operations = (delivery.home / "logs" / "operations.jsonl").read_text().splitlines()
    assert '"result": "refused"' in operations[-1]
    assert not any(password in _everything_printed(delivery, done) for password in PASSWORDS)


def test_a_refused_set_keeps_the_check_accounts_entered_before(
    delivery: Delivery, tmp_path: Path
) -> None:
    _external(delivery)
    first = _accounts(tmp_path)
    assert delivery.run("check-accounts", "--file", str(first)).code == OK
    before = (delivery.home / "config" / "check-accounts").read_text()
    other = tmp_path / "other"
    other.mkdir()
    lines = [f"ops-new-{n}:{tmp_path / f'check-{n}.password'}" for n in (1, 2, 3)]
    delivery.scenario(sign_in=[5])
    done = delivery.run("check-accounts", "--file", str(_accounts(other, lines=lines)))
    assert done.code == REFUSED
    assert (delivery.home / "config" / "check-accounts").read_text() == before
    settings = (delivery.home / "config" / "install.env").read_text()
    assert "FLOW_CHECK_ACCOUNTS=ops-check-1,ops-check-2,ops-check-3\n" in settings
    shown = delivery.run("check-accounts")
    assert "ops-check-1, ops-check-2, ops-check-3" in shown.out


def test_the_smoke_without_check_accounts_names_them(delivery: Delivery) -> None:
    _external(delivery)
    done = delivery.run("smoke")
    assert done.code == FAILED
    failed = {c["checkpoint"]: c for c in _protocol(delivery) if c["result"] != "bestanden"}
    assert "check-accounts" in failed["check-persons"]["detail"]
    assert _sign_ins(delivery) == []


@pytest.mark.parametrize(
    "case",
    ["four lines", "two lines", "same user", "bad user", "relative", "no password file",
     "open password file", "empty password file", "two password lines", "other rights"],
)  # fmt: skip
def test_check_accounts_refuses_a_malformed_file(
    delivery: Delivery, tmp_path: Path, case: str
) -> None:
    _external(delivery)
    one, two = tmp_path / "check-1.password", tmp_path / "check-2.password"
    three = tmp_path / "check-3.password"
    lines = {
        "four lines": [f"a:{one}", f"b:{two}", f"c:{three}", f"d:{one}"],
        "two lines": [f"a:{one}", f"b:{two}"],
        "same user": [f"a:{one}", f"b:{two}", f"a:{three}"],
        "bad user": [f"a b:{one}", f"c:{two}", f"d:{three}"],
        "relative": ["a:check-1.password", f"b:{two}", f"c:{three}"],
        "no password file": [f"a:{tmp_path / 'missing'}", f"b:{two}", f"c:{three}"],
    }.get(case)
    path = _accounts(tmp_path, lines=lines, mode=0o644 if case == "other rights" else 0o600)
    if case == "open password file":
        one.chmod(0o644)
    if case == "empty password file":
        one.write_text("")
    if case == "two password lines":
        one.write_text("first\nsecond\n")
    before = (delivery.home / "config" / "install.env").read_text()
    done = delivery.run("check-accounts", "--file", str(path))
    assert done.code == USAGE, done.out
    assert not (delivery.home / "config" / "check-accounts").exists()
    assert (delivery.home / "config" / "install.env").read_text() == before
    assert not any(p in done.out + done.err for p in PASSWORDS)


def test_an_external_upgrade_without_check_accounts_stops_before_the_backup(
    delivery: Delivery,
) -> None:
    _external(delivery)
    (delivery.home / "VERSION").write_text("0.2.0\n")
    before = len(delivery.calls())
    done = delivery.run("upgrade", "--version=0.2.0")
    assert done.code == REFUSED
    assert "check-accounts" in done.err
    assert not (delivery.home / "backups").exists()
    assert delivery.calls()[before:] == []


def test_an_external_restore_without_check_accounts_changes_nothing(
    delivery: Delivery, tmp_path: Path
) -> None:
    _external(delivery)
    delivery.fill_volumes()
    assert delivery.run("backup", "--unencrypted").code == OK
    archive = next((delivery.home / "backups").glob("flow-backup-*.tar.gz"))
    for name in (archive.name, archive.name + ".sha256"):
        (tmp_path / name).write_bytes((archive.parent / name).read_bytes())
    assert delivery.run("uninstall", "--purge").code == OK
    before = len(delivery.calls())
    done = delivery.run("restore", str(tmp_path / archive.name))
    assert done.code == REFUSED
    assert "check-accounts" in done.err
    assert not (delivery.home / "config" / "install.env").exists()
    started = [
        c for c in delivery.calls()[before:] if c[:1] == ["compose"] and ("run" in c or "up" in c)
    ]
    assert started == []
