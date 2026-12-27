"""FLO-05-A4: the check exports the full list of its codes."""

from __future__ import annotations

import re
from pathlib import Path

from papaia_flow_definition import codes

SOURCES = Path(codes.__file__).resolve().parent
CODE = re.compile(r'"(FLOW-[A-Z0-9]+(?:-[A-Z0-9]+)+)"')


def _literals() -> set[str]:
    found: set[str] = set()
    for path in sorted(SOURCES.glob("**/*.py")):
        if path.name != "codes.py":
            found.update(CODE.findall(path.read_text(encoding="utf-8")))
    return found


def test_every_code_of_the_check_is_exported() -> None:
    assert _literals() <= codes.VALIDATION_CODES


def test_the_export_names_no_code_the_check_does_not_report() -> None:
    assert _literals() | codes.EDITOR_CODES | codes.API_CODES == codes.VALIDATION_CODES


def test_the_codes_of_other_packages_are_not_reported_here() -> None:
    assert not codes.API_CODES & (_literals() | codes.EDITOR_CODES)


def test_the_editor_codes_of_the_fixed_texts_are_part_of_it() -> None:
    assert {
        "FLOW-REQUIRED-MISSING",
        "FLOW-REF-MISSING",
        "FLOW-TRIGGER-MISSING",
        "FLOW-CONNECTION-MISSING",
    } == codes.EDITOR_CODES
    assert all(isinstance(code, str) for code in sorted(codes.VALIDATION_CODES))
