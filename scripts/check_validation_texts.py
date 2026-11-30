"""FLO-05-A4: every check and plan code has a plain text in German and English.

The list of codes comes from ``papaia_flow_definition.codes``: the check
codes (``VALIDATION_CODES``) and the ``FLOW-REL-*`` codes of planning a
release (``PLAN_CODES``). The texts live in
``apps/console/src/i18n/validation.{de,en}.json``: per code part 1 (``what``),
the key of its consequence sentence and part 2 (``todo``) of pattern 8. Every
consequence sentence is taken character for character from the closed list of
the kit; no text names a code.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import yaml
from papaia_kit import ui_dist_dir

from papaia_flow_definition.codes import SHOWN_CODES

LANGUAGES = ("de", "en")
FIELDS = ("what", "todo")
TEXTS = Path("apps/console/src/i18n")
CODE = re.compile(r"FLOW-[A-Z]")


def codes() -> frozenset[str]:
    return SHOWN_CODES


def kit_consequences(lang: str) -> dict[str, str]:
    messages = ui_dist_dir().parent / "contract" / "messages"
    data = yaml.safe_load((messages / f"consequences.{lang}.yaml").read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in data["consequences"].items()}


def _check_language(root: Path, lang: str) -> list[str]:
    data = json.loads((root / TEXTS / f"validation.{lang}.json").read_text(encoding="utf-8"))
    kit = kit_consequences(lang)
    own = data.get("consequences", {})
    entries = data.get("codes", {})
    problems = [f"{lang}: {code} missing" for code in sorted(SHOWN_CODES - set(entries))]
    problems += [f"{lang}: {code} is stale" for code in sorted(set(entries) - SHOWN_CODES)]
    problems += [
        f"{lang}: consequence {key} differs from the kit"
        for key, sentence in sorted(own.items())
        if kit.get(key) != sentence
    ]
    for code, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            problems.append(f"{lang}: {code} is no entry")
            continue
        for name in FIELDS:
            value = entry.get(name)
            if not isinstance(value, str) or not value.strip():
                problems.append(f"{lang}: {code} has no {name}")
            elif CODE.search(value):
                problems.append(f"{lang}: {code} names a code in its text")
        if entry.get("consequence") not in own or entry.get("consequence") not in kit:
            problems.append(f"{lang}: {code} has a consequence outside the kit list")
    return problems


def check(root: Path) -> list[str]:
    return [line for lang in LANGUAGES for line in _check_language(root, lang)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path())
    args = parser.parse_args(argv)
    problems = check(args.root)
    for line in problems:
        print(f"check-validation-texts: {line}", file=sys.stderr)
    if not problems:
        print(f"check-validation-texts: {len(SHOWN_CODES)} check and plan codes in both languages.")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
