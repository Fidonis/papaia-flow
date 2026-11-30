"""Commands of ``flow`` for building and testing (FA-29, ADR 0117).

``flow expression eval`` previews an expression or a template offline, with
the evaluator and the limits of a run. The commands are registered in
:mod:`papaia_flow_services.cli`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from papaia_flow_interpreter import preview
from papaia_flow_interpreter.evaluator import Evaluator

OK, FINDINGS, USAGE = 0, 1, 2


def _context(text: str | None) -> Any:
    """The sample context: JSON, or ``@file`` with JSON."""
    from papaia_flow_services.cli import CliError  # noqa: PLC0415 - mutual use

    if text is None:
        return {}
    try:
        if text.startswith("@"):
            text = Path(text[1:]).read_text(encoding="utf-8")
        return json.loads(text)
    except (OSError, ValueError) as exc:
        raise CliError(USAGE, f"context: not readable JSON: {exc}") from exc


def cmd_expression_eval(args: argparse.Namespace, ctx: Any) -> int:
    from papaia_flow_services.cli import CliError  # noqa: PLC0415 - mutual use

    context = _context(args.context)
    evaluator = Evaluator()
    try:
        answer = preview.evaluate(
            evaluator, expression=args.expression, template=args.template, context=context
        )
    except preview.PreviewRequestError as exc:
        raise CliError(USAGE, f"expression eval: {exc}") from exc
    finally:
        evaluator.close()
    ctx.out.write(json.dumps(answer, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return OK if answer["ok"] else FINDINGS


def register(top: Any) -> None:
    """Add the commands to the parser of ``flow``."""
    ex = top.add_parser("expression", help="expressions of the definition language").add_subparsers(
        dest="action", required=True
    )
    ev = ex.add_parser("eval", help="preview an expression or a template (offline, FA-29)")
    ev.set_defaults(func=cmd_expression_eval)
    ev.add_argument("expression", nargs="?", help="a bare expression")
    ev.add_argument("--template", help="text with ${...} instead of a bare expression")
    ev.add_argument("--context", help="sample context as JSON, or @file")
