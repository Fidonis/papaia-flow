"""The local copy as the only erasure journal, without a database (RE-06,
PLT-66; ADR 0160, addendum). The replay on it is in
``test_stack_restore_db.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from papaia_kit.erasure import (
    ErasureJournal,
    ErasureKey,
    JournalEntry,
    Kind,
    ReplayTrigger,
    replay,
)

from papaia_flow_services import erasure_copy, erasure_journal, stack_restore
from papaia_flow_services.erasure_copy import CopyState, LocalCopy

KEY = ErasureKey(b"k" * 32)
SUB = "5f0c1e2a-1111-4222-8333-944455556666"


def _journal(local: Path, target: Path | None = None) -> ErasureJournal:
    return ErasureJournal(
        erasure_journal.MODULE,
        key=KEY,
        target_dir=target or local / "no-target",
        local_dir=local,
        audit=lambda _row: None,
        writer="papaia-flow",
    )


def _record(journal: ErasureJournal, *runs: int) -> None:
    for run in runs:
        journal.record(Kind.ERASE, object_ref=f"run:{run}", sub=SUB, reason="art17")


def _look(local: Path, applied: int) -> tuple[CopyState, list[JournalEntry]]:
    """What a replay after ``applied`` sees: the state and the lines to apply."""
    entries = _journal(local).entries().entries
    pending: list[JournalEntry] = []
    replay(entries, applied_seq=applied, handler=pending.append, trigger=ReplayTrigger.RESTORE)
    return LocalCopy(local).state(entries, pending, applied), pending


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, False),
        ({"PAPAIA_ERASURE_TARGET": ""}, False),
        ({"PAPAIA_ERASURE_TARGET": "none"}, True),
    ],
)
def test_only_none_says_that_there_is_no_target(env: dict[str, str], expected: bool) -> None:
    assert erasure_copy.no_target(env) is expected


def test_another_value_is_refused() -> None:
    env = {"PAPAIA_ERASURE_TARGET": "off", erasure_journal.LOCAL_ENV: "/x"}
    with pytest.raises(stack_restore.ActionError) as caught:
        stack_restore.local_copy_of(env)
    assert caught.value.code == "target"


def test_a_copy_that_goes_on_after_the_restore_point_is_complete(tmp_path: Path) -> None:
    _record(_journal(tmp_path), 1, 2, 3)
    state, pending = _look(tmp_path, 1)
    assert state is CopyState.COMPLETE
    assert [e.object_ref for e in pending] == ["run:2", "run:3"]


def test_an_installation_without_a_deletion_is_told_from_a_new_volume(tmp_path: Path) -> None:
    assert _look(tmp_path, 0)[0] is CopyState.MISSING
    LocalCopy(tmp_path).start()
    assert _look(tmp_path, 0)[0] is CopyState.COMPLETE
    # The restore point knows deletions, the volume none: it is another volume.
    assert _look(tmp_path, 4)[0] is CopyState.MISSING


@pytest.mark.parametrize(("held", "state"), [(0, CopyState.MISSING), (2, CopyState.BEHIND)])
def test_the_numbering_goes_on_after_the_restore_point(
    tmp_path: Path, held: int, state: CopyState
) -> None:
    """Without it the next deletions would get numbers a later replay skips."""
    _record(_journal(tmp_path), *range(1, held + 1))
    copy = LocalCopy(tmp_path)
    assert _look(tmp_path, 5)[0] is state
    copy.fill(state, KEY, held, 5)
    # A run that stopped here reports the same again.
    assert _look(tmp_path, 5)[0] is state
    copy.settled()
    assert _look(tmp_path, 5) == (CopyState.COMPLETE, [])

    _record(_journal(tmp_path), 77)
    later, pending = _look(tmp_path, 5)
    assert later is CopyState.COMPLETE
    assert [(e.seq, e.object_ref) for e in pending] == [(6, "run:77")]
    # An older restore point needs lines that are lost: told, not a gap.
    older, pending = _look(tmp_path, 3)
    assert older is CopyState.BEHIND
    assert [erasure_copy.is_filler(e) for e in pending] == [True, True, False]


def test_a_target_that_is_set_up_later_takes_the_filled_copy(tmp_path: Path) -> None:
    local, target = tmp_path / "local", tmp_path / "target"
    local.mkdir()
    target.mkdir()
    LocalCopy(local).fill(CopyState.MISSING, KEY, 0, 3)
    _record(_journal(local), 8)
    journal = _journal(local, target)
    _record(journal, 9)
    read = journal.entries()
    assert not read.provisional
    assert [(e.seq, e.provisional_seq) for e in read.entries] == [(n, None) for n in range(1, 6)]


def test_a_damaged_copy_is_set_aside_and_nothing_is_deleted(tmp_path: Path) -> None:
    _record(_journal(tmp_path), 1, 2)
    copy = LocalCopy(tmp_path)
    copy.start()
    damaged = b"{broken}\n" + copy.journal.read_bytes()
    copy.journal.write_bytes(damaged)
    name = copy.aside_name()
    assert name is not None
    copy.set_aside(KEY, 2, name)
    assert (tmp_path / name).read_bytes() == damaged
    assert _look(tmp_path, 2)[0] is CopyState.MISSING
    copy.settled()
    _record(_journal(tmp_path), 3)
    assert _look(tmp_path, 2)[1][0].seq == 3  # noqa: PLR2004


def test_without_a_copy_there_is_nothing_to_set_aside(tmp_path: Path) -> None:
    assert LocalCopy(tmp_path).aside_name() is None
    assert list(tmp_path.iterdir()) == []
