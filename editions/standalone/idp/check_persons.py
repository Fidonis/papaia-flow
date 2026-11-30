"""The three check persons of the smoke test at the bundled identity provider.

``flow-idp-setup check-persons create`` removes check persons a smoke test
that crashed left behind, then creates ``flow-check-1`` (A, submits and
runs), ``flow-check-2`` (B, reviews and decides the approval step) and
``flow-check-3`` (C, the data owner of the check folder) in the realm group
``flow-check`` (created when missing), each with a random
password of 32 characters drawn for this run and no required action. The
lines ``user:password`` go to standard output, which ``flowctl smoke`` sends
straight into a file of its run directory (mode 0600, directory 0700); the
container keeps no log (``logging: none``). They are never shown, logged or
passed as an argument. ``check-persons remove`` ends the
sessions of the three check persons and deletes them; a second call changes
nothing (BE-33: the smoke test leaves no account behind). It touches no other
member of ``flow-check``: a person put into the group by mistake stays.

Each check person carries a complete synthetic profile, fixed test data and
nothing of a real person: first name ``Check``, last name its user name and
the email ``<user name>@check.invalid`` (the reserved top-level domain
``.invalid``, never deliverable), marked verified. The realm keeps the user
profile of the identity provider, which asks every person for email, first
and last name: without them the provider sends a check person to its profile
step (``VERIFY_PROFILE``) after the password and the code sign-in of the
smoke fails. The realm's user profile and its required actions are never
written here; real persons still fill email and name at their first sign-in.

The check persons get no realm role and no group but ``flow-check``: Flow
gives the members of that group the check grant only, and C, by its user
name, the data owner slot of the check folder (ADR 0176). The administrator
credentials stay in this container (``realm_setup.settings``). Standard
library only.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import ssl
import string
import sys
import urllib.parse
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TextIO

from realm_setup import HTTP_CREATED, HTTP_NOT_FOUND, HTTP_OK, SetupError, _call

__all__ = ["Admin", "SetupError", "command", "create", "password", "profile", "remove"]

NAMES = ("flow-check-1", "flow-check-2", "flow-check-3")
GROUP = "flow-check"
# The synthetic profile of a check person (test data, see above).
FIRST_NAME = "Check"
EMAIL_DOMAIN = "check.invalid"
PASSWORD_LENGTH = 32
_ALPHABET = string.ascii_letters + string.digits
HTTP_NO_CONTENT = 204
EX_USAGE = 2


@dataclass(frozen=True)
class Admin:
    """The administration interface of one realm, with the administrator token."""

    base: str
    realm: str
    token: str
    context: ssl.SSLContext | None

    def _request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # noqa: S310 - https only, checked in settings
            f"{self.base}/admin/realms/{self.realm}{path}",
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        status, raw = _call(request, self.context)
        return status, (json.loads(raw) if raw else None)

    def get(self, path: str, **query: str | int) -> Any:
        status, found = self._request("GET", f"{path}?{urllib.parse.urlencode(query)}")
        if status != HTTP_OK:
            raise SetupError(f"reading {path.split('/')[1]} failed with status {status}")
        return found

    def write(self, method: str, path: str, body: Any = None, ok: Sequence[int] = ()) -> None:
        status, _ = self._request(method, path, body)
        if status not in ok:
            raise SetupError(f"{method} {path.split('/')[1]} failed with status {status}")


def password() -> str:
    """A password of this run: 32 letters and digits from the system's random source."""
    return "".join(secrets.choice(_ALPHABET) for _ in range(PASSWORD_LENGTH))


def profile(name: str) -> dict[str, Any]:
    """The synthetic profile of check person ``name``: fixed test data under
    the reserved domain ``.invalid``, verified, no required action."""
    return {
        "email": f"{name}@{EMAIL_DOMAIN}",
        "firstName": FIRST_NAME,
        "lastName": name,
        "emailVerified": True,
        "requiredActions": [],
    }


def _ids(found: Any) -> list[str]:
    if not isinstance(found, list):
        raise SetupError("unexpected answer of the identity provider")
    ids = [item.get("id") for item in found if isinstance(item, dict)]
    if not all(isinstance(i, str) and i.replace("-", "").isalnum() for i in ids):
        raise SetupError("the identity provider named an invalid id")
    return [str(i) for i in ids]


def _group_id(admin: Admin) -> str | None:
    found = admin.get("/groups", search=GROUP, exact="true")
    for item in found if isinstance(found, list) else []:
        if isinstance(item, dict) and item.get("name") == GROUP:
            return _ids([item])[0]
    return None


def check_person_ids(admin: Admin) -> list[str]:
    """The check persons, by their fixed user names only: no other member
    of the group is ever logged out or deleted."""
    ids: list[str] = []
    for name in NAMES:
        found = admin.get("/users", username=name, exact="true")
        if not isinstance(found, list):
            raise SetupError("unexpected answer of the identity provider")
        ids += _ids([u for u in found if isinstance(u, dict) and u.get("username") == name])
    return sorted(set(ids))


def remove(admin: Admin) -> int:
    """Ends the sessions of the check persons and deletes them; the number removed."""
    removed = 0
    done = (HTTP_OK, HTTP_NO_CONTENT, HTTP_NOT_FOUND)
    for person in check_person_ids(admin):
        admin.write("POST", f"/users/{person}/logout", ok=done)
        admin.write("DELETE", f"/users/{person}", ok=done)
        removed += 1
    return removed


def create(admin: Admin, sink: TextIO) -> int:
    """Creates the check persons with new passwords; the number created. The
    lines ``user:password`` go to ``sink`` once all exist and nowhere else.
    Left-over check persons are removed first; a failure removes what was made
    and writes nothing."""
    try:
        remove(admin)
        if _group_id(admin) is None:
            admin.write("POST", "/groups", {"name": GROUP}, ok=(HTTP_CREATED,))
        drawn = {name: password() for name in NAMES}
        for name, value in drawn.items():
            admin.write(
                "POST",
                "/users",
                {
                    "username": name,
                    "enabled": True,
                    **profile(name),
                    "groups": [f"/{GROUP}"],
                    "credentials": [{"type": "password", "value": value, "temporary": False}],
                },
                ok=(HTTP_CREATED,),
            )
    except BaseException:
        with contextlib.suppress(SetupError):
            remove(admin)
        raise
    sink.writelines(f"{name}:{value}\n" for name, value in drawn.items())
    sink.flush()
    return len(NAMES)


def command(argv: Sequence[str], admin: Admin) -> int:
    """``create`` (the passwords on standard output, which flowctl sends into
    a 0600 file of the smoke's run directory) or ``remove``. Counts go to
    standard error; a password never does."""
    if list(argv) == ["create"]:
        print(f"check-persons: created {create(admin, sys.stdout)}", file=sys.stderr)
        return 0
    if list(argv) == ["remove"]:
        print(f"check-persons: removed {remove(admin)}", file=sys.stderr)
        return 0
    print("usage: check-persons create | check-persons remove", file=sys.stderr)
    return EX_USAGE
