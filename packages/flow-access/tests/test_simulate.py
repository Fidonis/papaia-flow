"""SE-36: rights simulation, only for flow-auditor and flow-admin."""

from __future__ import annotations

import datetime as dt

import pytest

from papaia_flow_access.matrix import Action
from papaia_flow_access.model import Binding, FolderRole, Principal, RealmRole, SubjectKind, Target
from papaia_flow_access.simulate import SimulationForbiddenError, what_may, who_may

NOW = dt.datetime(2026, 11, 16, tzinfo=dt.UTC)
TARGET = Target(folder="/sales", environment="prod", run_person="p-u", run_mode="caller")


def person(pid: str, role: RealmRole, folder_role: FolderRole | None = None) -> Principal:
    bindings = (Binding(SubjectKind.PERSON, pid, "/", folder_role, "prod"),) if folder_role else ()
    return Principal(subject=pid, person_id=pid, roles=frozenset({role.value}), bindings=bindings)


AUDITOR = person("p-aud", RealmRole.AUDITOR)
ADMIN = person("p-adm", RealmRole.ADMIN, FolderRole.OWNER)
USER = person("p-u", RealmRole.USER, FolderRole.RUNNER)
OPERATOR = person("p-op", RealmRole.OPERATOR, FolderRole.RUNNER)


def test_what_may_lists_every_action_with_its_reason() -> None:
    result = what_may(AUDITOR, USER, TARGET, NOW)
    assert [a for a, _ in result] == list(Action)
    allowed = {a for a, d in result if d.allowed}
    assert allowed == {
        Action.VIEW_WORKFLOW,
        Action.START_WORKFLOW,
        Action.CANCEL_RUN,
        Action.RETRY_RUN,
        Action.VIEW_RUN_METADATA,
        Action.VIEW_RUN_PAYLOAD,
    }


def test_who_may_names_the_principals() -> None:
    people = [AUDITOR, ADMIN, USER, OPERATOR]
    assert who_may(ADMIN, people, Action.CANCEL_RUN, TARGET, NOW) == ["p-adm", "p-u", "p-op"]
    assert who_may(ADMIN, people, Action.AUDIT, TARGET, NOW) == ["p-aud", "p-adm"]


@pytest.mark.parametrize("asker", [USER, OPERATOR])
def test_only_auditor_and_admin_may_simulate(asker: Principal) -> None:
    with pytest.raises(SimulationForbiddenError):
        what_may(asker, USER, TARGET, NOW)
    with pytest.raises(SimulationForbiddenError):
        who_may(asker, [USER], Action.CANCEL_RUN, TARGET, NOW)
