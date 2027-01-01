"""Flow's erasure journal in the stack (RE-06, RE-65; FL-43; PLT-66).

Every deletion of personal data in Flow, and every revocation of a
delegation, writes one line through the writer of the kit
(:class:`papaia_kit.erasure.ErasureJournal`) to
``<backup target>/erasure-journal/papaia-flow.jsonl``, with a local copy in
the volume ``papaia-erasure`` (never backed up). A line names the object and
the HMAC of the person (``subject_ref``), never content. Flow stores the
``seq`` it applied last in ``flow_api.erasure_applied``.

The journal is named after the add-on, ``papaia-flow``: the core creates
``<add-on>.jsonl`` at the backup target and binds that one file into the
writer services of the add-on only (the service of the reserved action
``erasure-replay`` and the one behind the ``me`` entry), which run as the
account that owns the core's configuration (ADR 0182). flow-control is none
of them: it hands every line to the journal service ``flow-lifecycle
journal`` (:mod:`papaia_flow_services.journal_service`) over a Unix socket in
a volume only the two share (``FLOW_ERASURE_SOCKET``) and waits for its
``seq``; the journal service alone holds the key, the local copy and the
journal file.

After ``papaia-ctl restore`` or ``rollback`` the module action
``erasure-replay`` (:mod:`papaia_flow_services.stack_restore`) applies every
line after that ``seq`` again, so nothing deleted after the restore point
comes back. Flow never replays on its own.

Object references of Flow (anything else is refused, on writing and on
replaying):

==========================  ===============  =====================================
``object_ref``              ``kind``         applied again as
==========================  ===============  =====================================
``run:<id>``                ``erase``        payload, side tables and artifacts of
                                             the run (cancelled first if restored
                                             as unfinished)
``delegation:<uuid>``       ``revoke``       the delegation ends without material
                                             and the person's runs halt
``notifications``           ``erase_subject`` the deliveries to the person
``person``                  ``erase_subject`` deliveries, address, preferences, the
                                             rate bucket and the unsaved drafts of the
                                             person, and their names in the directory
==========================  ===============  =====================================

Configuration of the journal service and of the action (all three or none):
``FLOW_ERASURE_KEY_FILE`` (installation key ``erasure-hmac``),
``FLOW_ERASURE_TARGET_DIR`` and ``FLOW_ERASURE_LOCAL_DIR``; optional
``FLOW_ERASURE_MIRROR_DIR``. flow-control names only ``FLOW_ERASURE_SOCKET``.
Without any of them (standalone) nothing is written and the block protocol
(SE-66) stays the way deletions survive a restore.
"""

from __future__ import annotations

import json
import logging
import re
import socket
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import asyncpg
from papaia_kit.erasure import ErasureJournal, ErasureKey, JournalUnavailableError, Kind

from papaia_flow_services import platform_audit

log = logging.getLogger("papaia.flow.erasure")

# The name of the add-on: the core names the journal file after it (ADR 0182).
MODULE = "papaia-flow"
KEY_ENV = "FLOW_ERASURE_KEY_FILE"
TARGET_ENV = "FLOW_ERASURE_TARGET_DIR"
LOCAL_ENV = "FLOW_ERASURE_LOCAL_DIR"
MIRROR_ENV = "FLOW_ERASURE_MIRROR_DIR"
SOCKET_ENV = "FLOW_ERASURE_SOCKET"
# One request and one answer per connection, each one line of JSON.
MAX_MESSAGE_BYTES = 64 * 1024
CLIENT_TIMEOUT_S = 15.0

PERSON = "person"
NOTIFICATIONS = "notifications"
_RUN = re.compile(r"run:([1-9][0-9]{0,18})")
_DELEGATION = re.compile(
    r"delegation:([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
)
_KINDS: dict[str, Kind] = {
    "run": Kind.ERASE,
    "delegation": Kind.REVOKE,
    NOTIFICATIONS: Kind.ERASE_SUBJECT,
    PERSON: Kind.ERASE_SUBJECT,
}


class ForeignReferenceError(ValueError):
    """An object reference or kind that Flow does not write."""


def run_ref(run_id: int) -> str:
    value: object = run_id  # checked at run time: callers are not always typed
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ForeignReferenceError("a run id is a positive integer")
    return f"run:{run_id}"


def delegation_ref(delegation_id: uuid.UUID) -> str:
    return f"delegation:{uuid.UUID(str(delegation_id))}"


def parse_ref(kind: Kind, object_ref: str) -> tuple[str, str]:
    """``(what, id)`` of a reference of Flow; refuses everything else."""
    if match := _RUN.fullmatch(object_ref):
        what, ident = "run", match.group(1)
    elif match := _DELEGATION.fullmatch(object_ref):
        what, ident = "delegation", match.group(1)
    elif object_ref in (PERSON, NOTIFICATIONS):
        what, ident = object_ref, ""
    else:
        raise ForeignReferenceError("not an object reference of Flow")
    if _KINDS[what] is not kind:
        raise ForeignReferenceError(
            f"{what} is journaled as {_KINDS[what].value}, not {kind.value}"
        )
    return what, ident


