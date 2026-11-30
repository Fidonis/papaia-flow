"""``flowctl persons``: persons, roles and folder bindings of the bundled
identity provider (FLO-17, FLO-18, FLO-52).

The provider's administration stays closed at the edge: the person and its
role change in the action container ``flow-idp-setup``, the folder binding
and the audit row in flow-api (``flow-persons``). A wrong call exits 2 before
any call; a folder that does not exist is refused before the provider is
asked; the first password is shown once and reaches no log.
"""

from __future__ import annotations

import ast
import json
import socket
from pathlib import Path
from typing import Any

import pytest
from harness import EDITION, Delivery

OK, FAILED, USAGE, REFUSED = 0, 1, 2, 3
ISSUER = "https://id.example.org/realms/works"
PERSON = "7d3f0c1e-1111-4222-8333-444455556666"
NAMES = EDITION.parent.parent / "packages" / "flow-services" / "src" / "papaia_flow_services"


def _port() -> str:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return str(probe.getsockname()[1])


def _bundled(delivery: Delivery) -> None:
    assert delivery.run("install", "--host", "flow.example.com", "--port", _port()).code == OK


def _idp_calls(delivery: Delivery) -> list[list[str]]:
    return [
        c[c.index("flow-idp-setup") + 1 :]
        for c in delivery.calls()
        if "flow-idp-setup" in c and "persons" in c
    ]


def _api_calls(delivery: Delivery) -> list[list[str]]:
    log = delivery.bin / "persons-api.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []


def _everything_logged(delivery: Delivery) -> str:
    texts = [p.read_text() for p in (delivery.home / "logs").rglob("*") if p.is_file()]
    texts.append((delivery.bin / "calls.log").read_text())
    return "\n".join(texts)


def _drawn(delivery: Delivery) -> list[str]:
    return (delivery.bin / "drawn.log").read_text().split()


def test_the_person_roles_of_flowctl_are_those_of_the_naming_register() -> None:
    """One naming rule (FLO-35): flowctl's closed list is the register's."""
    tree = ast.parse((NAMES / "names.py").read_text())
    register = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "CATALOG_ROLES" for t in node.targets)
    )
    line = next(
        line for line in (EDITION / "flowctl").read_text().splitlines()
        if line.startswith("readonly PERSON_ROLES=")
    )  # fmt: skip
    assert tuple(line.split("=", 1)[1].strip('"').split()) == register


