"""Principals, folders, bindings and targets of the access model (part 3.3).

A right only arises from a realm role (the capability) together with a folder
binding (the reach). Folders form a tree of depth at most :data:`MAX_DEPTH`;
a binding on a folder holds for every folder below it. Bindings link an IdP
group, a person or a service identity with a folder role and hold in exactly
one environment.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum

MAX_DEPTH = 4
ENVIRONMENTS = ("prod", "dev", "test")
# Same segment rule as ``metadata.folder`` of a definition.
_SEGMENT = re.compile(r"[a-z][a-z0-9-]{0,62}")
# The check folder of the smoke (FLO-20-A3, FL-46; ADR 0176): one per
# installation, created by a migration, hidden by the library. Only the check
# grant reaches into it, and it reaches nothing else.
CHECK_FOLDER = "/pruefordner"
CHECK_FOLDER_NAME = "Prüfordner"
# The realm roles the check grant gives in the check folder, whatever the
# token says: a check person carries none of its own (ADR 0176).
CHECK_ROLES = frozenset({"flow-user", "flow-author", "flow-reviewer"})
# The catalog role the platform gives a person to use Flow: it carries the
# rights of flow-user and nothing more. Without it a person holding only the
# catalog role could start nothing (FLOW-ACCESS-NO-ROLE).
MEMBER_ROLE = "flow-member"


def acting_roles(roles: frozenset[str]) -> frozenset[str]:
    """The realm roles with what the catalog role of a member stands for."""
    return roles | {"flow-user"} if MEMBER_ROLE in roles else roles


class FolderError(ValueError):
    pass


class RealmRole(StrEnum):
    USER = "flow-user"
    AUTHOR = "flow-author"
    REVIEWER = "flow-reviewer"
    OPERATOR = "flow-operator"
    AUDITOR = "flow-auditor"
    ADMIN = "flow-admin"
    DEPLOYER = "flow-deployer"
    BREAKGLASS = "flow-breakglass"


class FolderRole(StrEnum):
    VIEWER = "viewer"
    RUNNER = "runner"
    EDITOR = "editor"
    REVIEWER = "reviewer"
    SUPPORT = "support"
    OWNER = "owner"

    def implied(self) -> frozenset[FolderRole]:
        """The folder roles this role includes, itself among them. ``owner``
        includes editing and running, not review or support: those are
        separate duties and are bound on their own."""
        return _IMPLIED[self]


_IMPLIED: dict[FolderRole, frozenset[FolderRole]] = {
    FolderRole.VIEWER: frozenset({FolderRole.VIEWER}),
    FolderRole.RUNNER: frozenset({FolderRole.RUNNER, FolderRole.VIEWER}),
    FolderRole.EDITOR: frozenset({FolderRole.EDITOR, FolderRole.RUNNER, FolderRole.VIEWER}),
    FolderRole.REVIEWER: frozenset({FolderRole.REVIEWER, FolderRole.VIEWER}),
    FolderRole.SUPPORT: frozenset({FolderRole.SUPPORT, FolderRole.VIEWER}),
    FolderRole.OWNER: frozenset(
        {FolderRole.OWNER, FolderRole.EDITOR, FolderRole.RUNNER, FolderRole.VIEWER}
    ),
}


class SubjectKind(StrEnum):
    GROUP = "group"
    PERSON = "person"
    SERVICE = "service"


def folder_path(text: str) -> tuple[str, ...]:
    """Parse ``/a/b`` into its segments; ``/`` is the root."""
    if text == "/":
        return ()
    if not text.startswith("/") or text.endswith("/"):
        raise FolderError("folder path must start with '/' and not end with it")
    parts = tuple(text[1:].split("/"))
    if len(parts) > MAX_DEPTH:
        raise FolderError(f"folder depth is at most {MAX_DEPTH}")
    for part in parts:
        if not _SEGMENT.fullmatch(part):
            raise FolderError("folder segment must match [a-z][a-z0-9-]{0,62}")
    return parts


def definition_folder(folder: str) -> str:
    """The access folder of ``metadata.folder`` (``finance/invoices`` is
    ``/finance/invoices``)."""
    path = "/" + folder
    folder_path(path)
    return path


def in_check_folder(folder: str) -> bool:
    """True for the check folder and every path below it, as an access path
    (``/pruefordner/x``) or as ``metadata.folder`` (``pruefordner/x``)."""
    if not folder:
        return False
    path = folder if folder.startswith("/") else "/" + folder
    return path == CHECK_FOLDER or path.startswith(CHECK_FOLDER + "/")


def within(folder: str, ancestor: str) -> bool:
    """True when ``folder`` is ``ancestor`` or lies below it."""
    inner, outer = folder_path(folder), folder_path(ancestor)
    return inner[: len(outer)] == outer


@dataclass(frozen=True)
class Binding:
    kind: SubjectKind
    subject: str
    folder: str
    role: FolderRole
    environment: str

    def __post_init__(self) -> None:
        folder_path(self.folder)
        if self.environment not in ENVIRONMENTS:
            raise ValueError(f"environment must be one of {ENVIRONMENTS}")
        if not self.subject:
            raise ValueError("binding needs a subject")


@dataclass(frozen=True)
class BreakGlass:
    """An activation of break-glass in Flow (SE-27); the realm role alone
    grants nothing. Payloads need a confirmation; who may confirm (a second
    person while four eyes are on) was decided when it was given (ADR 0205)."""

    until: dt.datetime
    payload_confirmed_by: str | None = None


class ShareLevel(StrEnum):
    """Levels of a share (FL-03): "Ausführen", "Bearbeiten", "Prüfen"."""

    RUN = "run"
    EDIT = "edit"
    REVIEW = "review"

    @property
    def role(self) -> FolderRole:
        """The folder role whose reach the level gives."""
        return _SHARE_ROLES[self]


_SHARE_ROLES = {
    ShareLevel.RUN: FolderRole.RUNNER,
    ShareLevel.EDIT: FolderRole.EDITOR,
    ShareLevel.REVIEW: FolderRole.REVIEWER,
}
# Same rule as ``metadata.name`` of a definition.
_WORKFLOW = re.compile(r"[a-z][a-z0-9-]{0,62}")
SUBJECT_MAX = 255


@dataclass(frozen=True)
class Share:
    """A share of one workflow, or of a folder and every folder below it,
    with a person or an IdP group in one environment (FL-03, ADR 0156).

    A share adds reach like a binding with the folder role of its level, for
    the actions of that level only (``matrix.SHARE_GRANTS``); it never adds a
    realm role. ``until`` ends it; an ended share grants nothing.
    """

    kind: SubjectKind
    subject: str
    level: ShareLevel
    environment: str
    folder: str = ""
    workflow: str = ""
    until: dt.datetime | None = None

    def __post_init__(self) -> None:
        if self.kind is SubjectKind.SERVICE:
            raise ValueError("a share names a person or a group")
        if not self.subject or len(self.subject) > SUBJECT_MAX:
            raise ValueError("a share needs a subject of at most 255 characters")
        if self.environment not in ENVIRONMENTS:
            raise ValueError(f"a share holds in one of {ENVIRONMENTS}")
        if bool(self.folder) == bool(self.workflow):
            raise ValueError("a share names either a folder or a workflow")
        if self.folder:
            try:
                folder_path(self.folder)
            except FolderError as exc:
                raise ValueError(f"share folder: {exc}") from exc
        if self.workflow and not _WORKFLOW.fullmatch(self.workflow):
            raise ValueError("share workflow must match [a-z][a-z0-9-]{0,62}")
        if self.until is not None and self.until.tzinfo is None:
            raise ValueError("the end of a share carries a time zone")

    def active(self, now: dt.datetime) -> bool:
        return self.until is None or self.until > now

    def covers(self, target: Target) -> bool:
        if target.environment != self.environment:
            return False
        if self.workflow:
            return target.workflow == self.workflow
        return within(target.folder, self.folder)


@dataclass(frozen=True)
class Principal:
    """Who calls. ``person_id`` is the Keycloak user id (SE-12 b, ADR 0069),
    empty for service identities. ``bindings`` are the bindings that match
    this principal, as loaded by the store."""

    subject: str
    person_id: str
    roles: frozenset[str]
    groups: frozenset[str] = frozenset()
    service: bool = False
    bindings: tuple[Binding, ...] = ()
    use_rights: frozenset[str] = frozenset()
    # Service accounts this principal may name in run_as (FLO-27-A5).
    service_accounts: frozenset[str] = frozenset()
    breakglass: BreakGlass | None = None
    # Acting for someone else (SE-28, ADR 0058): ``person_id`` is then the
    # delegator, ``deputy_for`` repeats it and ``acting_person`` is the delegate.
    deputy_for: str = ""
    acting_person: str = ""
    # Shares that name this principal or one of its groups (FL-03), ended
    # ones included: the decision drops them, the API names them (ADR 0156).
    shares: tuple[Share, ...] = ()
    # The check grant (FLO-20-A3, ADR 0176): the reach of an owner and a
    # reviewer in the check folder, and nowhere else.
    check: bool = False

    def acting_roles(self) -> frozenset[str]:
        """The realm roles the principal acts with: a check identity the roles
        of the check grant (CHECK_ROLES), whatever it carries; every other
        principal its own (ADR 0176). Handlers that read roles themselves
        use this, so they see what the matrix sees."""
        if self.check:
            return CHECK_ROLES
        return acting_roles(self.roles)

    def persons(self) -> frozenset[str]:
        """Every person whose duties count for separation of duties."""
        return frozenset(p for p in (self.person_id, self.acting_person) if p)

    def matches(self, binding: Binding) -> bool:
        if binding.kind is SubjectKind.SERVICE:
            return self.service and binding.subject == self.subject
        if self.service:
            return False
        if binding.kind is SubjectKind.PERSON:
            return bool(self.person_id) and binding.subject == self.person_id
        return binding.subject in self.groups

    def matches_share(self, share: Share) -> bool:
        if self.service:
            return False
        if share.kind is SubjectKind.PERSON:
            return bool(self.person_id) and share.subject == self.person_id
        return share.subject in self.groups


@dataclass(frozen=True)
class Target:
    """The object of an action, reduced to what decides about the reach.
    ``authors`` are the persons of the work under decision (submitter and
    every author in the diff) for the rule "not own"."""

    folder: str = "/"
    environment: str = "prod"
    # The workflow the object belongs to, for shares of one workflow (FL-03);
    # empty where only folder rights count.
    workflow: str = ""
    run_person: str = ""
    run_mode: str = ""
    authors: frozenset[str] = field(default_factory=frozenset)
    risk_level: str = ""
    connection: str = ""

    def replace(self, **changes: object) -> Target:
        return dataclasses.replace(self, **changes)  # type: ignore[arg-type]

    def with_folder(self, folder: str) -> Target:
        return dataclasses.replace(self, folder=folder)

    def with_environment(self, environment: str) -> Target:
        return dataclasses.replace(self, environment=environment)


def binding_problems(bindings: Iterable[Binding]) -> list[tuple[str, str, str]]:
    """Folders that break the owner rules, as ``(folder, environment, code)``.

    Every bound folder needs an ``owner``. A folder is shared when its
    bindings name a group or more than one person or service identity; a
    shared folder needs two ``owner`` bindings of distinct persons.
    """
    grouped: dict[tuple[str, str], list[Binding]] = defaultdict(list)
    for binding in bindings:
        grouped[(binding.folder, binding.environment)].append(binding)
    problems: list[tuple[str, str, str]] = []
    for (folder, env), items in sorted(grouped.items()):
        owners = {
            b.subject for b in items if b.role is FolderRole.OWNER and b.kind is SubjectKind.PERSON
        }
        any_owner = any(b.role is FolderRole.OWNER for b in items)
        subjects = {(b.kind, b.subject) for b in items}
        shared = len(subjects) > 1 or any(b.kind is SubjectKind.GROUP for b in items)
        if not any_owner:
            problems.append((folder, env, "folder_without_owner"))
        elif shared and len(owners) < 2:  # noqa: PLR2004 - two owners (3.3)
            problems.append((folder, env, "shared_folder_needs_two_owners"))
    return problems
