"""FLO-20-A1, BE-33: the roles a check principal acts with outside the matrix.

The matrix gives a check principal the roles of the check grant
(``CHECK_ROLES``) whatever the token or the access principal names
(ADR 0176). Handlers that read roles themselves (the build ceiling, the
administrator flags of FLO-08-A2) use :meth:`Principal.acting_roles`, so
they see the same roles as the matrix: a check account with ``flow-admin``
at the issuer is no administrator anywhere.
"""

from __future__ import annotations

from papaia_flow_access.model import CHECK_ROLES, Principal

EVERY_ROLE = frozenset(
    {
        "flow-user",
        "flow-author",
        "flow-reviewer",
        "flow-operator",
        "flow-auditor",
        "flow-admin",
        "flow-breakglass",
    }
)


def test_a_check_principal_acts_with_the_check_roles_only() -> None:
    for roles in (frozenset(), frozenset({"flow-user"}), EVERY_ROLE):
        who = Principal(subject="s", person_id="P-c", roles=roles, check=True)
        assert who.acting_roles() == CHECK_ROLES, roles
        assert "flow-admin" not in who.acting_roles()


def test_every_other_principal_acts_with_its_own_roles() -> None:
    for roles in (frozenset(), frozenset({"flow-user"}), EVERY_ROLE):
        assert Principal(subject="s", person_id="P", roles=roles).acting_roles() == roles


def test_the_catalog_role_flow_member_acts_as_flow_user_and_no_more() -> None:
    # The platform gives persons flow-member to use Flow; the matrix knows
    # flow-user (the joint proof with Studio: a member could start nothing).
    member = Principal(subject="s", person_id="P", roles=frozenset({"flow-member"}))
    assert member.acting_roles() == frozenset({"flow-member", "flow-user"})
    assert member.roles == frozenset({"flow-member"})  # shown as the token names it
    both = Principal(subject="s", person_id="P", roles=frozenset({"flow-member", "flow-author"}))
    assert both.acting_roles() == frozenset({"flow-member", "flow-user", "flow-author"})
    check = Principal(subject="s", person_id="P", roles=frozenset({"flow-member"}), check=True)
    assert check.acting_roles() == CHECK_ROLES
