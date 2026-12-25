"""The journal service of the add-on: the one process that writes Flow's
erasure journal (RE-06, PLT-66; ADR 0160, ADR 0182).

The core binds the journal file ``papaia-flow.jsonl`` only into the writer
services of an add-on, the service of the reserved action ``erasure-replay``
among them, and only an account that owns the core's configuration can
write it. flow-lifecycle is that service: besides the actions of a restore
it runs as ``flow-lifecycle journal``, holds the installation key, the local
copy (volume ``papaia-erasure``) and the journal file, and writes the lines
flow-control hands it.

The way in is a Unix socket in the volume ``flow-journal``, which only
flow-lifecycle and flow-control mount; the socket is writable for the group
of flow-control only. One connection carries one request and one answer,
each a line of JSON:

* request: ``kind``, ``object_ref``, ``sub``, ``reason`` and, optionally,
  ``correlation_id`` (the arguments of :meth:`ErasureJournal.record`);
* answer: ``ok``, ``seq`` of the written line, ``rows`` (the
  ``papaia.audit/1`` rows the kit built, which flow-control forwards in the
  transaction of the deletion) or ``error``: ``refused`` (not a line of
  Flow, or arguments the kit refuses) or ``unavailable`` (the local copy is
  not writable; the deletion must not go ahead).

Requests are written one after the other, so the rows of an answer are those
of its line. While the backup target is away, the kit keeps the lines in the
local copy; the service delivers them every :data:`FLUSH_EVERY_S` seconds and
with the next line, and ``erasure-replay`` delivers them first as well.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
from typing import Any

from papaia_kit.erasure import JournalError, Kind

from papaia_flow_services import erasure_copy, erasure_journal

log = logging.getLogger("papaia.flow.journal")

SOCKET_MODE = 0o660
FLUSH_EVERY_S = 300.0
_FIELDS = frozenset({"kind", "object_ref", "sub", "reason", "correlation_id"})


REFUSED: dict[str, Any] = {"ok": False, "error": "refused", "rows": []}


def _request(raw: bytes) -> tuple[Kind, dict[str, str], str | None] | None:
    """Kind, text fields and correlation id of a request line; None if it is none."""
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(body, dict) or not set(body) <= _FIELDS:
        return None
    text = {name: body.get(name) for name in ("kind", "object_ref", "sub", "reason")}
    correlation = body.get("correlation_id")
    if not all(isinstance(v, str) for v in text.values()):
        return None
    if correlation is not None and not isinstance(correlation, str):
        return None
    fields = {name: str(value) for name, value in text.items()}
    try:
        kind = Kind(fields["kind"])
        erasure_journal.parse_ref(kind, fields["object_ref"])
    except ValueError:
        return None
    return kind, fields, correlation


def handle(recorder: erasure_journal.Recorder, raw: bytes) -> dict[str, Any]:
    """The answer to one request line; never raises and never names a value."""
    request = _request(raw)
    if request is None:
        return dict(REFUSED)
    kind, fields, correlation = request
    try:
        entry = recorder.journal.record(
            kind,
            object_ref=fields["object_ref"],
            sub=fields["sub"],
            reason=fields["reason"],
            correlation_id=correlation,
        )
    except JournalError:
        log.warning("erasure journal not writable")
        return {"ok": False, "error": "unavailable", "rows": recorder.rows.take()}
    except ValueError:
        return {**REFUSED, "rows": recorder.rows.take()}
    return {"ok": True, "seq": entry.seq, "rows": recorder.rows.take()}


class Service:
    """The socket server around one :class:`~erasure_journal.Recorder` with the
    kit's writer."""

    def __init__(self, recorder: erasure_journal.Recorder, path: Path) -> None:
        self.recorder = recorder
        self.path = path
        self._lock = asyncio.Lock()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await reader.readline()
            if not line or len(line) > erasure_journal.MAX_MESSAGE_BYTES:
                answer: dict[str, Any] = {"ok": False, "error": "refused", "rows": []}
            else:
                async with self._lock:
                    answer = await asyncio.to_thread(handle, self.recorder, line)
            writer.write(json.dumps(answer, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
        except (ValueError, ConnectionError):
            # A line beyond the limit of the reader, or a caller that left.
            pass
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()

    async def flush_pending(self) -> None:
        """Deliver lines the target did not get while it was away."""
        journal = self.recorder.journal
        status = getattr(journal, "status", None)
        flush = getattr(journal, "flush", None)
        if status is None or flush is None:
            return
        async with self._lock:
            try:
                if (await asyncio.to_thread(status)).target_pending:
                    await asyncio.to_thread(flush)
            except JournalError:
                log.warning("erasure journal: lines wait for the backup target")

    async def start(self) -> asyncio.AbstractServer:
        with contextlib.suppress(FileNotFoundError):
            self.path.unlink()
        # The socket is never open to others, not even between bind and chmod.
        old = os.umask(0o117)
        try:
            server = await asyncio.start_unix_server(
                self._answer, path=str(self.path), limit=erasure_journal.MAX_MESSAGE_BYTES
            )
        finally:
            os.umask(old)
        os.chmod(self.path, SOCKET_MODE)
        return server

    async def run(self, flush_every_s: float = FLUSH_EVERY_S) -> None:
        server = await self.start()
        log.info("journal service listens")
        async with server:
            while True:
                await self.flush_pending()
                await asyncio.sleep(flush_every_s)


async def serve(env: dict[str, str]) -> None:  # pragma: no cover - the process
    recorder = erasure_journal.from_env(env)
    path = env.get(erasure_journal.SOCKET_ENV, "").strip()
    if recorder is None or isinstance(recorder.journal, erasure_journal.JournalClient) or not path:
        raise SystemExit(
            "the journal service needs FLOW_ERASURE_KEY_FILE, FLOW_ERASURE_TARGET_DIR,"
            " FLOW_ERASURE_LOCAL_DIR and FLOW_ERASURE_SOCKET"
        )
    erasure_copy.LocalCopy(Path(env[erasure_journal.LOCAL_ENV].strip())).start()
    await Service(recorder, Path(path)).run()
