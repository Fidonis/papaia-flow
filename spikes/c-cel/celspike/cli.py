"""CLI entry point: ``python -m celspike.cli validate FILE`` (stand-in for
``flow workflow validate``). Prints the same JSON as the HTTP endpoint."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from celspike.validator import validate_text


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "validate":  # noqa: PLR2004
        print("usage: python -m celspike.cli validate FILE", file=sys.stderr)
        return 2
    result = validate_text(Path(args[1]).read_text(encoding="utf-8"))
    sys.stdout.write(json.dumps(result, sort_keys=True) + "\n")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
