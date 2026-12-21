"""The console's catalogue fixture is what flow-api serves (FLO-05-A1)."""

from __future__ import annotations

from pathlib import Path

import catalogue_fixture as cf

from papaia_flow_definition.schema import BUILTIN_STEP_TYPES, BUILTIN_TRIGGER_TYPES

ROOT = Path(__file__).resolve().parents[2]


def test_the_fixture_is_current() -> None:
    assert cf.main(["--root", str(ROOT), "--check"]) == 0


def test_a_stale_fixture_is_reported_and_rewritten(tmp_path: Path) -> None:
    (tmp_path / cf.FIXTURE).parent.mkdir(parents=True)
    (tmp_path / cf.FIXTURE).write_text("{}\n", encoding="utf-8")
    assert cf.main(["--root", str(tmp_path), "--check"]) == 1
    assert cf.main(["--root", str(tmp_path)]) == 0
    assert cf.main(["--root", str(tmp_path), "--check"]) == 0


def test_it_holds_every_builtin_block_and_both_links() -> None:
    kinds = {(e["origin"], e["type"].split("/")[0]) for e in cf.entries()}
    assert ("link", "paperless") in kinds and ("link", "qdrant") in kinds
    builtin = len(BUILTIN_STEP_TYPES) + len(BUILTIN_TRIGGER_TYPES)
    assert sum(1 for e in cf.entries() if e["origin"] == "builtin") == builtin
