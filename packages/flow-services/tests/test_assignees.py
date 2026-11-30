"""Who is an assignee of an approval: person, group or role (FL-16, FLO-30;
addendum to ADR 0077).

Pure rules without a database. A group matches by its full path or, named
without a slash, by the last segment of the path; a role matches the exact
name of a role of the installation. A role never matches a group of the
same name and the reverse: no kind widens who may decide.
"""

from __future__ import annotations

from typing import Any

import pytest

from papaia_flow_services import approvals
from papaia_flow_services.approvals import (
    ApprovalError,
    Assignees,
    assigned_as,
    assignees_of,
    check_decider,
)


def _named(
    persons: tuple[str, ...] = (), groups: tuple[str, ...] = (), roles: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {"id": 9, "persons": list(persons), "groups": list(groups), "roles": list(roles)}


# -- the three kinds of a definition ------------------------------------------------


def test_the_definition_names_persons_groups_and_roles_apart() -> None:
    found = assignees_of(
        {
            "persons": ["P-ben", "P-ben"],
            "expression": ["P-cem"],
            "groups": ["/sales/clerk"],
            "roles": ["flow-reviewer"],
        }
    )
    assert found == Assignees(
        persons=["P-ben", "P-cem"], groups=["/sales/clerk"], roles=["flow-reviewer"]
    )


def test_an_expression_of_one_person_is_a_person() -> None:
    assert assignees_of({"expression": "P-ben"}).persons == ["P-ben"]
    assert assignees_of(None) == Assignees([], [], [])


# -- matching ------------------------------------------------------------------------


def test_a_person_is_assigned_by_id() -> None:
    assert assigned_as(_named(persons=("P-ben",)), person="P-ben", groups=(), roles=()) == "person"
    assert assigned_as(_named(persons=("P-ben",)), person="P-cem", groups=(), roles=()) is None


def test_a_group_matches_its_full_path_or_its_last_segment() -> None:
    mine = ("/sales/clerk",)
    assert assigned_as(_named(groups=("/sales/clerk",)), person="P", groups=mine, roles=()) == (
        "group"
    )
    assert assigned_as(_named(groups=("clerk",)), person="P", groups=mine, roles=()) == "group"
    # A full path matches only itself, never a part of another path.
    assert assigned_as(_named(groups=("/clerk",)), person="P", groups=mine, roles=()) is None
    assert assigned_as(_named(groups=("sales",)), person="P", groups=mine, roles=()) is None


def test_a_role_matches_its_exact_name_only() -> None:
    task = _named(roles=("flow-reviewer",))
    assert assigned_as(task, person="P", groups=(), roles=("flow-reviewer",)) == "role"
    assert assigned_as(task, person="P", groups=(), roles=("flow-reviewer-x",)) is None
    assert assigned_as(task, person="P", groups=(), roles=("FLOW-REVIEWER",)) is None
    # No path rule for a role: a role named like the last segment is another role.
    assert assigned_as(_named(roles=("/x/flow-reviewer",)), person="P", groups=(),
                       roles=("flow-reviewer",)) is None  # fmt: skip


def test_a_role_never_matches_a_group_of_the_same_name() -> None:
    task = _named(roles=("flow-reviewer",))
    assert (
        assigned_as(task, person="P", groups=("/flow-reviewer", "flow-reviewer"), roles=()) is None
    )


def test_a_group_never_matches_a_role_of_the_same_name() -> None:
    task = _named(groups=("flow-reviewer",))
    assert assigned_as(task, person="P", groups=(), roles=("flow-reviewer",)) is None


def test_the_kind_names_the_first_way_in_the_order_person_group_role() -> None:
    task = _named(persons=("P-ben",), groups=("clerk",), roles=("flow-reviewer",))
    both = {"groups": ("/sales/clerk",), "roles": ("flow-reviewer",)}
    assert assigned_as(task, person="P-ben", **both) == "person"
    assert assigned_as(task, person="P-cem", **both) == "group"
    assert assigned_as(task, person="P-cem", groups=(), roles=("flow-reviewer",)) == "role"


def test_a_task_stored_before_roles_were_kept_has_groups_only() -> None:
    old = {"id": 1, "persons": [], "groups": ["flow-reviewer"]}
    assert assigned_as(old, person="P", groups=("/flow-reviewer",), roles=()) == "group"
    assert assigned_as(old, person="P", groups=(), roles=("flow-reviewer",)) is None


# -- the decision check --------------------------------------------------------------


def _decide(task: dict[str, Any], **kw: Any) -> str:
    try:
        return check_decider(task, **kw)
    except ApprovalError as exc:
        return exc.code


def test_a_person_with_the_role_decides_and_the_kind_is_named() -> None:
    task = _named(roles=("flow-reviewer",))
    kind = _decide(task, person="P-ben", deputy="", groups=(), roles=("flow-reviewer",),
                   excluded=frozenset({"P-anna"}))  # fmt: skip
    assert kind == "role"


def test_a_person_without_the_role_is_not_assigned() -> None:
    task = _named(roles=("flow-reviewer",))
    code = _decide(task, person="P-cem", deputy="", groups=("/flow-reviewer",),
                   roles=("flow-author",), excluded=frozenset())  # fmt: skip
    assert code == "FLOW-APPROVAL-NOT-ASSIGNED"


@pytest.mark.parametrize("roles", [("flow-reviewer",), ("flow-reviewer", "flow-admin")])
def test_the_starter_with_the_role_is_refused(roles: tuple[str, ...]) -> None:
    """FLO-30-A1: the role, also with flow-admin, opens no own approval."""
    task = _named(roles=("flow-reviewer",))
    code = _decide(task, person="P-anna", deputy="", groups=(), roles=roles,
                   excluded=frozenset({"P-anna"}))  # fmt: skip
    assert code == "FLOW-APPROVAL-SELF"


def test_a_deputy_is_matched_with_the_delegator_s_roles_and_groups() -> None:
    """The deputy decides in the slot of the delegator: the roles and groups
    passed are the delegator's; the deputy's own never open the task."""
    task = _named(roles=("flow-reviewer",))
    # Dana holds the role herself, but acts for Ben, who does not: refused.
    code = _decide(task, person="P-ben", deputy="P-dana", groups=(), roles=("flow-author",),
                   excluded=frozenset())  # fmt: skip
    assert code == "FLOW-APPROVAL-NOT-ASSIGNED"
    # Ben holds the role: Dana decides for him.
    kind = _decide(task, person="P-ben", deputy="P-dana", groups=(), roles=("flow-reviewer",),
                   excluded=frozenset())  # fmt: skip
    assert kind == "role"


def test_escalation_names_roles_apart() -> None:
    added = [{"persons": [], "groups": [], "roles": ["flow-admin"]}]
    assert approvals.escalated_for("P-x", [], added, roles=["flow-admin"])
    assert not approvals.escalated_for("P-x", ["/flow-admin"], added, roles=[])
