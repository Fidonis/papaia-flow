"""FLO-05-A4: every check code has a plain text in German and English."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import check_validation_texts as cvt

ROOT = Path(__file__).resolve().parents[2]


def test_repository_texts_are_complete() -> None:
    assert cvt.check(ROOT) == []
    assert "FLOW-REQUIRED-MISSING" in cvt.codes()


def test_the_release_plan_codes_need_texts_as_well(tmp_path: Path) -> None:
    """The ``FLOW-REL-*`` codes of a plan are shown in the same words (FLO-05-A4)."""
    plan = {code for code in cvt.codes() if code.startswith("FLOW-REL-")}
    assert {"FLOW-REL-UNKNOWN-CAPABILITY", "FLOW-REL-COMPLIANCE-INCOMPLETE"} <= plan
    root = _copy(tmp_path)
    _edit(root, "en", lambda data: data["codes"].pop("FLOW-REL-LINK-IDENTITY"))
    assert cvt.check(root) == ["en: FLOW-REL-LINK-IDENTITY missing"]


def _copy(tmp_path: Path) -> Path:
    for lang in cvt.LANGUAGES:
        target = tmp_path / cvt.TEXTS / f"validation.{lang}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / cvt.TEXTS / f"validation.{lang}.json", target)
    return tmp_path


def _edit(root: Path, lang: str, change: Callable[[dict[str, Any]], None]) -> None:
    path = root / cvt.TEXTS / f"validation.{lang}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_missing_stale_empty_and_foreign_entries_are_reported(tmp_path: Path) -> None:
    root = _copy(tmp_path)

    def de(data: dict[str, Any]) -> None:
        del data["codes"]["FLOW-REF-MISSING"]
        data["codes"]["FLOW-OLD-CODE"] = data["codes"]["FLOW-YAML-TAG"]
        data["codes"]["FLOW-YAML-TAG"] = {**data["codes"]["FLOW-YAML-TAG"], "todo": " "}
        root_entry = data["codes"]["FLOW-YAML-ROOT"]
        data["codes"]["FLOW-YAML-ROOT"] = {**root_entry, "what": "FLOW-YAML-ROOT"}
        data["consequences"]["submit_blocked"] = "Gesperrt."

    def en(data: dict[str, Any]) -> None:
        anchor = data["codes"]["FLOW-YAML-ANCHOR"]
        data["codes"]["FLOW-YAML-ANCHOR"] = {**anchor, "consequence": "own"}

    _edit(root, "de", de)
    _edit(root, "en", en)
    problems = cvt.check(root)
    assert "de: FLOW-REF-MISSING missing" in problems
    assert "de: FLOW-OLD-CODE is stale" in problems
    assert "de: FLOW-YAML-TAG has no todo" in problems
    assert "de: FLOW-YAML-ROOT names a code in its text" in problems
    assert "de: consequence submit_blocked differs from the kit" in problems
    assert "en: FLOW-YAML-ANCHOR has a consequence outside the kit list" in problems
    assert cvt.main(["--root", str(root)]) == 1


def test_a_clean_copy_passes(tmp_path: Path) -> None:
    assert cvt.main(["--root", str(_copy(tmp_path))]) == 0
