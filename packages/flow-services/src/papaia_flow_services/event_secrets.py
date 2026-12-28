"""Signing secrets of add-on events that the platform core provisions (ADR 0204).

Core 1.13.0 (contract generation 23) keeps one secret per event entry of a
provider and receiver and renders every secret of Flow into one variable of
the bundle, ``FLOW_EVENT_SECRETS``: per link ``<link>:<secret>``, while a
rotation window is open ``<link>:<secret>:<previous>:<not after>`` (the end of
the window in Unix seconds), the links separated by ``;``. The link is the
entry slug, the name the receiver is posted to (``/links/<link>/events``).
flow-pki-init writes the value into a file of flow-control
(``FLOW_EVENT_SECRETS_FILE``), never into an environment value (FLO-53-A1).

A secret provisioned for a link replaces the one ``flow link secret`` stores;
the old secret of a rotation is accepted until the window ends.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from papaia_flow_contract import link

log = logging.getLogger("papaia.flow.event_secrets")

VARIABLE = "FLOW_EVENT_SECRETS"
FILE_VARIABLE = "FLOW_EVENT_SECRETS_FILE"
SECRET_BYTES = 32
ITEMS_MAX = 256
FILE_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class Provisioned:
    """The secret of one link and, during a rotation, the one before it."""

    current: bytes
    previous: bytes | None = None
    not_after: int = 0

    def secrets(self, now: float) -> tuple[bytes, ...]:
        """The secrets a signature is checked against at ``now`` (Unix seconds)."""
        if self.previous is not None and now < self.not_after:
            return (self.current, self.previous)
        return (self.current,)


def _secret(value: str) -> bytes:
    raw = base64.b64decode(value, validate=True)
    if len(raw) != SECRET_BYTES:
        raise ValueError("not 32 bytes")
    return raw


def parse(value: str) -> tuple[dict[str, Provisioned], list[str]]:
    """The provisioned secrets by link, and one problem per item that was left
    out (named by its position and link, never by its value)."""
    found: dict[str, Provisioned] = {}
    problems: list[str] = []
    items = [item.strip() for item in value.split(";") if item.strip()]
    if len(items) > ITEMS_MAX:
        return {}, [f"{VARIABLE}: more than {ITEMS_MAX} links"]
    for position, item in enumerate(items, start=1):
        parts = item.split(":")
        name = parts[0]
        where = f"{VARIABLE} item {position}"
        if not link.ADDON_NAME.fullmatch(name):
            problems.append(f"{where}: no link name")
            continue
        if name in found:
            problems.append(f"{where}: link {name} named twice")
            continue
        try:
            if len(parts) == 2:  # noqa: PLR2004 - link and secret
                found[name] = Provisioned(_secret(parts[1]))
            elif len(parts) == 4:  # noqa: PLR2004 - and the previous one with its end
                if not parts[3].isdigit():
                    raise ValueError("no end of the window")
                found[name] = Provisioned(_secret(parts[1]), _secret(parts[2]), int(parts[3]))
            else:
                raise ValueError("wrong number of fields")
        except (binascii.Error, ValueError):
            problems.append(f"{where}: link {name} has no valid secret")
    return found, problems


@dataclass
class SecretsFile:
    """The file flow-pki-init writes, read again whenever it changes (a new
    start of the add-on writes it anew). A missing file is no link; a link,
    a file others may write or an oversized one is refused whole."""

    path: Path
    _seen: tuple[int, int, int] | None = None
    _found: dict[str, Provisioned] = field(default_factory=dict)

    def __call__(self) -> Mapping[str, Provisioned]:
        try:
            info = os.lstat(self.path)
        except FileNotFoundError:
            self._seen, self._found = None, {}
            return self._found
        except OSError as exc:
            log.warning("event secrets: %s not readable (%s)", self.path, type(exc).__name__)
            return self._found
        key = (info.st_ino, info.st_mtime_ns, info.st_size)
        if key == self._seen:
            return self._found
        self._seen = key
        problem = None
        if not stat.S_ISREG(info.st_mode):
            problem = "no plain file"
        elif info.st_mode & 0o022:
            problem = "writable by others"
        elif info.st_size > FILE_MAX_BYTES:
            problem = "too large"
        if problem is not None:
            log.warning("event secrets: %s refused (%s)", self.path, problem)
            self._found = {}
            return self._found
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            with os.fdopen(fd, "rb") as handle:
                value = handle.read(FILE_MAX_BYTES + 1).decode("ascii")
        except (OSError, UnicodeDecodeError) as exc:
            log.warning("event secrets: %s not readable (%s)", self.path, type(exc).__name__)
            self._found = {}
            return self._found
        self._found, problems = parse(value)
        for item in problems:
            log.warning("event secrets: %s", item)
        return self._found
