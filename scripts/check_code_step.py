"""No block runs supplied code; a code step ships only with its sandbox (FLO-54, ADR 0135).

The catalogue of the delivery is the list of built-in step and trigger types of
the definition format and the actions and triggers of the shipped providers.
None of them runs program code or shell commands that a person, an event or a
language model supplies (FLO-54-A1, PLT-63). ``--list`` prints the catalogue.

A block whose name says that it runs code (:data:`CODE_WORDS`) may only be part
of the catalogue together with (FLO-54-A5):

* ``tests/security/code_step_sandbox.toml``: the declared sandbox with its own
  process, no network, no file system, no credentials, a time limit and a
  memory limit;
* ``tests/security/code_step_probes.yaml``: its own collection of attack
  probes with at least :data:`PROBES_PER_CLASS` probes of every class of
  :data:`PROBE_CLASSES`. The probes of the expression field do not count.

The check reads names and declarations. That the server code itself executes
nothing is the static suite of ``make check-static``.

Usage: uv run python scripts/check_code_step.py [--root DIR] [--list]
"""

from __future__ import annotations

import argparse
import importlib
import pkgutil
import re
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SANDBOX_FILE = Path("tests/security/code_step_sandbox.toml")
PROBES_FILE = Path("tests/security/code_step_probes.yaml")
CODE_WORDS = frozenset(
    {
        "bash",
        "code",
        "command",
        "eval",
        "exec",
        "javascript",
        "js",
        "lua",
        "python",
        "script",
        "sh",
        "shell",
        "wasm",
    }
)
PROBE_CLASSES = ("network", "filesystem", "credentials", "time", "memory", "process")
PROBES_PER_CLASS = 3
_WORD = re.compile(r"[a-z0-9]+")


def catalogue() -> list[str]:
    """Every block of the delivery: step and trigger types, provider blocks."""
    schema = importlib.import_module("papaia_flow_definition.schema")
    providers = importlib.import_module("papaia_flow_providers")
    names = set(schema.BUILTIN_STEP_TYPES) | set(schema.BUILTIN_TRIGGER_TYPES)
    for module in pkgutil.iter_modules(providers.__path__):
        manifest = getattr(
            importlib.import_module(f"{providers.__name__}.{module.name}"), "MANIFEST", None
        )
        if not isinstance(manifest, dict):
            continue
        provider = manifest["metadata"]["name"]
        spec = manifest["spec"]
        for block in [*spec.get("actions", []), *spec.get("triggers", [])]:
            names.add(f"{provider}/{block['name']}")
    return sorted(names)


def code_kinds(names: Iterable[str]) -> list[str]:
    """Names with a word that says the block runs code."""
    return [name for name in names if CODE_WORDS & set(_WORD.findall(name.lower()))]


def _sandbox_problems(path: Path) -> list[str]:
    if not path.is_file():
        return [f"{SANDBOX_FILE} is missing: a code step needs its declared sandbox"]
    box: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8")).get("sandbox", {})
    problems = [
        f"{SANDBOX_FILE}: {key} must be {wanted!r}"
        for key, wanted in (
            ("own_process", True),
            ("network", "none"),
            ("filesystem", "none"),
            ("credentials", "none"),
        )
        if box.get(key) != wanted
    ]
    for key in ("time_limit_ms", "memory_limit_bytes"):
        value = box.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            problems.append(f"{SANDBOX_FILE}: {key} must be a positive number")
    return problems


def _probe_problems(path: Path) -> list[str]:
    if not path.is_file():
        return [f"{PROBES_FILE} is missing: a code step needs its own attack probes"]
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    probes = document.get("probes") or []
    counts = {name: 0 for name in PROBE_CLASSES}
    for probe in probes:
        if isinstance(probe, dict) and probe.get("class") in counts:
            counts[probe["class"]] += 1
    thin = [name for name, count in counts.items() if count < PROBES_PER_CLASS]
    if thin:
        return [f"{PROBES_FILE}: fewer than {PROBES_PER_CLASS} probes of " + ", ".join(thin)]
    return []


def check(root: Path, names: Iterable[str]) -> list[str]:
    """Problems of the catalogue ``names``; empty without a code step."""
    if not code_kinds(names):
        return []
    return _sandbox_problems(root / SANDBOX_FILE) + _probe_problems(root / PROBES_FILE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="No code step without sandbox and probes")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--list", action="store_true", help="print the catalogue and stop")
    args = parser.parse_args(argv)
    names = catalogue()
    if args.list:
        print("\n".join(names))
        return 0
    found = code_kinds(names)
    problems = check(args.root, names)
    if problems:
        print("Blocks that run code (FLO-54): " + ", ".join(found), file=sys.stderr)
        print("\n".join(problems), file=sys.stderr)
        return 1
    if found:
        print(f"check-code-step: {', '.join(found)} with declared sandbox and own probes.")
    else:
        print(f"check-code-step: {len(names)} blocks, none runs supplied code.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
