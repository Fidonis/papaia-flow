"""``flow-doctor --directory``: is the directory filled? (FLO-18, FLO-17; SE-26)

The checkpoint "Verzeichnis gefüllt" of ``flowctl smoke`` in the standalone
delivery: after a pass of the reconciliation the directory holds at least one
active person who is not a check person of the smoke test. An empty
directory fails by name in plain text; a filled one passes. The report holds
counts only, never a name or a token.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from papaia_flow_services import directory_doctor, doctor


def test_an_empty_directory_fails_the_checkpoint_by_name() -> None:
    lines, code = directory_doctor.report(0)
    assert code == directory_doctor.EX_FINDINGS
    (line,) = lines
    assert line.startswith("ERROR directory: ")
    assert "Verzeichnis gefüllt" in line
    assert "keine aktive Person" in line


@pytest.mark.parametrize(("count", "word"), [(1, "1 aktive Person"), (3, "3 aktive Personen")])
def test_a_filled_directory_passes(count: int, word: str) -> None:
    lines, code = directory_doctor.report(count)
    assert code == 0
    assert lines == [f"OK    directory: Verzeichnis gefüllt ({word})"]


def _main(env: Mapping[str, str], count: Any) -> int:
    async def load(dsn: str) -> int:
        assert dsn == env["FLOW_DSN"]
        if isinstance(count, Exception):
            raise count
        return int(count)

    return directory_doctor.main(env, load=load)


def test_main_reads_the_count_once_and_prints_the_report(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _main({"FLOW_DSN": "postgresql://flow_owner@db/flow"}, 2) == 0
    assert capsys.readouterr().out == "OK    directory: Verzeichnis gefüllt (2 aktive Personen)\n"
    assert _main({"FLOW_DSN": "postgresql://flow_owner@db/flow"}, 0) == 1
    assert "keine aktive Person" in capsys.readouterr().out


def test_an_unreadable_database_is_not_checked_and_shows_the_class_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_dsn = "postgresql://flow_owner:pw-of-the-test@db/flow"
    code = _main({"FLOW_DSN": secret_dsn}, OSError(f"cannot reach {secret_dsn}"))
    assert code == directory_doctor.EX_UNCHECKED
    out = capsys.readouterr().out
    assert out == "ERROR directory: not checked (OSError)\n"
    assert _main({}, 1) == directory_doctor.EX_UNCHECKED
    assert capsys.readouterr().out == "ERROR directory: not checked (settings)\n"


def test_check_persons_and_inactive_persons_do_not_count() -> None:
    query = directory_doctor.ACTIVE_PERSONS
    assert "p.active" in query
    assert "flow_directory.check_persons" in query
    assert "NOT EXISTS" in query


def test_flow_doctor_runs_it_by_its_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []

    def once(env: Any = None) -> int:
        calls.append(env)
        return 0

    monkeypatch.setattr(directory_doctor, "main", once)
    assert doctor.main(["--directory"]) == 0
    assert calls == [None]
