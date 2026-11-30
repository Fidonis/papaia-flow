"""FLO-05-A4: the codes the API's check reports from this package are exported.

``POST /workflows/validate`` runs the check of ``flow-definition`` and, with a
registry, the trigger fields of this package (``workflows.validate``). Every
code of that path needs a plain text in German and English, so it belongs to
``VALIDATION_CODES``. The ``FLOW-REL-*`` codes of ``capabilities`` come from
planning a release against an environment (``workflows.plan``), not from the
check of a definition; they are kept out of the list and listed in
``PLAN_CODES``, which the console's texts cover as well. The settings check
of provider and link blocks (``block_settings``) reports only check codes.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import ModuleType

from papaia_flow_definition.codes import PLAN_CODES, VALIDATION_CODES
from papaia_flow_release import block_settings, capabilities, trigger_fields

CODE = re.compile(r'"(FLOW-[A-Z0-9]+(?:-[A-Z0-9]+)+)"')


def _literals(module: ModuleType) -> set[str]:
    return set(CODE.findall(Path(str(module.__file__)).read_text(encoding="utf-8")))


def test_every_code_of_the_trigger_field_check_is_exported() -> None:
    found = _literals(trigger_fields)
    assert found == {"FLOW-TRIGGER-FIELD-UNKNOWN"}
    assert found <= VALIDATION_CODES


def test_the_release_plan_codes_are_not_check_codes() -> None:
    plan = {code for code in _literals(capabilities) if code.startswith("FLOW-REL-")}
    assert plan, "capabilities reports FLOW-REL-* codes"
    assert not plan & VALIDATION_CODES


def test_every_plan_code_of_the_sources_is_listed() -> None:
    """``PLAN_CODES`` is every ``FLOW-REL-*`` code any package reports."""
    packages = Path(str(capabilities.__file__)).resolve().parents[3]
    found: set[str] = set()
    for path in packages.glob("*/src/**/*.py"):
        found |= {
            c for c in CODE.findall(path.read_text(encoding="utf-8")) if c.startswith("FLOW-REL-")
        }
    assert found == PLAN_CODES


def test_the_settings_check_reports_check_codes_only() -> None:
    found = _literals(block_settings)
    assert "FLOW-REQUIRED-MISSING" in found
    assert found <= VALIDATION_CODES
