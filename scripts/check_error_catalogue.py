"""FA-30: every error code has text, cause and next step in German and English.

Codes are collected from

* every ``"FLOW-..."`` string literal in ``packages/*/src``;
* the action error classes (``ActionError.class``) of the provider-side
  contract document, as ``action.<class>``;
* the delivery rejection reasons (``EventResult.reason``) of the flow-side
  contract document, as ``event.<reason>``.

The catalogue lives in ``packages/flow-services/src/papaia_flow_services/catalogue``
(``de.json``, ``en.json``). A ``FLOW-`` entry without a code in the sources is
reported as stale.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml

CODE = re.compile(r'"(FLOW-[A-Z0-9]+(?:-[A-Z0-9]+)+)"')
LANGUAGES = ("de", "en")
FIELDS = ("text", "cause", "next")
CATALOGUE = Path("packages/flow-services/src/papaia_flow_services/catalogue")
DOCUMENTS = Path("packages/flow-contract-core/src/papaia_flow_contract_core/documents")


def source_codes(root: Path) -> set[str]:
    codes: set[str] = set()
    for path in sorted((root / "packages").glob("*/src/**/*.py")):
        codes.update(CODE.findall(path.read_text(encoding="utf-8")))
    return codes


def contract_codes(root: Path) -> set[str]:
    docs = root / DOCUMENTS
    provider = yaml.safe_load((docs / "provider-side.v1alpha.yaml").read_text(encoding="utf-8"))
    flow = yaml.safe_load((docs / "flow-side.v1alpha.yaml").read_text(encoding="utf-8"))
    classes = provider["components"]["schemas"]["ActionError"]["properties"]["class"]["enum"]
    reasons = flow["components"]["schemas"]["EventResult"]["properties"]["reason"]["enum"]
    return {f"action.{c}" for c in classes} | {f"event.{r}" for r in reasons}


def check(root: Path) -> list[str]:
    wanted = source_codes(root) | contract_codes(root)
    problems: list[str] = []
    for lang in LANGUAGES:
        path = root / CATALOGUE / f"{lang}.json"
        entries = json.loads(path.read_text(encoding="utf-8"))
        problems += [f"{lang}: {code} missing" for code in sorted(wanted - set(entries))]
        problems += [
            f"{lang}: {code} is stale"
            for code in sorted(set(entries) - wanted)
            if code.startswith("FLOW-")
        ]
        for code, entry in sorted(entries.items()):
            for name in FIELDS:
                if not isinstance(entry, dict) or not str(entry.get(name, "")).strip():
                    problems.append(f"{lang}: {code} has no {name}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path())
    args = parser.parse_args(argv)
    problems = check(args.root)
    for line in problems:
        print(f"check-error-catalogue: {line}", file=sys.stderr)
    if not problems:
        print(f"check-error-catalogue: {len(source_codes(args.root))} codes in both languages.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