# -- the applied seq --------------------------------------------------------------------------


async def applied_seq(con: asyncpg.Connection | asyncpg.Pool) -> int:
    seq = await con.fetchval("SELECT seq FROM flow_api.erasure_applied WHERE module = $1", MODULE)
    return int(seq or 0)


async def store_applied(con: asyncpg.Connection | asyncpg.Pool, seq: int) -> None:
    """The applied ``seq`` only rises."""
    await con.execute(
        "INSERT INTO flow_api.erasure_applied (module, seq) VALUES ($1, $2)"
        " ON CONFLICT (module) DO UPDATE SET seq = greatest(flow_api.erasure_applied.seq,"
        " EXCLUDED.seq), applied_at = clock_timestamp()",
        MODULE,
        seq,
    )


# -- audit rows of the kit --------------------------------------------------------------------


@dataclass
class Rows:
    """The sink of the journal: it collects the ``papaia.audit/1`` rows the
    kit builds while it writes one line. The sink is one per process; the
    writer takes the rows of its call with :meth:`take` before it awaits
    anything, so a concurrent request never carries them into its own
    transaction."""

    pending: list[dict[str, object]] = field(default_factory=list)

    def __call__(self, row: dict[str, object]) -> None:
        self.pending.append(row)

    def take(self) -> list[dict[str, object]]:
        rows, self.pending = self.pending, []
        return rows


# -- the writer -------------------------------------------------------------------------------


class Recorded(Protocol):
    """What a journal returns for a written line: its ``seq``."""

    @property
    def seq(self) -> int: ...


class Journal(Protocol):
    """What :class:`Recorder` needs of a journal: the kit's writer or the
    client of the journal service."""

    def record(
        self,
        kind: Kind,
        *,
        object_ref: str,
        sub: str,
        reason: str,
        correlation_id: object = None,
    ) -> Recorded: ...


@dataclass(frozen=True)
class Written:
    """The ``seq`` the journal service gave a line."""

    seq: int


@dataclass
class JournalClient:
    """flow-control's side of the journal service (ADR 0182): one line per
    connection over the Unix socket; the answer carries the ``seq`` and the
    ``papaia.audit/1`` rows the kit built, which go to :class:`Rows` as if
    the writer ran here. A service that does not answer, or answers that the
    journal is not writable, is :class:`JournalUnavailableError`: a deletion
    then does not go ahead and a revocation parks its line."""

    path: Path
    rows: Rows
    timeout_s: float = CLIENT_TIMEOUT_S

    def record(
        self,
        kind: Kind,
        *,
        object_ref: str,
        sub: str,
        reason: str,
        correlation_id: object = None,
    ) -> Written:
        request = {
            "kind": kind.value,
            "object_ref": object_ref,
            "sub": sub,
            "reason": reason,
            "correlation_id": correlation_id if isinstance(correlation_id, str) else None,
        }
        answer = self._call(json.dumps(request, separators=(",", ":")).encode() + b"\n")
        for row in answer.get("rows") or []:
            if isinstance(row, dict):
                self.rows(row)
        seq = answer.get("seq")
        if answer.get("ok") is True and isinstance(seq, int) and not isinstance(seq, bool):
            return Written(seq)
        if answer.get("error") == "refused":
            raise ForeignReferenceError("the journal service refused the line")
        raise JournalUnavailableError(f"journal service: {answer.get('error') or 'no answer'}")

    def _call(self, payload: bytes) -> dict[str, Any]:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(self.timeout_s)
                conn.connect(str(self.path))
                conn.sendall(payload)
                conn.shutdown(socket.SHUT_WR)
                data = b""
                while len(data) <= MAX_MESSAGE_BYTES:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
        except OSError as exc:
            raise JournalUnavailableError(
                f"journal service: {exc.strerror or type(exc).__name__}"
            ) from None
        try:
            answer = json.loads(data.split(b"\n", 1)[0])
        except ValueError:
            raise JournalUnavailableError("journal service: no readable answer") from None
        if not isinstance(answer, dict):
            raise JournalUnavailableError("journal service: no readable answer")
        return answer


@dataclass
class Recorder:
    journal: Journal
    rows: Rows

    async def record(
        self,
        con: asyncpg.Connection,
        kind: Kind,
        *,
        object_ref: str,
        sub: str,
        reason: str,
    ) -> int:
        """One line before the deletion commits; its ``seq`` becomes the
        applied seq in the caller's transaction. A journal that cannot be
        written raises, and the caller must not delete."""
        parse_ref(kind, object_ref)
        try:
            entry = self.journal.record(
                kind,
                object_ref=object_ref,
                sub=sub,
                reason=reason,
                correlation_id=platform_audit.current_correlation(),
            )
        finally:
            # Synchronous up to here: the rows are this call's alone; those
            # of a failed line go to no transaction.
            rows = self.rows.take()
        await store_applied(con, entry.seq)
        await platform_audit.forward_rows(con, rows)
        return entry.seq


