"""What flow-control says about the directory of persons (SE-26, ADR 0061).

flow-control reads the persons of the realm with the client ``flow-directory``.
The platform creates no such client: its accounts never hold a right on the
administration API. Without one the directory stays empty, and three cases
must not look alike:

* **no account** — the identity provider does not know the client (401
  ``invalid_client``) and no person was ever recorded. The installation runs
  without a directory. That is told once at the start, not in every round.
* **failing** — anything else: the provider is not reachable, the account
  lacks its right or its key, or persons are recorded already, so a lock of a
  leaver no longer arrives. That is a warning in every round.
* **filled** — the last reconciliation went through.

The state also goes into a file (``FLOW_DIRECTORY_REPORT``) that the action
``doctor`` of the platform reads: it holds no credential and cannot ask the
database. The file names no person, no count and no address.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("papaia.flow.control")

REPORT_ENV = "FLOW_DIRECTORY_REPORT"
FILLED = "filled"
NO_ACCOUNT = "no_account"
FAILING = "failing"
STATES = (FILLED, NO_ACCOUNT, FAILING)
MAX_BYTES = 4096

NO_ACCOUNT_TEXT = (
    "no directory of persons: the identity provider knows no client flow-directory."
    " Notifications reach nobody, no deputy can be chosen in the personal area, and a"
    " person who leaves is kept out by the identity provider only. The reconciliation goes"
    ' on quietly; section "Person directory" of the README sets the client up (%s)'
)
BACK_TEXT = "directory of persons available: the reconciliation went through"


@dataclass
class DirectoryReport:
    """Log and report file of the reconciliation."""

    path: Path | None = None
    _told: bool = field(default=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> DirectoryReport:
        path = env.get(REPORT_ENV, "").strip()
        return cls(Path(path) if path else None)

    def filled(self) -> None:
        if self._told:
            log.info(BACK_TEXT)
            self._told = False
        self._write(FILLED)

    def no_account(self, failure: str) -> None:
        if not self._told:
            log.warning(NO_ACCOUNT_TEXT, failure)
            self._told = True
        self._write(NO_ACCOUNT)

    def failing(self, failure: str) -> None:
        log.warning("directory reconciliation failed: %s", failure)
        self._write(FAILING)

    def _write(self, state: str) -> None:
        """Atomic, readable by the doctor; a file that cannot be written
        never stops the reconciliation."""
        if self.path is None:
            return
        at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"state": state, "at": at}), "utf-8")
            tmp.chmod(0o644)
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("state of the directory not written: %s", type(exc).__name__)


def read(path: Path) -> tuple[str, str]:
    """State and time of the last round; ``FileNotFoundError`` before the
    first one, ``ValueError`` for a file of another form."""
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("too large")
    found: Any = json.loads(raw)
    if not isinstance(found, dict) or found.get("state") not in STATES:
        raise ValueError("no state")
    at = found.get("at")
    return str(found["state"]), at if isinstance(at, str) and len(at) <= 32 else ""  # noqa: PLR2004