def test_add_creates_the_person_binds_it_and_shows_the_password_once(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    done = delivery.run(
        "persons", "add", "--user", "anna", "--role", "flow-author",
        "--folder", "/finanzen", "--binding", "editor",
    )  # fmt: skip
    assert done.code == OK, done.err
    (password,) = _drawn(delivery)
    assert done.out.count(password) == 1
    assert "Person anna angelegt: Rolle flow-author, editor in /finanzen." in done.out
    assert "bei der ersten Anmeldung zu ändern" in done.out
    assert _idp_calls(delivery) == [["persons", "add", "--user", "anna", "--role", "flow-author"]]
    person = delivery.scenario()["persons"]["anna"]["id"]
    assert _api_calls(delivery) == [
        ["check-folder", "--folder", "/finanzen", "--binding", "editor"],
        ["record", "add", "--user", "anna", "--person", person, "--role-before", "-",
         "--role-after", "flow-author", "--folder", "/finanzen", "--binding", "editor"],
    ]  # fmt: skip
    # Never in a log, a protocol or an argument (planted value search).
    assert password not in _everything_logged(delivery)


def test_set_changes_the_role_and_the_binding(delivery: Delivery) -> None:
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-author").code == OK
    done = delivery.run(
        "persons", "set", "--user", "anna", "--role", "flow-reviewer",
        "--folder", "/finanzen", "--binding", "reviewer",
    )  # fmt: skip
    assert done.code == OK, done.err
    assert "Person anna geändert: Rolle flow-reviewer, reviewer in /finanzen." in done.out
    record = _api_calls(delivery)[-1]
    assert record[:2] == ["record", "set"]
    assert record[record.index("--role-before") + 1] == "flow-author"
    assert record[record.index("--role-after") + 1] == "flow-reviewer"
    # A binding alone: the provider only names the person.
    done = delivery.run("persons", "set", "--user", "anna", "--folder", "/", "--binding", "editor")
    assert done.code == OK, done.err
    assert _idp_calls(delivery)[-1] == ["persons", "set", "--user", "anna"]


def _reconciled_after_each_change(delivery: Delivery) -> list[str]:
    """The verbs of the calls in order: the provider's action, the record in
    flow-api and the directory reconciliation of flow-control."""
    out = []
    for call in delivery.calls():
        if "flow-idp-setup" in call and "persons" in call:
            out.append("idp")
        elif "flow-persons" in call and "record" in call:
            out.append("record")
        elif "reconcile-directory" in call:
            out.append("reconcile")
    return out


def test_a_change_of_a_person_reaches_the_directory_at_once(delivery: Delivery) -> None:
    """A new role takes effect for approvals at once (addendum to ADR 0077):
    after the provider and flow-api, flow-control reconciles the directory,
    as for groups; nobody waits for the periodic sync."""
    _bundled(delivery)
    before = len(delivery.calls())
    assert delivery.run("persons", "add", "--user", "ben", "--role", "flow-reviewer").code == OK
    assert delivery.run("persons", "set", "--user", "ben", "--role", "flow-author").code == OK
    done = delivery.run("persons", "remove", "--user", "ben")
    assert done.code == OK, done.err
    calls = delivery.calls()[before:]
    kept = [c for c in calls if "reconcile-directory" in c]
    assert len(kept) == 3, calls  # noqa: PLR2004
    assert _reconciled_after_each_change(delivery)[-9:] == ["idp", "record", "reconcile"] * 3


def test_a_failed_reconciliation_names_the_periodic_sync(delivery: Delivery) -> None:
    """The change itself is made; the person is told when it takes effect."""
    _bundled(delivery)
    delivery.scenario(reconcile=1)
    done = delivery.run("persons", "add", "--user", "ben", "--role", "flow-reviewer")
    assert done.code == OK, done.err
    assert "Person ben angelegt: Rolle flow-reviewer." in done.out
    assert "spätestens nach dem nächsten Abgleich des Verzeichnisses" in done.out


def test_remove_disables_the_person_and_removes_the_binding(delivery: Delivery) -> None:
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-author").code == OK
    done = delivery.run("persons", "remove", "--user", "anna")
    assert done.code == OK, done.err
    assert "deaktiviert, ohne Rolle und Bindung, Sitzungen beendet" in done.out
    assert delivery.scenario()["persons"]["anna"]["enabled"] is False
    record = _api_calls(delivery)[-1]
    assert record[:2] == ["record", "remove"]
    assert record[record.index("--role-after") + 1] == "-"


def test_list_shows_persons_roles_and_bindings_and_no_password(delivery: Delivery) -> None:
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-author").code == OK
    done = delivery.run("persons", "list")
    assert done.code == OK, done.err
    assert done.out.splitlines() == [
        "Person\tRolle\tZustand\tBindungen",
        "anna\tflow-author\taktiv\t-",
    ]
    assert _drawn(delivery)[0] not in done.out


@pytest.mark.parametrize(
    "argv",
    [
        ("add", "--user", "anna", "--role", "flow-operator"),  # unknown role
        ("add", "--user", "anna", "--role", "realm-admin"),
        ("add", "--user", "Anna Muster", "--role", "flow-author"),  # bad user name
        ("add", "--user", "anna;id", "--role", "flow-author"),
        ("add", "--user", "flow-check-1", "--role", "flow-author"),
        ("add", "--user", "anna", "--role", "flow-author", "--folder", "finanzen",
         "--binding", "editor"),  # bad folder
        ("add", "--user", "anna", "--role", "flow-author", "--folder", "/pruefordner",
         "--binding", "editor"),
        ("add", "--user", "anna", "--role", "flow-author", "--folder", "/a/b/c/d/e",
         "--binding", "editor"),
        ("add", "--user", "anna", "--role", "flow-author", "--folder", "/finanzen",
         "--binding", "owner"),  # unknown binding
        ("add", "--user", "anna", "--role", "flow-author", "--folder", "/finanzen"),
        ("add", "--user", "anna", "--role", "flow-author", "--extra", "x"),  # extra argument
        ("add", "--user", "anna", "--role", "flow-author", "anna"),
        ("add", "--user", "anna"),
        ("add", "--user", "anna", "--role", "flow-author", "--role", "flow-admin"),
        ("set", "--user", "anna"),
        ("remove", "--user", "anna", "--role", "flow-author"),
        ("list", "--user", "anna"),
        ("grant", "--user", "anna"),
        (),
    ],
)  # fmt: skip
def test_a_wrong_call_exits_2_before_any_call(delivery: Delivery, argv: tuple[str, ...]) -> None:
    _bundled(delivery)
    before = len(delivery.calls())
    done = delivery.run("persons", *argv)
    assert done.code == USAGE, (done.out, done.err)
    assert delivery.calls()[before:] == []
    assert _api_calls(delivery) == []


def test_a_folder_that_does_not_exist_is_refused_before_the_provider(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    done = delivery.run(
        "persons", "add", "--user", "anna", "--role", "flow-author",
        "--folder", "/gibt-es-nicht", "--binding", "editor",
    )  # fmt: skip
    assert done.code == REFUSED
    assert "Den Ordner /gibt-es-nicht gibt es nicht; nichts wurde geändert." in done.err
    assert _idp_calls(delivery) == []
    assert [c[0] for c in _api_calls(delivery)] == ["check-folder"]


def test_a_binding_the_owner_rules_refuse_is_named_before_the_provider(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    delivery.scenario(folders_rules=["/finanzen"])
    done = delivery.run(
        "persons", "add", "--user", "anna", "--role", "flow-author",
        "--folder", "/finanzen", "--binding", "editor",
    )  # fmt: skip
    assert done.code == REFUSED
    assert "Eigentümerregeln" in done.err
    assert _idp_calls(delivery) == []


def test_a_refused_change_at_the_provider_changes_nothing_else(delivery: Delivery) -> None:
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-author").code == OK
    done = delivery.run("persons", "add", "--user", "anna", "--role", "flow-admin")
    # A refusal by rule names its reason in plain text (exit 3).
    assert done.code == REFUSED
    assert "Der Anmeldedienst lehnt die Änderung ab: the person exists" in done.err
    assert [c[1] for c in _api_calls(delivery) if c[0] == "record"] == ["add"]


def test_a_provider_that_cannot_be_reached_fails(delivery: Delivery) -> None:
    _bundled(delivery)
    delivery.scenario(persons_idp=1)
    done = delivery.run("persons", "add", "--user", "anna", "--role", "flow-author")
    assert done.code == FAILED
    assert "nicht erreichbar" in done.err
    assert _api_calls(delivery) == []


def test_a_binding_that_cannot_be_written_disables_the_new_person_again(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    delivery.scenario(record=1)
    done = delivery.run("persons", "add", "--user", "anna", "--role", "flow-author")
    assert done.code == FAILED
    assert "die Person wurde wieder deaktiviert" in done.err
    assert [c[0] for c in _idp_calls(delivery)] == ["persons", "persons"]
    assert _idp_calls(delivery)[-1] == ["persons", "remove", "--user", "anna"]
    assert delivery.scenario()["persons"]["anna"]["enabled"] is False
    assert _drawn(delivery)[0] not in done.out + done.err


def test_the_first_administrator_cannot_be_removed(delivery: Delivery) -> None:
    _bundled(delivery)
    done = delivery.run("persons", "remove", "--user", "flow-admin")
    assert done.code == REFUSED
    assert "first administrator" in done.err
    assert _api_calls(delivery) == []


def test_the_first_administrator_keeps_flow_admin(delivery: Delivery) -> None:
    _bundled(delivery)
    done = delivery.run("persons", "set", "--user", "flow-admin", "--role", "flow-member")
    assert done.code == REFUSED
    assert "first administrator" in done.err
    assert [c[0] for c in _api_calls(delivery)] == []


def _record_arg(call: list[str], name: str) -> str:
    return call[call.index(name) + 1]


def test_a_new_role_always_ends_the_console_sessions(delivery: Delivery) -> None:
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-author").code == OK
    assert "--end-sessions" not in _api_calls(delivery)[-1]
    assert delivery.run("persons", "set", "--user", "anna", "--role", "flow-author").code == OK
    assert "--end-sessions" in _api_calls(delivery)[-1]
    done = delivery.run("persons", "set", "--user", "anna", "--folder", "/", "--binding", "editor")
    assert done.code == OK, done.err
    assert "--end-sessions" not in _api_calls(delivery)[-1]


def test_a_set_whose_record_failed_is_repeated_with_the_role_before(
    delivery: Delivery,
) -> None:
    """The provider holds the new role already; the repeat names the role
    before the first attempt and ends the console sessions."""
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-admin").code == OK
    delivery.scenario(record=1)
    done = delivery.run("persons", "set", "--user", "anna", "--role", "flow-member")
    assert done.code == FAILED
    assert "Rolle davor: flow-admin" in done.err
    assert "wiederholen" in done.err
    delivery.scenario(record=0)
    done = delivery.run("persons", "set", "--user", "anna", "--role", "flow-member")
    assert done.code == OK, done.err
    call = _api_calls(delivery)[-1]
    assert (_record_arg(call, "--role-before"), _record_arg(call, "--role-after")) == (
        "flow-admin",
        "flow-member",
    )
    assert "--end-sessions" in call
    # Recorded once: the next change starts from the role it holds.
    assert delivery.run("persons", "set", "--user", "anna", "--role", "flow-author").code == OK
    assert _record_arg(_api_calls(delivery)[-1], "--role-before") == "flow-member"


def test_a_remove_whose_record_failed_is_repeated_with_the_role_before(
    delivery: Delivery,
) -> None:
    _bundled(delivery)
    assert delivery.run("persons", "add", "--user", "anna", "--role", "flow-author").code == OK
    delivery.scenario(record=1)
    assert delivery.run("persons", "remove", "--user", "anna").code == FAILED
    delivery.scenario(record=0)
    done = delivery.run("persons", "remove", "--user", "anna")
    assert done.code == OK, done.err
    call = _api_calls(delivery)[-1]
    assert call[:2] == ["record", "remove"]
    assert _record_arg(call, "--role-before") == "flow-author"
    assert "--end-sessions" in call


def test_an_external_issuer_names_the_roles_to_map(delivery: Delivery) -> None:
    done = delivery.run(
        "install", "--host", "flow.example.com", "--port", _port(),
        "--idp=external", "--issuer", ISSUER, "--admin", PERSON,
    )  # fmt: skip
    assert done.code == OK, done.err
    before = len(delivery.calls())
    done = delivery.run("persons", "add", "--user", "anna", "--role", "flow-author")
    assert done.code == REFUSED
    assert "flow-member, flow-author, flow-reviewer, flow-admin" in done.err
    assert not [c for c in delivery.calls()[before:] if "run" in c or "exec" in c]


def test_persons_needs_an_installation(delivery: Delivery) -> None:
    done = delivery.run("persons", "list")
    assert done.code == REFUSED
    assert delivery.calls() == []


# --- the smoke checkpoint -----------------------------------------------------------


def _protocol(delivery: Delivery) -> list[dict[str, Any]]:
    files = sorted((delivery.home / "logs").glob("smoke-*.jsonl"))
    return [json.loads(line) for line in files[-1].read_text().splitlines()][1:]


def _roles_line(delivery: Delivery) -> dict[str, Any]:
    return next(p for p in _protocol(delivery) if p["checkpoint"] == "roles")


def test_the_smoke_checks_the_roles_at_the_bundled_provider(delivery: Delivery) -> None:
    _bundled(delivery)
    delivery.run("smoke")
    line = _roles_line(delivery)
    assert line["title"] == "Rollen von Flow im Anmeldedienst vorhanden"
    assert line["result"] == "bestanden"
    assert any("check-roles" in c for c in delivery.calls())


def test_a_missing_role_fails_the_smoke_by_name(delivery: Delivery) -> None:
    _bundled(delivery)
    delivery.scenario(
        check_roles=1,
        check_roles_output="ERROR realm flow: realm role flow-reviewer is missing (FLO-35)\n",
    )
    done = delivery.run("smoke")
    assert done.code == FAILED
    line = _roles_line(delivery)
    assert line["result"] == "nicht bestanden"
    assert line["detail"] == "realm role flow-reviewer is missing (FLO-35)"
    assert "flow-reviewer" in done.out


def test_with_an_external_issuer_the_smoke_names_the_roles_and_writes_nothing(
    delivery: Delivery, tmp_path: Path
) -> None:
    done = delivery.run(
        "install", "--host", "flow.example.com", "--port", _port(),
        "--idp=external", "--issuer", ISSUER, "--admin", PERSON,
    )  # fmt: skip
    assert done.code == OK, done.err
    delivery.run("smoke")
    line = _roles_line(delivery)
    assert line["result"] == "bestanden"
    assert line["detail"] == (
        "beim Aussteller zuzuordnen: flow-member, flow-author, flow-reviewer, flow-admin"
    )
    assert not any("check-roles" in c for c in delivery.calls())
