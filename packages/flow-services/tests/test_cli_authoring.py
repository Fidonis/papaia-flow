"""``flow expression eval``: the preview of an expression offline (FA-29, ADR 0117)."""

from __future__ import annotations

import io
import json
from pathlib import Path

from papaia_flow_services import cli

CONTEXT = {"steps": {"a": {"output": {"total": 1250.5}}}}


def flow(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    status = cli.main(list(argv), out=out, err=err)
    return status, out.getvalue(), err.getvalue()


def test_an_expression_is_evaluated_against_a_context(tmp_path: Path) -> None:
    status, out, _ = flow(
        "expression", "eval", "steps.a.output.total", "--context", json.dumps(CONTEXT)
    )
    assert (status, json.loads(out)) == (0, {"ok": True, "type": "double", "value": 1250.5})
    path = tmp_path / "context.json"
    path.write_text(json.dumps(CONTEXT), encoding="utf-8")
    template = "Total ${steps.a.output.total} $${x}"
    status, out, _ = flow("expression", "eval", "--template", template, "--context", f"@{path}")
    assert (status, json.loads(out)["value"]) == (0, "Total 1250.5 ${x}")


def test_an_error_has_its_position_and_the_exit_code_of_a_finding() -> None:
    status, out, _ = flow("expression", "eval", "steps.a +")
    error = json.loads(out)["error"]
    assert status == 1
    assert (error["code"], error["line"]) == ("FLOW-EXPR-SYNTAX", 1)


def test_a_request_outside_the_contract_is_a_usage_error() -> None:
    assert flow("expression", "eval", "1", "--context", '{"run": 1}')[0] == 2
    assert flow("expression", "eval", "1", "--context", "{")[0] == 2
    assert flow("expression", "eval")[0] == 2
    assert flow("expression", "eval", "1", "--template", "x")[0] == 2
