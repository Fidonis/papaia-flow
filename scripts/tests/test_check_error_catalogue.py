"""FA-30 acceptance: the CI check finds codes without entries in both languages."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import check_error_catalogue as cec

ROOT = Path(__file__).resolve().parents[2]


def test_repository_catalogue_is_complete() -> None:
    assert cec.check(ROOT) == []
    assert "FLOW-YAML-SYNTAX" in cec.source_codes(ROOT)
    assert {"action.unknown_outcome", "event.stale_lease"} <= cec.contract_codes(ROOT)


def _copy(tmp_path: Path) -> Path:
    for rel in (cec.CATALOGUE, cec.DOCUMENTS):
        shutil.copytree(ROOT / rel, tmp_path / rel)
    src = tmp_path / "packages" / "x" / "src"
    src.mkdir(parents=True)
    (src / "codes.py").write_text('A = "FLOW-API-NOT-FOUND"\n', encoding="utf-8")
    return tmp_path


def test_missing_stale_and_empty_entries_are_reported(tmp_path: Path) -> None:
    root = _copy(tmp_path)
    (root / "packages" / "x" / "src" / "codes.py").write_text(
        'A = "FLOW-API-NOT-FOUND"\nB = "FLOW-NEW-CODE"\n', encoding="utf-8"
    )
    de = root / cec.CATALOGUE / "de.json"
    entries = json.loads(de.read_text(encoding="utf-8"))
    entries["FLOW-API-NOT-FOUND"]["next"] = " "
    de.write_text(json.dumps(entries), encoding="utf-8")
    problems = cec.check(root)
    assert "de: FLOW-NEW-CODE missing" in problems
    assert "en: FLOW-NEW-CODE missing" in problems
    assert "de: FLOW-API-NOT-FOUND has no next" in problems
    assert "en: FLOW-YAML-SYNTAX is stale" in problems
    assert cec.main(["--root", str(root)]) == 1
