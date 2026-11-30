"""A schema a definition carries is foreign data: checking a value against
it never reads a file or an address (review of ADR 0115, finding 2, for the
schemas of definitions)."""

from __future__ import annotations

import json
import re
from pathlib import Path

from papaia_flow_definition import closed_schema

PACKAGES = Path(__file__).resolve().parents[2]
# Modules that build a validator from a schema Flow ships itself.
SHIPPED = {
    "flow-contract-core/src/papaia_flow_contract_core/spec.py",
    "flow-contract-core/src/papaia_flow_contract_core/link.py",
    "flow-definition/src/papaia_flow_definition/validator.py",
    "flow-definition/src/papaia_flow_definition/closed_schema.py",
    "flow-release/src/papaia_flow_release/bundle.py",
    "flow-services/src/papaia_flow_services/siem.py",
}


def test_a_value_is_checked_without_reading_what_the_schema_refers_to(tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"enum": ["only-in-the-file"]}), encoding="utf-8")
    schema = {"type": "object", "properties": {"x": {"$ref": outside.as_uri()}}}
    # Read, the file would admit the first value and refuse the second.
    for value in ({"x": "only-in-the-file"}, {"x": "other"}):
        (problem,) = closed_schema.errors(schema, value)
        assert (problem.validator, list(problem.path)) == ("$ref", [])
        assert "outside" in problem.message and "only-in-the-file" not in problem.message
    assert [e.message for e in closed_schema.errors({"$ref": "https://schema.invalid/x"}, 1)]
    # References inside the schema work as before.
    inner = {"$defs": {"n": {"type": "integer"}}, "properties": {"x": {"$ref": "#/$defs/n"}}}
    assert closed_schema.errors(inner, {"x": 1}) == []
    assert [list(e.path) for e in closed_schema.errors(inner, {"x": "a"})] == [["x"]]
    assert closed_schema.valid(inner, {"x": 1}) and not closed_schema.valid(inner, {"x": "a"})


def test_no_module_checks_against_a_foreign_schema_with_an_open_registry() -> None:
    """Every validator outside the modules with shipped schemas comes from
    :mod:`closed_schema`."""
    builds = re.compile(r"Draft\d+Validator\(|validators\.validator_for\(|jsonschema\.validate\(")
    found = {
        str(path.relative_to(PACKAGES))
        for path in PACKAGES.glob("*/src/**/*.py")
        if builds.search(path.read_text(encoding="utf-8"))
    }
    assert found - SHIPPED == set()
