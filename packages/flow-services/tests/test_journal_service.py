"""The journal service and flow-control's client of it (RE-06, PLT-66; ADR 0182).

A line goes from the client over the Unix socket into a journal folder laid
out as the core lays it out (the file ``papaia-flow.jsonl`` the core creates
in an otherwise empty folder), with the rows of the kit back to the client.
No database: the caller's transaction is a recorder of statements.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from papaia_kit.erasure import JournalUnavailableError, Kind

from papaia_flow_services import erasure_journal, journal_service, platform_audit
from papaia_flow_services.erasure_journal import ForeignReferenceError

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
KEY = "ab" * 32
# A Unix socket's path has room for 107 bytes (sun_path). Under a runner's
# TMPDIR, pytest's tmp_path and a file name go past that, so the sockets of
# these tests live in a private folder (mkdtemp) right under /tmp.
SOCKET_ROOT = "/tmp"  # noqa: S108
SOCKET_PATH_MAX = 107


class Con:
    """Records what the writer stores in the caller's transaction."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> str:
        self.calls.append((query, args))
        return "INSERT 0 1"


def _writer_env(tmp_path: Path) -> dict[str, str]:
    key = tmp_path / "erasure-hmac"
    key.write_text(KEY + "\n", encoding="ascii")
    key.chmod(0o600)
    target = tmp_path / "target"
    target.mkdir()
    # The core creates the module's file, empty and for its account alone.
    journal = target / "papaia-flow.jsonl"
    journal.touch()
    journal.chmod(0o600)
    (tmp_path / "local").mkdir()
    return {
        erasure_journal.KEY_ENV: str(key),
        erasure_journal.TARGET_ENV: str(target),
        erasure_journal.LOCAL_ENV: str(tmp_path / "local"),
    }


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """A private folder for sockets whose paths stay short, whatever TMPDIR is."""
    path = Path(tempfile.mkdtemp(prefix="flow-journal-", dir=SOCKET_ROOT))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def _service(sock_dir: Path, tmp_path: Path, env: dict[str, str] | None = None) -> Iterator[Path]:
    """The journal service on a socket of its own, its loop in a thread.

    The service starts in the test's own thread, so a failing start fails the
    test where it happens; the loop is closed on every way out, so neither its
    sockets nor the loop outlive the test.
    """
    recorder = erasure_journal.from_env(env or _writer_env(tmp_path))
    assert recorder is not None
    sock = sock_dir / "journal.sock"
    assert len(os.fsencode(sock)) <= SOCKET_PATH_MAX
    service = journal_service.Service(recorder, sock)
    loop = asyncio.new_event_loop()
    try:
        server = loop.run_until_complete(service.start())
    except BaseException:
        loop.close()
        raise
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        yield sock
    finally:

        async def stop() -> None:
            server.close()
            await server.wait_closed()

        try:
            asyncio.run_coroutine_threadsafe(stop(), loop).result(10)
        finally:
            loop.call_soon_threadsafe(loop.stop)
            thread.join(10)
            loop.close()


def _client(sock: Path) -> erasure_journal.Recorder:
    recorder = erasure_journal.from_env({erasure_journal.SOCKET_ENV: str(sock)})
    assert recorder is not None
    assert isinstance(recorder.journal, erasure_journal.JournalClient)
    return recorder