def from_env(env: Mapping[str, str]) -> Recorder | None:
    """The kit's writer of the journal service and of the action (key, target
    and local copy), else flow-control's client of the journal service
    (``FLOW_ERASURE_SOCKET``); None standalone."""
    values = {name: env.get(name, "").strip() for name in (KEY_ENV, TARGET_ENV, LOCAL_ENV)}
    if not any(values.values()):
        path = env.get(SOCKET_ENV, "").strip()
        if not path:
            return None
        client_rows = Rows()
        return Recorder(JournalClient(Path(path), client_rows), client_rows)
    missing = sorted(name for name, value in values.items() if not value)
    if missing:
        raise ValueError(f"the erasure journal needs {', '.join(missing)} as well")
    mirror = env.get(MIRROR_ENV, "").strip()
    rows = Rows()
    journal = ErasureJournal(
        MODULE,
        key=ErasureKey.from_file(Path(values[KEY_ENV])),
        target_dir=Path(values[TARGET_ENV]),
        local_dir=Path(values[LOCAL_ENV]),
        mirror_dir=Path(mirror) if mirror else None,
        audit=rows,
        writer=platform_audit.writer_name(),
    )
    return Recorder(journal, rows)


_recorder: Recorder | None = None


def active() -> bool:
    """Whether this process writes the journal (in the stack)."""
    return _recorder is not None


def configure(env: Mapping[str, str]) -> Recorder | None:
    """Once per process, like the mode of the audit."""
    global _recorder  # noqa: PLW0603 - the one journal of the process
    _recorder = from_env(env)
    return _recorder


async def record(
    con: asyncpg.Connection, kind: Kind, *, object_ref: str, sub: str, reason: str
) -> int | None:
    """Write through the journal of the process; nothing standalone."""
    if _recorder is None:
        parse_ref(kind, object_ref)
        return None
    return await _recorder.record(con, kind, object_ref=object_ref, sub=sub, reason=reason)


# -- revocations that go ahead without the journal --------------------------------------------


class JournalParkedError(RuntimeError):
    """Lines of revocations wait for the journal: flow-control is not ready."""


_parked = 0


async def record_or_park(
    con: asyncpg.Connection, kind: Kind, *, object_ref: str, sub: str, reason: str
) -> int | None:
    """A revocation of a delegation: its line, or, when the local copy of the
    journal cannot be written, a parked line in the caller's transaction, so
    that the revocation still commits (an emergency stop must end it). Only
    revocations wait; a deletion uses :func:`record` and fails."""
    if kind is not Kind.REVOKE:
        raise ValueError("only a revocation may wait for the journal")
    try:
        return await record(con, kind, object_ref=object_ref, sub=sub, reason=reason)
    except JournalUnavailableError:
        # The parked line names the delegation, never the person (PLT-66-A3);
        # the person is read from the delegation when the line is written.
        await con.execute(
            "INSERT INTO flow_api.erasure_parked (kind, object_ref, reason) VALUES ($1, $2, $3)",
            kind.value,
            object_ref,
            reason,
        )
        log.warning("erasure journal not writable; the revocation's line waits")
        return None


async def flush_parked(pool: asyncpg.Pool) -> int:
    """Write the parked lines in order, each in its own transaction with its
    applied seq; stop at the first that still cannot be written. Returns how
    many still wait (the readiness of flow-control follows it)."""
    global _parked  # noqa: PLW0603 - the readiness of the process
    if _recorder is None:
        _parked = 0
        return 0
    while True:
        async with pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT id, kind, object_ref, reason FROM flow_api.erasure_parked"
                " ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED"
            )
            if row is None:
                break
            sub = await _delegation_sub(con, row["object_ref"])
            if sub is None:
                # The delegation is gone: there is no person to name. A
                # restore revokes every delegation of its restore point anyway.
                log.warning("parked journal line %s names no delegation; dropped", row["id"])
            else:
                try:
                    await _recorder.record(
                        con,
                        Kind(row["kind"]),
                        object_ref=row["object_ref"],
                        sub=sub,
                        reason=row["reason"],
                    )
                except JournalUnavailableError:
                    break
            await con.execute("DELETE FROM flow_api.erasure_parked WHERE id = $1", row["id"])
    _parked = int(await pool.fetchval("SELECT count(*) FROM flow_api.erasure_parked"))
    return _parked


async def _delegation_sub(con: asyncpg.Connection, object_ref: str) -> str | None:
    match = _DELEGATION.fullmatch(object_ref)
    if match is None:
        return None
    sub = await con.fetchval(
        "SELECT sub FROM flow_delegation.delegations WHERE delegation_id = $1",
        uuid.UUID(match.group(1)),
    )
    return None if sub is None else str(sub)


async def parked_probe() -> None:
    """Readiness probe of flow-control: fails while lines wait."""
    if _parked:
        raise JournalParkedError(f"{_parked} journal line(s) wait")
