"""Flow's erasure journal and the module actions of a restore, without a
database (FL-43; RE-06, RE-65; PLT-66-A3; ADR 0160).

The database side (SA-11 in the wording of Ä-22) is in
``test_stack_restore_db.py``.
"""

from __future__ import annotations

import asyncio
import json
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest
from papaia_kit.audit import validate_event
from papaia_kit.erasure import ErasureKey, Kind

from papaia_flow_services import erasure_journal, platform_audit, stack_restore
from papaia_flow_services.erasure_journal import ForeignReferenceError
from papaia_flow_services.run_delegation import Sealer

ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
KEY = "ab" * 32
CID = "0b6f5c1e-7a2d-4c3b-9e8f-1a2b3c4d5e6f"


class Con:
    """Records what the writer stores in the caller's transaction."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, query: str, *args: Any) -> str:
        self.calls.append((query, args))
        return "INSERT 0 1"


def _env(tmp_path: Path) -> dict[str, str]:
    key = tmp_path / "erasure-hmac"
    key.write_text(KEY + "\n", encoding="ascii")
    key.chmod(0o600)
    (tmp_path / "target").mkdir()
    (tmp_path / "local").mkdir()
    return {
        erasure_journal.KEY_ENV: str(key),
        erasure_journal.TARGET_ENV: str(tmp_path / "target"),
        erasure_journal.LOCAL_ENV: str(tmp_path / "local"),
    }


def _lines(tmp_path: Path) -> list[dict[str, Any]]:
    text = (tmp_path / "target" / "papaia-flow.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


@pytest.mark.parametrize(
    ("kind", "ref", "parsed"),
    [
        (Kind.ERASE, "run:42", ("run", "42")),
        (
            Kind.REVOKE,
            "delegation:7d9f2c1a-3b4e-4f5a-8b6c-9d0e1f2a3b4c",
            ("delegation", "7d9f2c1a-3b4e-4f5a-8b6c-9d0e1f2a3b4c"),
        ),
        (Kind.ERASE_SUBJECT, "notifications", ("notifications", "")),
        (Kind.ERASE_SUBJECT, "person", ("person", "")),
    ],
)
def test_flow_writes_four_kinds_of_references(
    kind: Kind, ref: str, parsed: tuple[str, str]
) -> None:
    assert erasure_journal.parse_ref(kind, ref) == parsed


@pytest.mark.parametrize(
    ("kind", "ref"),
    [
        (Kind.ERASE, "run:0"),
        (Kind.ERASE, "run:4 2"),
        (Kind.ERASE, "form:1"),
        (Kind.REVOKE, "run:42"),
        (Kind.ERASE, "person"),
        (Kind.DELIVERY, "notifications"),
        (Kind.REVOKE, "delegation:not-a-uuid"),
        (Kind.ERASE_SUBJECT, "anna@example.org"),
    ],
)
def test_a_foreign_reference_is_refused(kind: Kind, ref: str) -> None:
    with pytest.raises(ForeignReferenceError):
        erasure_journal.parse_ref(kind, ref)


@pytest.mark.parametrize("bad", [0, -1, True])
def test_a_run_reference_needs_a_positive_id(bad: int) -> None:
    with pytest.raises(ForeignReferenceError):
        erasure_journal.run_ref(bad)


def test_the_journal_is_off_standalone_and_complete_in_the_stack(tmp_path: Path) -> None:
    assert erasure_journal.from_env({}) is None
    env = _env(tmp_path)
    for name in env:
        partial = {k: v for k, v in env.items() if k != name}
        with pytest.raises(ValueError, match=name):
            erasure_journal.from_env(partial)
    assert erasure_journal.from_env(env) is not None


def test_a_line_names_the_object_and_the_hmac_never_the_person(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = erasure_journal.from_env(_env(tmp_path))
    assert recorder is not None
    con = Con()
    rows: list[dict[str, object]] = []

    async def keep(_con: Any, found: Any) -> None:
        rows.extend(found)

    async def body() -> int:
        with platform_audit.request(correlation_id=CID):
            return await recorder.record(
                con,
                Kind.ERASE,
                object_ref="run:42",
                sub=ANNA,
                reason="art17",
            )

    monkeypatch.setattr(platform_audit, "forward_rows", keep)
    seq = asyncio.run(body())
    (line,) = _lines(tmp_path)
    assert seq == line["seq"] == 1
    assert line["object_ref"] == "run:42"
    assert line["subject_ref"] == ErasureKey(bytes.fromhex(KEY)).subject_ref(ANNA)
    assert ANNA not in json.dumps(line)
    # The applied seq rises in the caller's transaction.
    ((query, args),) = con.calls
    assert "flow_api.erasure_applied" in query
    assert args == ("papaia-flow", 1)
    # One audit row of the kit, with the correlation id and without the person.
    (row,) = rows
    assert row["event"] == "erasure_journaled"
    assert row["correlation_id"] == CID
    assert ANNA not in json.dumps(row)
    validate_event({**row, "source_seq": 1})


class SlowCon(Con):
    """A transaction whose write yields, so another request runs meanwhile."""

    async def execute(self, query: str, *args: Any) -> str:
        await asyncio.sleep(0)
        return await super().execute(query, *args)


def test_each_call_writes_its_own_audit_row_in_its_own_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sink is one per process: two deletions at the same time must not
    move a row into the other's transaction, where a rollback would lose it."""
    recorder = erasure_journal.from_env(_env(tmp_path))
    assert recorder is not None
    first, second = SlowCon(), SlowCon()
    forwarded: dict[int, list[object]] = {id(first): [], id(second): []}

    async def keep(con: Any, found: Any) -> None:
        forwarded[id(con)].extend(found)

    async def body() -> None:
        await asyncio.gather(
            recorder.record(first, Kind.ERASE, object_ref="run:1", sub=ANNA, reason="art17"),
            recorder.record(second, Kind.ERASE, object_ref="run:2", sub=ANNA, reason="art17"),
        )

    monkeypatch.setattr(platform_audit, "forward_rows", keep)
    asyncio.run(body())
    assert [len(rows) for rows in forwarded.values()] == [1, 1]
    assert recorder.rows.pending == []


