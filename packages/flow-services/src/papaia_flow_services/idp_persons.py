"""``flow-idp persons``: persons and their role in a realm Flow owns (FLO-17, FLO-18).

The administration of the bundled identity provider is closed at the edge.
An operator adds, changes and removes persons through the action container
``flow-idp-setup`` (``flowctl persons``), which holds the administrator
credentials; they never leave it. This module is the part at the identity
provider:

* ``add --user NAME --role ROLE`` creates the person with a random first
  password that has to be changed at the first sign-in, and exactly one of
  the four catalog roles (FLO-35). A person removed before is enabled again
  with a new first password. The password is printed once, as the last line
  ``password=...`` of standard output, and nowhere else.
* ``set --user NAME [--role ROLE]`` gives the person another catalog role;
  the role before is taken away. Without ``--role`` it only names the person
  (flowctl changes the folder binding alone). The first administrator keeps
  ``flow-admin``: another role for that person is refused (FLO-18-A1).
* ``remove --user NAME`` disables the person, takes its catalog role away
  and ends its sessions at the identity provider. The first administrator
  named at the installation cannot be removed (FLO-18-A1).
* ``list`` prints one line per person: user name, id, role and state, page
  by page over every person of the realm. A person that holds more than one
  role of Flow (given by hand before) shows them joined by ``,``; ``set
  --role`` gives it one role again. Never a password.

``add``, ``set`` and ``remove`` print ``person=<id>``, ``user=<name>``,
``role-before=<role or ->`` and ``role-after=<role or ->`` for flowctl,
which hands them to ``flow-persons`` in flow-api: the folder binding and the
audit row are written there (:mod:`papaia_flow_services.persons_cli`).

Roles come from the closed list of the naming register only; no path gives
any other role. A user name has the character set and length of the realm;
the names of the check persons of the smoke test and of service accounts are
reserved. Anything else exits 2 before any call.
"""

from __future__ import annotations

import secrets
import string
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlencode

from papaia_flow_services import names
from papaia_flow_services.idp_setup import USER_NAME

EX_OK, EX_FAILED, EX_USAGE = 0, 1, 2
# A change the rules refuse (PersonError): flowctl names the reason.
EX_REFUSED = 3
PASSWORD_LENGTH = 24
_ALPHABET = string.ascii_letters + string.digits
# Names the realm keeps for others: the check persons of the smoke test and
# the users Keycloak makes for service accounts.
RESERVED = ("flow-check-", "service-account-")
# Persons read per request of the list.
LIST_PAGE = 200
NONE = "-"
CONFLICT = ","


class Api(Protocol):
    """The admin API of the realm (``idp_setup.HttpApi``); a removal of role
    mappings names the roles in its body."""

    def get(self, path: str) -> Any: ...
    def post(self, path: str, body: Any) -> None: ...
    def put(self, path: str, body: Any) -> None: ...
    def delete(self, path: str, body: Any = None) -> None: ...


class PersonError(Exception):
    """A refusal or a failure at the identity provider; names no secret."""


@dataclass(frozen=True)
class Change:
    person: str
    user: str
    role_before: str | None
    role_after: str | None

    def lines(self) -> list[str]:
        return [
            f"person={self.person}",
            f"user={self.user}",
            f"role-before={self.role_before or NONE}",
            f"role-after={self.role_after or NONE}",
        ]


def check_user(name: str) -> str:
    """A user name of the realm that is not reserved for others."""
    if not USER_NAME.fullmatch(name):
        raise ValueError("user name: a-z, 0-9, '.', '_' or '-', starting with a letter, 1 to 63")
    if name.startswith(RESERVED):
        raise ValueError(f"user name {name}: reserved for the check persons and service accounts")
    return name


def check_role(role: str) -> str:
    """One of the four catalog roles of Flow (FLO-35)."""
    if role not in names.CATALOG_ROLES:
        raise ValueError(f"role {role!r}: one of {', '.join(names.CATALOG_ROLES)}")
    return role


