"""Secrets as files (FLO-53-A1, PLT-65-A1).

A delivery passes no secret as an environment value: ``docker inspect``
would show it. It mounts the secret as a file, read-only and only into the
service that needs it, and names the file in ``<NAME>_FILE``. Each process
calls :func:`apply` once at its start, before it reads a setting:

* ``<NAME>_FILE`` for a name of :data:`NAMES` sets ``<NAME>`` in the memory
  of the process to the content of the file. A file that is not there leaves
  the secret unset (Compose mounts nothing for an empty secret); the setting
  that needs it then refuses to start as before;
* ``FLOW_DSN_PASSWORD_FILE`` completes ``FLOW_DSN``, which names the role
  without a password, with the password of the file. The file must exist.

A file holds one line of at most :data:`MAX_BYTES` bytes; a trailing line
break is dropped. An error names the variable, never the value.
"""

from __future__ import annotations

import os
import re
from collections.abc import MutableMapping
from pathlib import Path
from typing import Final
from urllib.parse import quote

# Secrets a process may read from a file instead of an environment value.
NAMES: Final = ("FLOW_CONNECT_CLIENT_SECRET",)
DSN_PASSWORD_FILE: Final = "FLOW_DSN_PASSWORD_FILE"  # noqa: S105 - the name of a setting
MAX_BYTES: Final = 4096
# scheme://role@hosts...; the role carries no password of its own.
_DSN: Final = re.compile(r"^(?P<scheme>postgres(?:ql)?://)(?P<role>[^@/?#:]+)@(?P<rest>[^@]+)$")


class SecretFileError(ValueError):
    """A secret file is missing, unreadable or malformed; names the variable only."""


def _read(variable: str, path: str) -> str | None:
    """The one line of ``path``; None when the file is not there."""
    file = Path(path)
    if not file.exists():
        return None
    if not file.is_file():
        raise SecretFileError(f"{variable} does not name a file")
    try:
        data = file.read_bytes()
    except OSError as exc:
        raise SecretFileError(f"{variable}: the file cannot be read ({exc.strerror})") from None
    if len(data) > MAX_BYTES:
        raise SecretFileError(f"{variable}: the file is larger than {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SecretFileError(f"{variable}: the file is not UTF-8") from None
    text = text.removesuffix("\n").removesuffix("\r")
    if not text or "\n" in text or "\r" in text:
        raise SecretFileError(f"{variable}: the file must hold one non-empty line")
    return text


def _dsn_with_password(dsn: str, password: str) -> str:
    match = _DSN.match(dsn)
    if match is None:
        raise SecretFileError(
            f"{DSN_PASSWORD_FILE} needs FLOW_DSN as postgresql://role@host/database"
            " without a password of its own"
        )
    secret = quote(password, safe="")
    return f"{match['scheme']}{match['role']}:{secret}@{match['rest']}"


def apply(env: MutableMapping[str, str]) -> None:
    """Read the secret files ``env`` names into ``env`` (see the module text)."""
    for name in NAMES:
        variable = f"{name}_FILE"
        path = env.get(variable, "")
        if not path:
            continue
        if env.get(name):
            raise SecretFileError(f"{name} and {variable} are both set; name one of them")
        value = _read(variable, path)
        if value is not None:
            env[name] = value
    path = env.get(DSN_PASSWORD_FILE, "")
    if path:
        password = _read(DSN_PASSWORD_FILE, path)
        if password is None:
            raise SecretFileError(f"{DSN_PASSWORD_FILE} names no file")
        env["FLOW_DSN"] = _dsn_with_password(env.get("FLOW_DSN", ""), password)


def start(program: str) -> None:  # pragma: no cover - process entry point
    """:func:`apply` on the environment of this process; stops the start on an error."""
    try:
        apply(os.environ)
    except SecretFileError as exc:
        raise SystemExit(f"{program}: {exc}") from None
