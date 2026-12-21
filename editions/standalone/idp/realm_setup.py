"""Creates the realm of Flow at the bundled identity provider and sets it up.

Runs in the action container ``flow-idp-setup`` of the standalone delivery,
on the internal network of the identity provider only. It signs in as the
installation administrator, creates the realm when it is missing and hands
over to ``flow-idp setup``, which brings the realm into the state Flow needs
and changes nothing when it is already there (ADR 0057). Before that it
creates the first administrator of Flow named at the installation when the
person is missing, with a first password that has to be changed at the first
sign-in, and prints the id of the person as ``admin-person=<id>``. The
origin of the console (``FLOW_CONSOLE_URL``) goes to ``flow-idp setup``, which
sets the redirect and logout addresses of ``flow-console`` from it (ADR 0147).
The name of the first administrator goes to it as well: ``flow-idp setup``
creates the four person roles of Flow and gives ``flow-admin`` to that
person (FLO-17, FLO-35), at every run, so an upgrade brings them to an
installation made without them.

The administrator token is written to a file of this container's memory file
system (mode 0600) and removed afterwards; neither it nor the password is
printed. Standard library only.

``realm_setup.py check-persons create | remove`` creates or
removes the three check persons of the smoke test (``check_persons.py``)
with the same administrator sign-in.

``realm_setup.py persons add|set|remove|list ...`` (``flowctl persons``)
hands the call to ``flow-idp persons`` and ``realm_setup.py check-roles``
to ``flow-idp check-roles``, each with the administrator token in a file of
this container; the first password of a new person goes to standard output
once, which flowctl shows to the operator and nowhere else.
"""

from __future__ import annotations

import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_REALM = re.compile(r"^[a-z][a-z0-9-]{0,35}$")
_USER = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_URL = re.compile(r"^https://[a-z0-9.-]{1,253}(:[0-9]{1,5})?(/[a-z0-9/-]{0,64})?$")
_ADMIN = re.compile(r"^[a-z][a-z0-9._-]{0,62}$")
_PERSON_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_ORIGIN = re.compile(r"^https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$")
_MAX_PASSWORD = 256
_MIN_FIRST_PASSWORD = 16
_MAX_ANSWER = 1 << 20
HTTP_OK, HTTP_CREATED, HTTP_NOT_FOUND = 200, 201, 404
SETUP_CONFIG = "/etc/flow/idp-setup.toml"
KEYS_DIR = "/run/flow"


class SetupError(Exception):
    """The realm could not be created; the message names no secret."""


def secret(env: Mapping[str, str], name: str) -> str:
    """The value of ``name``, or the one line of the file ``<name>_FILE`` names
    (FLO-53-A1: the delivery mounts every secret as a file). A file that is
    named but missing, unreadable or longer than a password is refused; the
    message names the variable only."""
    path = env.get(f"{name}_FILE", "")
    if not path:
        return env.get(name, "")
    if env.get(name):
        raise SetupError(f"{name} and {name}_FILE are both set")
    try:
        with open(path, "rb") as file:
            data = file.read(_MAX_PASSWORD + 2)
    except OSError:
        raise SetupError(f"{name}_FILE cannot be read") from None
    try:
        return data.decode("utf-8").removesuffix("\n")
    except UnicodeDecodeError:
        raise SetupError(f"{name}_FILE is not UTF-8") from None


def settings(env: Mapping[str, str]) -> tuple[str, str, str, str]:
    """(base URL, realm, user, password), each checked for type and length."""
    base = env.get("FLOW_IDP_URL", "").rstrip("/")
    realm = env.get("FLOW_IDP_REALM", "")
    user = env.get("FLOW_IDP_ADMIN_USER", "")
    password = secret(env, "FLOW_IDP_ADMIN_PASSWORD")
    if not _URL.match(base):
        raise SetupError("FLOW_IDP_URL must be an https address")
    if not _REALM.match(realm):
        raise SetupError("FLOW_IDP_REALM is not a realm name")
    if not _USER.match(user):
        raise SetupError("FLOW_IDP_ADMIN_USER is not a user name")
    if not password or len(password) > _MAX_PASSWORD:
        raise SetupError("FLOW_IDP_ADMIN_PASSWORD is missing or too long")
    return base, realm, user, password