def _lines(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def test_the_journal_is_named_after_the_add_on() -> None:
    assert erasure_journal.MODULE == "papaia-flow"


def test_a_line_of_flow_control_lands_in_the_file_the_core_binds(
    sock_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    con = Con()
    forwarded: list[dict[str, object]] = []

    async def keep(_con: object, rows: list[dict[str, object]]) -> None:
        forwarded.extend(rows)

    monkeypatch.setattr(platform_audit, "forward_rows", keep)
    with _service(sock_dir, tmp_path) as sock:
        recorder = _client(sock)
        seq = asyncio.run(
            recorder.record(con, Kind.ERASE, object_ref="run:7", sub=ANNA, reason="art17")
        )
        second = asyncio.run(
            recorder.record(con, Kind.ERASE_SUBJECT, object_ref="person", sub=ANNA, reason="art17")
        )
    assert (seq, second) == (1, 2)
    lines = _lines(tmp_path)
    assert [line["seq"] for line in lines] == [1, 2]
    assert {line["module"] for line in lines} == {"papaia-flow"}
    assert lines[0]["object_ref"] == "run:7"
    # The person only as the HMAC of the installation key, never the subject.
    assert ANNA not in (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8")
    # The applied seq and the rows of the kit go to the caller's transaction.
    stored = [args for query, args in con.calls if "erasure_applied" in query]
    assert stored == [("papaia-flow", 1), ("papaia-flow", 2)]
    assert [row["event"] for row in forwarded] == ["erasure_journaled"] * 2
    # The file keeps the owner and the mode the core gave it.
    mode = stat.S_IMODE((tmp_path / "target" / "papaia-flow.jsonl").stat().st_mode)
    assert mode == 0o600


def test_the_rows_of_a_line_name_neither_person_nor_object(sock_dir: Path, tmp_path: Path) -> None:
    with _service(sock_dir, tmp_path) as sock:
        client = erasure_journal.JournalClient(sock, erasure_journal.Rows())
        written = client.record(Kind.ERASE, object_ref="run:9", sub=ANNA, reason="art17")
        rows = client.rows.take()
    assert written.seq == 1
    (row,) = rows
    assert row["event"] == "erasure_journaled"
    assert ANNA not in json.dumps(row)
    assert "run:9" not in json.dumps(row)


def test_a_line_that_is_no_line_of_flow_is_refused(sock_dir: Path, tmp_path: Path) -> None:
    with _service(sock_dir, tmp_path) as sock:
        client = erasure_journal.JournalClient(sock, erasure_journal.Rows())
        with pytest.raises(ForeignReferenceError):
            client.record(Kind.ERASE, object_ref="workflow:1", sub=ANNA, reason="art17")
        with pytest.raises(ForeignReferenceError):
            client.record(Kind.REVOKE, object_ref="run:1", sub=ANNA, reason="art17")
    assert (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize(
    "request_line",
    [
        b"not json\n",
        b"[]\n",
        b'{"kind": "erase", "object_ref": "run:1", "sub": "x", "reason": "art17", "x": 1}\n',
        b'{"kind": "erase", "object_ref": "run:1", "sub": 1, "reason": "art17"}\n',
        b'{"kind": "nope", "object_ref": "run:1", "sub": "x", "reason": "art17"}\n',
        b'{"kind": "erase", "object_ref": "run:1", "sub": "x", "reason": "free text here"}\n',
    ],
)
def test_the_service_refuses_what_is_not_a_request(tmp_path: Path, request_line: bytes) -> None:
    recorder = erasure_journal.from_env(_writer_env(tmp_path))
    assert recorder is not None
    answer = journal_service.handle(recorder, request_line)
    assert answer["ok"] is False
    assert answer["error"] == "refused"
    assert (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8") == ""


def test_an_unwritable_local_copy_is_unavailable_and_nothing_is_deleted(
    sock_dir: Path, tmp_path: Path
) -> None:
    env = _writer_env(tmp_path)
    env[erasure_journal.LOCAL_ENV] = str(tmp_path / "gone")
    with _service(sock_dir, tmp_path, env) as sock:
        recorder = _client(sock)
        with pytest.raises(JournalUnavailableError):
            asyncio.run(
                recorder.record(Con(), Kind.ERASE, object_ref="run:1", sub=ANNA, reason="art17")
            )


def test_a_service_that_does_not_answer_is_unavailable(sock_dir: Path) -> None:
    recorder = _client(sock_dir / "no-service.sock")
    with pytest.raises(JournalUnavailableError):
        asyncio.run(
            recorder.record(Con(), Kind.ERASE, object_ref="run:1", sub=ANNA, reason="art17")
        )


def test_a_revocation_parks_its_line_while_the_service_does_not_answer(sock_dir: Path) -> None:
    con = Con()
    erasure_journal._recorder = _client(sock_dir / "no-service.sock")  # noqa: SLF001
    try:
        seq = asyncio.run(
            erasure_journal.record_or_park(
                con,
                Kind.REVOKE,
                object_ref="delegation:7d9f2c1a-3b4e-4f5a-8b6c-9d0e1f2a3b4c",
                sub=ANNA,
                reason="revoked_by_person",
            )
        )
    finally:
        erasure_journal._recorder = None  # noqa: SLF001
    assert seq is None
    ((query, args),) = con.calls
    assert "erasure_parked" in query
    assert ANNA not in json.dumps(args)


def test_the_target_away_keeps_the_line_in_the_local_copy_and_delivers_it_later(
    tmp_path: Path,
) -> None:
    env = _writer_env(tmp_path)
    target = tmp_path / "target"
    away = tmp_path / "away"
    target.rename(away)
    recorder = erasure_journal.from_env(env)
    assert recorder is not None
    answer = journal_service.handle(
        recorder,
        json.dumps(
            {"kind": "erase", "object_ref": "run:3", "sub": ANNA, "reason": "art17"}
        ).encode(),
    )
    assert answer["ok"] is True
    away.rename(target)
    service = journal_service.Service(recorder, tmp_path / "unused.sock")
    asyncio.run(service.flush_pending())
    assert [line["object_ref"] for line in _lines(tmp_path)] == ["run:3"]


def test_the_socket_is_open_to_the_group_only(sock_dir: Path, tmp_path: Path) -> None:
    with _service(sock_dir, tmp_path) as sock:
        mode = stat.S_IMODE(os.stat(sock).st_mode)
        assert stat.S_ISSOCK(os.stat(sock).st_mode)
    assert mode == journal_service.SOCKET_MODE == 0o660


def test_the_writer_follows_the_environment(tmp_path: Path) -> None:
    assert erasure_journal.from_env({}) is None
    client = erasure_journal.from_env({erasure_journal.SOCKET_ENV: "/run/flow-journal/s"})
    assert client is not None
    assert isinstance(client.journal, erasure_journal.JournalClient)
    assert client.journal.rows is client.rows
    # The journal service and the replay name key, target and local copy;
    # they write the journal themselves, whatever the socket says.
    env = _writer_env(tmp_path) | {erasure_journal.SOCKET_ENV: "/run/flow-journal/s"}
    writer = erasure_journal.from_env(env)
    assert writer is not None
    assert not isinstance(writer.journal, erasure_journal.JournalClient)