def password() -> str:
    """A first password: 24 letters and digits from the system's random source."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(PASSWORD_LENGTH))


class Persons:
    """Persons of one realm over its admin API (``idp_setup.Api``)."""

    def __init__(self, api: Api, realm: str, *, first_admin: str | None = None) -> None:
        self.api = api
        self.base = f"/admin/realms/{realm}"
        self.first_admin = first_admin

    def _found(self, user: str) -> dict[str, Any] | None:
        query = urlencode({"username": user, "exact": "true"})
        found = [u for u in self.api.get(f"{self.base}/users?{query}") or []
                 if u.get("username") == user]  # fmt: skip
        return found[0] if found else None

    def _held(self, person: str) -> str | None:
        """The catalog role the person holds; more than one (given by hand
        before) joined by ``,``."""
        held = sorted(
            str(r.get("name"))
            for r in self.api.get(f"{self.base}/users/{person}/role-mappings/realm") or []
            if r.get("name") in names.CATALOG_ROLES
        )
        return CONFLICT.join(held) or None

    def _role(self, person: str) -> str | None:
        """The catalog role the person holds; more than one is refused."""
        held = self._held(person)
        if held is not None and CONFLICT in held:
            raise PersonError(
                f"the person holds more than one role of Flow: {held}; give one with --role"
            )
        return held

    def _give(self, person: str, role: str | None) -> None:
        """Exactly ``role`` of the catalog roles (none for ``None``)."""
        path = f"{self.base}/users/{person}/role-mappings/realm"
        held = [r for r in self.api.get(path) or [] if r.get("name") in names.CATALOG_ROLES]
        drop = [r for r in held if r.get("name") != role]
        if drop:
            self.api.delete(path, drop)
        if role is not None and not any(r.get("name") == role for r in held):
            self.api.post(path, [self.api.get(f"{self.base}/roles/{role}")])

    def _known(self, user: str) -> dict[str, Any]:
        found = self._found(user)
        if found is None:
            raise PersonError(f"there is no person {user}")
        return found

    def add(
        self, user: str, role: str, *, first: Callable[[], str] = password
    ) -> tuple[Change, str]:
        """Creates ``user`` with ``role`` and a first password to change at the
        first sign-in; a removed (disabled) person is enabled again."""
        user, role = check_user(user), check_role(role)
        found = self._found(user)
        if found is not None and found.get("enabled"):
            raise PersonError(f"the person {user} exists; change it with persons set")
        value = first()
        credential = {"type": "password", "value": value, "temporary": True}
        if found is None:
            self.api.post(
                f"{self.base}/users",
                {
                    "username": user,
                    "enabled": True,
                    "requiredActions": ["UPDATE_PASSWORD"],
                    "credentials": [credential],
                },
            )
            found = self._known(user)
            before = None
        else:
            person = str(found["id"])
            before = self._role(person)
            self.api.put(f"{self.base}/users/{person}/reset-password", credential)
            self.api.put(
                f"{self.base}/users/{person}",
                {"enabled": True, "requiredActions": ["UPDATE_PASSWORD"]},
            )
        person = str(found["id"])
        self._give(person, role)
        return Change(person, user, before, role), value

    def set(self, user: str, role: str | None) -> Change:
        """Gives ``user`` the catalog role ``role`` instead of the one it
        holds and ends its sessions, which carry the role of their sign-in;
        without a role, or with the role it holds, it only names the person
        and its role (a change of the folder binding alone)."""
        user = check_user(user)
        if role is not None:
            check_role(role)
        if user == self.first_admin and role not in {None, names.ADMIN_ROLE}:
            raise PersonError(
                f"{user} is the first administrator of the installation and keeps "
                f"{names.ADMIN_ROLE}"
            )
        found = self._known(user)
        if not found.get("enabled"):
            raise PersonError(f"the person {user} is removed; add it again with persons add")
        person = str(found["id"])
        # A person with two roles gets one again with --role.
        before = self._role(person) if role is None else self._held(person)
        if role is None or role == before:
            return Change(person, user, before, before)
        self._give(person, role)
        self.api.post(f"{self.base}/users/{person}/logout", None)
        return Change(person, user, before, role)

    def remove(self, user: str) -> Change:
        """Disables ``user``, takes its catalog role away and ends its
        sessions; a second call changes nothing more."""
        user = check_user(user)
        if user == self.first_admin:
            raise PersonError(f"{user} is the first administrator of the installation")
        found = self._known(user)
        person = str(found["id"])
        before = self._held(person)
        if found.get("enabled"):
            self.api.put(f"{self.base}/users/{person}", {"enabled": False})
        self._give(person, None)
        self.api.post(f"{self.base}/users/{person}/logout", None)
        return Change(person, user, before, None)

    def listing(self) -> list[tuple[str, str, str, str]]:
        """(user name, id, role, state) of every person of the realm, read
        page by page; the check persons and service accounts are left out. A
        person with more than one role of Flow shows them joined by ``,``."""
        rows = []
        first = 0
        while True:
            query = urlencode({"first": first, "max": LIST_PAGE, "briefRepresentation": "true"})
            page = self.api.get(f"{self.base}/users?{query}") or []
            for found in page:
                user = str(found.get("username", ""))
                if not user or user.startswith(RESERVED):
                    continue
                person = str(found["id"])
                state = "aktiv" if found.get("enabled") else "entfernt"
                rows.append((user, person, self._held(person) or NONE, state))
            if len(page) < LIST_PAGE:
                return sorted(rows)
            first += LIST_PAGE


def command(
    action: str,
    persons: Persons,
    *,
    user: str | None,
    role: str | None,
    out: Callable[[str], None],
) -> int:
    """One action; its result lines go to ``out``. A password only as the
    last line of ``add``."""
    if action == "list":
        for row in persons.listing():
            out("\t".join(row))
        return EX_OK
    assert user is not None  # noqa: S101 - the parser requires it
    if action == "add":
        assert role is not None  # noqa: S101 - the parser requires it
        change, value = persons.add(user, role)
        for line in change.lines():
            out(line)
        out(f"password={value}")
        return EX_OK
    change = persons.set(user, role) if action == "set" else persons.remove(user)
    for line in change.lines():
        out(line)
    return EX_OK