def admin_settings(env: Mapping[str, str]) -> tuple[str, str]:
    """(name, first password) of the first administrator of Flow. The
    password is a random secret of the installation: a short one or one that
    repeats the name is refused."""
    name = env.get("FLOW_ADMIN_NAME", "")
    password = secret(env, "FLOW_ADMIN_INITIAL_PASSWORD")
    if not _ADMIN.match(name):
        raise SetupError("FLOW_ADMIN_NAME is not a user name")
    if not _MIN_FIRST_PASSWORD <= len(password) <= _MAX_PASSWORD or name in password:
        raise SetupError("FLOW_ADMIN_INITIAL_PASSWORD is missing, too short or too long")
    return name, password


def console_url(env: Mapping[str, str]) -> str:
    """The origin of the console: https, host and port, nothing else."""
    value = env.get("FLOW_CONSOLE_URL", "").rstrip("/")
    if not _ORIGIN.match(value):
        raise SetupError("FLOW_CONSOLE_URL must be an https origin")
    return value


def setup_command(
    base: str, token_file: Path, console: str, first_admin: str | None = None
) -> list[str]:
    """``flow-idp setup`` for the realm of the delivery."""
    more = ["--first-admin", first_admin] if first_admin is not None else []
    return [
        "flow-idp",
        "setup",
        "--config",
        SETUP_CONFIG,
        "--keys-dir",
        KEYS_DIR,
        "--idp",
        base,
        "--admin-token-file",
        str(token_file),
        "--console-url",
        console,
        *more,
    ]


def admin_name(env: Mapping[str, str]) -> str:
    """The user name of the first administrator of Flow."""
    name = env.get("FLOW_ADMIN_NAME", "")
    if not _ADMIN.match(name):
        raise SetupError("FLOW_ADMIN_NAME is not a user name")
    return name


def idp_command(
    base: str, realm: str, token_file: Path, first_admin: str, argv: list[str]
) -> list[str]:
    """``flow-idp persons ...`` or ``flow-idp check-roles`` for the realm of the
    delivery; ``argv`` holds the action and its arguments, checked there."""
    common = ["--realm", realm, "--idp", base, "--admin-token-file", str(token_file),
              "--first-admin", first_admin]  # fmt: skip
    if argv[0] == "check-roles":
        return ["flow-idp", "check-roles", *common, *argv[1:]]
    return ["flow-idp", "persons", *common, *argv]


def _call(request: urllib.request.Request, context: ssl.SSLContext | None) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(request, context=context, timeout=30) as answer:  # noqa: S310 - https only, checked in settings
            return answer.status, answer.read(_MAX_ANSWER)
    except urllib.error.HTTPError as error:
        with error:  # an unclosed error answer leaks its file
            return error.code, b""


def admin_token(
    base: str,
    credentials: tuple[str, str],
    context: ssl.SSLContext | None,
    *,
    attempts: int = 40,
    pause: float = 3.0,
) -> str:
    """Token of the installation administrator; waits while the provider starts."""
    user, password = credentials
    form = urllib.parse.urlencode(
        {"grant_type": "password", "client_id": "admin-cli", "username": user, "password": password}
    ).encode()
    url = f"{base}/realms/master/protocol/openid-connect/token"
    status = 0
    for attempt in range(attempts):
        if attempt:
            time.sleep(pause)
        try:
            status, body = _call(urllib.request.Request(url, data=form, method="POST"), context)  # noqa: S310
        except (urllib.error.URLError, OSError):
            continue
        if status == HTTP_OK:
            token = json.loads(body).get("access_token")
            if isinstance(token, str) and token:
                return token
    raise SetupError(f"no administrator token from the identity provider (last status {status})")


def ensure_realm(base: str, realm: str, token: str, context: ssl.SSLContext | None) -> bool:
    """Create the realm when it is missing; True when it was created."""
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    found, _ = _call(
        urllib.request.Request(f"{base}/admin/realms/{realm}", headers=headers),  # noqa: S310
        context,
    )
    if found == HTTP_OK:
        return False
    if found != HTTP_NOT_FOUND:
        raise SetupError(f"reading the realm failed with status {found}")
    body = json.dumps({"realm": realm, "enabled": True, "sslRequired": "all"}).encode()
    created, _ = _call(
        urllib.request.Request(  # noqa: S310
            f"{base}/admin/realms", data=body, headers=headers, method="POST"
        ),
        context,
    )
    if created != HTTP_CREATED:
        raise SetupError(f"creating the realm failed with status {created}")
    return True