def test_rows_of_a_failed_line_go_to_no_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = erasure_journal.from_env(_env(tmp_path))
    assert recorder is not None

    def broken(*_a: Any, **_kw: Any) -> Any:
        recorder.rows({"event": "erasure_journaled", "object_ref": "left over"})
        raise OSError("target not writable")

    monkeypatch.setattr(recorder.journal, "record", broken)
    with pytest.raises(OSError, match="target"):
        asyncio.run(
            recorder.record(Con(), Kind.ERASE, object_ref="run:1", sub=ANNA, reason="art17")
        )
    assert recorder.rows.pending == []


def test_a_foreign_reference_writes_no_line(tmp_path: Path) -> None:
    recorder = erasure_journal.from_env(_env(tmp_path))
    assert recorder is not None

    async def body() -> None:
        await recorder.record(
            Con(),
            Kind.ERASE,
            object_ref="mail:anna",
            sub=ANNA,
            reason="art17",
        )

    with pytest.raises(ForeignReferenceError):
        asyncio.run(body())
    assert not (tmp_path / "target" / "papaia-flow.jsonl").exists()


@pytest.mark.parametrize("value", ["", "lifecycle", "RESTORE", "restore "])
def test_only_the_restores_of_the_core_start_the_actions(value: str) -> None:
    env = {stack_restore.TRIGGER_ENV: value}
    if value.strip() == "restore":
        assert stack_restore.trigger_of(env).value == "restore"
        return
    with pytest.raises(stack_restore.ActionError) as caught:
        stack_restore.trigger_of(env)
    assert caught.value.code == "trigger"
    for other in ("rollback", "recover-snapshot"):
        assert stack_restore.trigger_of({stack_restore.TRIGGER_ENV: other}).value == other


def test_post_restore_replaces_the_delegation_key(tmp_path: Path) -> None:
    path = tmp_path / "delegation.key"
    old = Sealer(b"o" * 32)
    path.write_bytes(old.key)
    key_id = stack_restore.new_delegation_key(path)
    new = Sealer.from_file(path)
    assert new.key_id == key_id != old.key_id
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["delegation.key"]
    # A second run makes yet another key; nothing seals with an old one.
    assert stack_restore.new_delegation_key(path) != key_id


@pytest.mark.parametrize("action", ["restore.erasure_replayed", "restore.post_restore_applied"])
def test_the_rows_of_the_actions_are_rows_of_the_platform(action: str) -> None:
    with platform_audit.request(correlation_id=CID):
        row = platform_audit.submission(
            action,
            object_kind="installation",
            object_id="flow",
            actor=stack_restore.ACTOR,
            writer="flow/lifecycle",
        )
    assert row["event"] == platform_audit.EVENTS[action]
    assert row["correlation_id"] == CID
    assert row["identity_kind"] == "service"
    validate_event({**row, "source_seq": 1})


def test_the_row_of_a_copy_set_aside_names_the_file() -> None:
    name = "papaia-flow.jsonl.set-aside-20261216T120000Z"
    with platform_audit.request(correlation_id=CID):
        row = platform_audit.submission(
            "restore.journal_set_aside",
            object_kind="erasure_journal",
            object_id=name,
            actor=stack_restore.ACTOR,
            writer="papaia-flow/lifecycle",
        )
    assert (row["event"], row["operation"]) == ("operation", "restore.journal_set_aside")
    assert row["object_ref"] == {"type": "erasure_journal", "id": name}
    assert (row["effect"], row["result"]) == ("write", "allowed")
    validate_event({**row, "source_seq": 1})


def test_a_delegation_reference_is_its_id() -> None:
    ident = uuid.uuid4()
    assert erasure_journal.delegation_ref(ident) == f"delegation:{ident}"


def test_only_a_revocation_may_be_parked() -> None:
    async def body() -> None:
        await erasure_journal.record_or_park(
            Con(), Kind.ERASE, object_ref="run:1", sub=ANNA, reason="art17"
        )

    with pytest.raises(ValueError, match="revocation"):
        asyncio.run(body())
