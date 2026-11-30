"""The halt of the whole platform, read by Flow (FL-40, PLT-61; ADR 0134).

The platform stops every write, send and delete of the installation with one
command on the host. The command needs no service: it writes the state file

    <state folder>/halt.json  =  {"active", "since", "reason", "by"}

and replaces it by a rename. Flow mounts the *folder* read-only (a mounted
file would stay the old one after the rename) and names it in
``FLOW_HALT_DIR``. Without the variable Flow runs outside a platform and only
its own kill switches exist.

Three places read the file, each with one ``stat`` call and without network:

* flow-control before it hands out a step, a delivery, a test-set run, a
  compensation or a poll, and before it marks an attempt;
* a worker before each claim round and before each step;
* flow-control once per round (:func:`mirror`), which turns the state into
  the kill switch ``platform`` of the execution layer. From then on the halt
  acts like the global kill switch of Flow: runs pause, a call that was on
  its way goes to review (ADR 0028), and lifting the halt lets waiting runs
  continue. Setting and lifting are audited with the account of the host
  and the reason of the file.

A file that cannot be read or is outside the format counts as an active halt,
and so does a missing folder: the mount is part of the installation. No file
is no halt.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

ENV_DIR = "FLOW_HALT_DIR"
STATE_FILE = "halt.json"
# Kill switch of the execution layer that mirrors the file.
SCOPE = "platform"
MAX_FILE_BYTES = 4096
MAX_REASON = 500
MAX_BY = 255
_FIELDS = frozenset({"active", "since", "reason", "by"})
# Actor of the audit entry when the file names nobody usable.
UNKNOWN_ACTOR = "host:unknown"
# The fixed notice of every interface while the platform is halted.
NOTICE = {
    "de": "Die Plattform ist angehalten. Es werden keine Schritte ausgeführt.",
    "en": "The platform is stopped. No steps are executed.",
}
# The notice while the global kill switch of Flow is on.
GLOBAL_NOTICE = {
    "de": "Flow ist durch den Not-Aus angehalten. Es werden keine Schritte ausgeführt.",
    "en": "Flow is stopped by the emergency stop. No steps are executed.",
}


@dataclass(frozen=True)
class HaltState:
    active: bool
    since: int | None = None
    reason: str = ""
    by: str = ""
    # Why the file could not be used, as a fixed word; such a state is active.
    problem: str | None = None


_NONE = HaltState(False)


def _unusable(problem: str) -> HaltState:
    return HaltState(True, problem=problem)


def _text(value: object, limit: int) -> bool:
    return isinstance(value, str) and len(value) <= limit and (value == "" or value.isprintable())


def parse(raw: bytes) -> HaltState:
    """The state in ``raw``; anything outside the format is an active halt.
    The problem is a fixed word and never part of the content."""
    if len(raw) > MAX_FILE_BYTES:
        return _unusable("too_large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _unusable("not_json")
    if not isinstance(data, dict) or set(data) != _FIELDS:
        return _unusable("fields")
    active, since, reason, by = data["active"], data["since"], data["reason"], data["by"]
    checks = {
        "active": isinstance(active, bool),
        "since": isinstance(since, int) and not isinstance(since, bool) and since >= 0,
        "reason": _text(reason, MAX_REASON),
        "by": _text(by, MAX_BY) and bool(by),
    }
    for name, good in checks.items():
        if not good:
            return _unusable(name)
    return HaltState(active, since, reason, by)


def _signature(path: Path) -> tuple[int, int, int] | str | None:
    """What identifies the file's content; a word for a file that cannot be
    used; ``None`` for no file."""
    try:
        found = path.stat()
    except FileNotFoundError:
        return None if path.parent.is_dir() else "folder_missing"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(found.st_mode):
        return "not_a_file"
    if found.st_size > MAX_FILE_BYTES:
        return "too_large"
    return (found.st_ino, found.st_mtime_ns, found.st_size)


def _load(path: Path) -> HaltState:
    try:
        with path.open("rb") as handle:
            return parse(handle.read(MAX_FILE_BYTES + 1))
    except FileNotFoundError:
        return _NONE  # removed between the stat call and the read
    except OSError:
        return _unusable("unreadable")


def read(directory: Path) -> HaltState:
    """The state of the folder, read now."""
    path = Path(directory) / STATE_FILE
    signature = _signature(path)
    if signature is None:
        return _NONE
    if isinstance(signature, str):
        return _unusable(signature)
    return _load(path)


class HaltWatch:
    """The state of one folder. Every call costs one ``stat``; the file is
    read again only when it was replaced or changed."""

    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self._path = self.directory / STATE_FILE
        self._signature: tuple[int, int, int] | str | None = None
        self._state = _NONE

    def state(self) -> HaltState:
        signature = _signature(self._path)
        if signature != self._signature or isinstance(signature, str):
            if signature is None:
                self._state = _NONE
            elif isinstance(signature, str):
                self._state = _unusable(signature)
            else:
                self._state = _load(self._path)
            self._signature = signature
        return self._state

    def active(self) -> bool:
        return self.state().active


def active(watch: HaltWatch | None) -> bool:
    """Is the platform halted? Without a watch there is no platform."""
    return watch is not None and watch.active()


def from_env(env: Mapping[str, str]) -> HaltWatch | None:
    """The watch of ``FLOW_HALT_DIR``; ``None`` outside a platform."""
    value = env.get(ENV_DIR, "").strip()
    if not value:
        return None
    if not os.path.isabs(value):
        raise ValueError(f"{ENV_DIR} must be an absolute path")
    return HaltWatch(Path(value))


class SwitchLayer(Protocol):
    async def kill_switches(self) -> list[str]: ...

    async def set_kill_switch(
        self, scope: str, on: bool, reason: str | None = None, actor: str | None = None
    ) -> int: ...


async def mirror(layer: SwitchLayer, watch: HaltWatch) -> int:
    """Bring the kill switch ``platform`` in line with the file; returns the
    number of runs it paused or let continue. The switch lives in the
    database, so a restart of Flow neither sets nor lifts it.

    The execution layer writes the operator entry (``kill_on``, ``kill_off``)
    in the transaction of the change, with the account and the reason of the
    file; in the stack that entry is the audit row of the platform."""
    state = watch.state()
    if state.active == (SCOPE in await layer.kill_switches()):
        return 0
    if state.problem is not None:
        reason = "halt state unusable: " + state.problem
    elif state.reason:
        reason = state.reason
    elif state.active:
        reason = "platform halt"
    else:
        reason = "platform halt lifted" if state.by else "halt state removed"
    return await layer.set_kill_switch(
        SCOPE, state.active, reason=reason, actor=state.by or UNKNOWN_ACTOR
    )