def _person(base: str, realm: str, name: str, headers: dict[str, str], context: Any) -> str | None:
    query = urllib.parse.urlencode({"username": name, "exact": "true"})
    status, body = _call(
        urllib.request.Request(f"{base}/admin/realms/{realm}/users?{query}", headers=headers),  # noqa: S310
        context,
    )
    if status != HTTP_OK:
        raise SetupError(f"reading the administrator failed with status {status}")
    found = json.loads(body)
    if not isinstance(found, list) or not found:
        return None
    person = found[0].get("id") if isinstance(found[0], dict) else None
    if not isinstance(person, str) or not _PERSON_ID.match(person):
        raise SetupError("the identity provider named no id of the administrator")
    return person


def ensure_admin(
    base: str,
    realm: str,
    token: str,
    admin: tuple[str, str],
    context: ssl.SSLContext | None,
) -> str:
    """Id of the first administrator of Flow; the person is created when
    missing and then has to change the first password at the first sign-in.
    A person who is there is left as is: no password is set again."""
    name, password = admin
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    person = _person(base, realm, name, headers, context)
    if person is not None:
        return person
    body = json.dumps(
        {
            "username": name,
            "enabled": True,
            "requiredActions": ["UPDATE_PASSWORD"],
            "credentials": [{"type": "password", "value": password, "temporary": True}],
        }
    ).encode()
    created, _ = _call(
        urllib.request.Request(  # noqa: S310
            f"{base}/admin/realms/{realm}/users", data=body, headers=headers, method="POST"
        ),
        context,
    )
    if created != HTTP_CREATED:
        raise SetupError(f"creating the administrator failed with status {created}")
    person = _person(base, realm, name, headers, context)
    if person is None:
        raise SetupError("the administrator is missing after it was created")
    return person


def run(env: Mapping[str, str], context: ssl.SSLContext | None) -> int:
    base, realm, user, password = settings(env)
    admin = admin_settings(env)
    console = console_url(env)
    token = admin_token(base, (user, password), context)
    created = ensure_realm(base, realm, token, context)
    print(f"realm {realm}: {'created' if created else 'present'}")
    print(f"admin-person={ensure_admin(base, realm, token, admin, context)}")
    return _with_token(token, lambda token_file: setup_command(base, token_file, console, admin[0]))


def _with_token(token: str, command: Any) -> int:
    """Runs ``command(token_file)`` with the administrator token in a file of
    this container's memory (mode 0600), removed afterwards."""
    with tempfile.TemporaryDirectory() as scratch:
        token_file = Path(scratch) / "admin-token"
        token_file.touch(mode=0o600)
        token_file.write_text(token)
        done = subprocess.run(  # noqa: S603 - fixed program and checked arguments
            command(token_file),
            check=False,
        )
    return done.returncode


ACTIONS = ("persons", "check-roles")


def idp_run(argv: list[str], env: Mapping[str, str], context: ssl.SSLContext | None) -> int:
    """``persons ...`` or ``check-roles`` with the administrator token."""
    if argv[0] == "persons":
        argv = argv[1:]
        if not argv:
            raise SetupError("persons needs an action: add, set, remove or list")
    base, realm, user, password = settings(env)
    first_admin = admin_name(env)
    token = admin_token(base, (user, password), context)
    return _with_token(
        token, lambda token_file: idp_command(base, realm, token_file, first_admin, argv)
    )


def check_persons_run(
    argv: list[str], env: Mapping[str, str], context: ssl.SSLContext | None
) -> int:
    """The check persons of the smoke test, with the administrator token."""
    import check_persons  # noqa: PLC0415 - only this action needs it

    base, realm, user, password = settings(env)
    admin = check_persons.Admin(base, realm, admin_token(base, (user, password), context), context)
    try:
        return check_persons.command(argv, admin)
    except check_persons.SetupError as error:
        # Run as a program, this file is __main__ and check_persons holds
        # the error class of the module realm_setup.
        raise SetupError(str(error)) from None


def main() -> int:
    try:
        if sys.argv[1:2] == ["check-persons"]:
            return check_persons_run(sys.argv[2:], os.environ, ssl.create_default_context())
        if sys.argv[1:2] and sys.argv[1] in ACTIONS:
            return idp_run(sys.argv[1:], os.environ, ssl.create_default_context())
        return run(os.environ, ssl.create_default_context())
    except SetupError as error:
        print(f"realm setup failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
