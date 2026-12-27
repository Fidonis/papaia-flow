"""The shipped templates as the console's editor tests read them (FL-04).

``apps/console/test/fixtures/templates.json`` holds the definition of every
template of ``papaia_flow_definition.templates`` by its directory, as JSON.
The editor's test of ends and reachability runs over each of them; this
script writes the file and ``--check`` fails when it is stale, so the test
always sees the templates that ship.

    uv run --locked python scripts/template_fixture.py [--check]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.templates import templates

FIXTURE = Path("apps/console/test/fixtures/templates.json")


def render() -> str:
    # The definition as flow-api reads it (strict YAML, ADR 0006).
    found = {t.directory: load(t.workflow).data for t in templates()}
    return json.dumps(found, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--check", action="store_true", help="fail when the file is stale")
    args = parser.parse_args(argv)
    path = args.root / FIXTURE
    text = render()
    if args.check:
        if not path.is_file() or path.read_text(encoding="utf-8") != text:
            print(
                f"template-fixture: {FIXTURE} is stale;"
                " run uv run --locked python scripts/template_fixture.py",
                file=sys.stderr,
            )
            return 1
        print(f"template-fixture: {FIXTURE} is current.")
        return 0
    path.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
