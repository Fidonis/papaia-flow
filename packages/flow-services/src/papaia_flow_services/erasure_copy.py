"""The local copy of the erasure journal as the only source of a replay
(RE-06, PLT-66; ADR 0160, addendum of 2026-12-16).

While the core keeps no erasure journal at a backup target, every line of Flow
lies in the local copy alone (volume ``papaia-erasure``, never backed up, so a
restore leaves it as it is). The core says so with
``PAPAIA_ERASURE_TARGET=none``, and ``erasure-replay`` then reads the copy. The
replay names how far the copy reaches:

``complete``
    the copy continues the numbering of the restore point;
``behind``
    the copy ends before the state of the restore point, or lines in it stand
    for lost ones;
``missing``
    there is no copy, for example on a new host, or it was set aside.

With ``behind`` and ``missing`` deletions after the restore point may be back.

The numbering goes on from the copy, so a new copy would start at 1 again and a
later replay would skip its first lines as already applied. :meth:`LocalCopy.fill`
therefore writes one line without an object (reason ``copy_lost``) for every
number up to the applied ``seq``.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from papaia_kit.erasure import ErasureKey, JournalEntry, Kind

from papaia_flow_services import erasure_journal

TARGET_ENV = "PAPAIA_ERASURE_TARGET"
NO_TARGET = "none"
COPY_LOST = "copy_lost"
_NO_OBJECT = erasure_journal.delegation_ref(uuid.UUID(int=0))
_FILE_MODE = 0o640


class CopyState(StrEnum):
    COMPLETE = "complete"
    BEHIND = "behind"
    MISSING = "missing"


def no_target(env: Mapping[str, str]) -> bool:
    """Whether the core says that no journal was ever kept at a target."""
    value = env.get(TARGET_ENV, "").strip()
    if value not in ("", NO_TARGET):
        raise ValueError(f"{TARGET_ENV} is {NO_TARGET!r} or not set")
    return value == NO_TARGET


def is_filler(entry: JournalEntry) -> bool:
    """A line that stands for a lost one; there is nothing to apply."""
    return entry.reason == COPY_LOST and entry.object_ref == _NO_OBJECT


def _write(path: Path, data: bytes) -> None:
    """Replace ``path`` in one step, on disk before it returns."""
    tmp = path.with_name(path.name + ".new")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


@dataclass(frozen=True)
class LocalCopy:
    """The volume ``papaia-erasure``. Only an action that holds the leadership
    changes it, so no line is written meanwhile."""

    directory: Path

    @property
    def journal(self) -> Path:
        return self.directory / f"{erasure_journal.MODULE}.jsonl"

    @property
    def _started(self) -> Path:
        return self.directory / f".{erasure_journal.MODULE}.started"

    @property
    def _lost(self) -> Path:
        return self.directory / f".{erasure_journal.MODULE}.lost"

    def start(self) -> None:
        """The journal service runs with this volume: an installation without
        any deletion is told from a new, empty volume."""
        self._started.touch(mode=_FILE_MODE)

    def state(
        self, entries: Sequence[JournalEntry], pending: Iterable[JournalEntry], applied: int
    ) -> CopyState:
        """``entries`` of the copy in order, ``pending`` those after ``applied``."""
        if self._lost.exists():
            # Set aside, or a run that stopped after it filled the copy.
            return CopyState(self._lost.read_text(encoding="ascii").strip())
        if not entries:
            unknown = applied > 0 or not self._started.exists()
            return CopyState.MISSING if unknown else CopyState.COMPLETE
        if entries[-1].seq < applied or any(is_filler(e) for e in pending):
            return CopyState.BEHIND
        return CopyState.COMPLETE

    def fill(self, state: CopyState, key: ErasureKey, end: int, applied: int) -> None:
        """Lines for the numbers ``end + 1`` to ``applied``, which the copy lacks."""
        if end >= applied:
            return
        _write(self._lost, f"{state.value}\n".encode("ascii"))
        kept = self.journal.read_bytes() if self.journal.exists() else b""
        now = datetime.now(tz=UTC)
        at = f"{now:%Y-%m-%dT%H:%M:%S}.{now.microsecond // 1000:03d}Z"
        lines = (
            JournalEntry(
                id=str(uuid.uuid4()),
                module=erasure_journal.MODULE,
                seq=seq,
                kind=Kind.REVOKE,
                object_ref=_NO_OBJECT,
                subject_ref=key.subject_ref(COPY_LOST),
                at=at,
                reason=COPY_LOST,
            ).to_line()
            for seq in range(end + 1, applied + 1)
        )
        # A torn last line is cut off, as the kit does when it appends.
        whole = kept[: kept.rfind(b"\n") + 1]
        _write(self.journal, whole + "".join(lines).encode("ascii"))

    def settled(self) -> None:
        """The replay reported the state; the next one looks at the copy again."""
        self._lost.unlink(missing_ok=True)

    def aside_name(self) -> str | None:
        """The name :meth:`set_aside` gives the copy; None without a copy."""
        if not self.journal.exists():
            return None
        stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
        return f"{self.journal.name}.set-aside-{stamp}"

    def set_aside(self, key: ErasureKey, applied: int, name: str) -> None:
        """Keep a copy that cannot be read as ``name`` and go on after
        ``applied``. Nothing is deleted."""
        _write(self._lost, f"{CopyState.MISSING.value}\n".encode("ascii"))
        self.journal.rename(self.directory / name)
        self.fill(CopyState.MISSING, key, 0, applied)
