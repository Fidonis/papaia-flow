"""Folder tree, bindings and principals of part 3.3."""

from __future__ import annotations

import pytest

from papaia_flow_access.model import (
    MAX_DEPTH,
    Binding,
    FolderError,
    FolderRole,
    Principal,
    SubjectKind,
    binding_problems,
    definition_folder,
    folder_path,
    within,
)


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("/", ()),
        ("/sales", ("sales",)),
        ("/a/b/c/d", ("a", "b", "c", "d")),
        ("/hr-2/x-1", ("hr-2", "x-1")),
    ],
)
def test_folder_paths(text: str, parts: tuple[str, ...]) -> None:
    assert folder_path(text) == parts


@pytest.mark.parametrize(
    "text",
    [
        "",
        "sales",
        "/1a",
        "/a_b",
        "/sales/",
        "//a",
        "/a/../b",
        "/A",
        "/a b",
        "/a/b/c/d/e",
        "/" + "x" * 64,
        "/./a",
    ],
)
def test_invalid_folder_paths_are_rejected(text: str) -> None:
    with pytest.raises(FolderError):
        folder_path(text)


def test_depth_limit_is_four() -> None:
    assert MAX_DEPTH == 4


def test_inheritance_runs_downwards_only() -> None:
    assert within("/sales/orders", "/sales")
    assert within("/sales", "/sales")
    assert within("/sales", "/")
    assert not within("/sales", "/sales/orders")
    assert not within("/salesforce", "/sales")


def test_folder_role_implications() -> None:
    assert FolderRole.OWNER.implied() == {
        FolderRole.OWNER,
        FolderRole.EDITOR,
        FolderRole.RUNNER,
        FolderRole.VIEWER,
    }
    # Owner does not imply review or support: both are separate duties.
    assert FolderRole.REVIEWER not in FolderRole.OWNER.implied()
    assert FolderRole.SUPPORT not in FolderRole.OWNER.implied()
    for role in FolderRole:
        assert FolderRole.VIEWER in role.implied()


def test_principal_matches_its_bindings() -> None:
    alice = Principal(
        subject="s1", person_id="p-alice", roles=frozenset(), groups=frozenset({"sales"})
    )
    robot = Principal(subject="svc-ci", person_id="", roles=frozenset(), service=True)
    by_group = Binding(SubjectKind.GROUP, "sales", "/sales", FolderRole.RUNNER, "prod")
    by_person = Binding(SubjectKind.PERSON, "p-alice", "/sales", FolderRole.RUNNER, "prod")
    by_service = Binding(SubjectKind.SERVICE, "svc-ci", "/sales", FolderRole.EDITOR, "dev")
    assert alice.matches(by_group) and alice.matches(by_person)
    assert not alice.matches(by_service)
    assert robot.matches(by_service)
    assert not robot.matches(by_person)
    # A person binding is keyed by person_id, not by the token subject (SE-12 b).
    assert not Principal(subject="p-alice", person_id="p-x", roles=frozenset()).matches(by_person)
    # A service identity never matches a group or person binding.
    assert not Principal(
        subject="sales", person_id="", roles=frozenset(), groups=frozenset({"sales"}), service=True
    ).matches(by_group)


def b(
    kind: SubjectKind, subject: str, role: FolderRole, folder: str = "/team", env: str = "prod"
) -> Binding:
    return Binding(kind, subject, folder, role, env)


def test_private_folder_needs_one_owner() -> None:
    assert binding_problems([b(SubjectKind.PERSON, "p1", FolderRole.OWNER)]) == []


def test_shared_folder_needs_two_owners() -> None:
    shared = [
        b(SubjectKind.PERSON, "p1", FolderRole.OWNER),
        b(SubjectKind.GROUP, "team", FolderRole.RUNNER),
    ]
    assert binding_problems(shared) == [("/team", "prod", "shared_folder_needs_two_owners")]
    shared.append(b(SubjectKind.PERSON, "p2", FolderRole.OWNER))
    assert binding_problems(shared) == []


def test_group_owners_do_not_count_as_two_people() -> None:
    bindings = [
        b(SubjectKind.GROUP, "team", FolderRole.OWNER),
        b(SubjectKind.PERSON, "p1", FolderRole.OWNER),
        b(SubjectKind.PERSON, "p3", FolderRole.VIEWER),
    ]
    assert binding_problems(bindings) == [("/team", "prod", "shared_folder_needs_two_owners")]


def test_owners_are_counted_per_environment() -> None:
    bindings = [
        b(SubjectKind.PERSON, "p1", FolderRole.OWNER, env="prod"),
        b(SubjectKind.PERSON, "p2", FolderRole.OWNER, env="test"),
        b(SubjectKind.PERSON, "p3", FolderRole.RUNNER, env="prod"),
    ]
    assert binding_problems(bindings) == [("/team", "prod", "shared_folder_needs_two_owners")]


def test_folder_without_owner_is_reported() -> None:
    assert binding_problems([b(SubjectKind.PERSON, "p1", FolderRole.EDITOR)]) == [
        ("/team", "prod", "folder_without_owner")
    ]


def test_bindings_are_validated() -> None:
    with pytest.raises(FolderError):
        Binding(SubjectKind.PERSON, "p1", "/a/b/c/d/e", FolderRole.OWNER, "prod")
    with pytest.raises(ValueError, match="environment"):
        Binding(SubjectKind.PERSON, "p1", "/a", FolderRole.OWNER, "staging")
    with pytest.raises(ValueError, match="subject"):
        Binding(SubjectKind.PERSON, "", "/a", FolderRole.OWNER, "prod")


def test_definition_folder_maps_to_an_access_folder() -> None:
    assert definition_folder("finance/invoices") == "/finance/invoices"
    with pytest.raises(FolderError):
        definition_folder("a/b/c/d/e")
