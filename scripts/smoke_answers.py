"""Answer the installer's questions of the add-on bundle for the smoke test (FLO-44, FLO-48).

``papaia-ctl addon install`` seeds ``.env.example``: ``GENERATE_*`` values
become fresh secrets, every ``CHANGE_ME`` is asked with the question of the
manifest (``env_prompts``), offered with the value of the core
(``default_from_core``) or the default of the question. This script does the
same without a person at the prompt, so the smoke follows the manifest instead
of a fixed list:

* an answer of the smoke (``--answers``, ``KEY=VALUE`` lines) wins; it must
  name a line of ``.env.example`` and must not name a generated value;
* else the value of the core (``--core-env``) for ``default_from_core``;
* else the ``default`` of the question;
* else, for a ``secret`` question, a throw-away value of this run.

The keys the core owns (``CORE_KEYS``) come last, as the core passes them:
the smoke's answer, else the value of the core. ``.env.example`` may name
them commented out only.

A ``CHANGE_ME`` that none of these answers, or that has no question at all,
fails with its name before any container starts. Every answered value is
checked against the ``pattern`` and the bounds of its question. Generated
values live only in the output file (mode 0600) of this run; no value is
printed.

Usage: uv run python scripts/smoke_answers.py --bundle DIR --answers FILE
       [--answers FILE ...] --core-env FILE --out FILE
"""

from __future__ import annotations

import argparse
import os
import re
import secrets
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

CHANGE_ME = "CHANGE_ME"
GENERATED = "GENERATE_"
# The keys the core owns: `.env.example` names them commented out only, the
# core never seeds or asks for them and passes its own values after the
# add-on's .env to every compose call (core 1.10.0). The smoke stands in for
# the core: the value of the smoke's answers, else the core's, comes last.
CORE_KEYS = (
    "PAPAIA_PROJECT",
    "PAPAIA_CONFIG_DIR",
    "PAPAIA_PKI_DIR",
    "PAPAIA_SECURITY_PROFILE",
    "PAPAIA_MODE",
)
_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_LINE = re.compile(r"^(?P<key>[A-Z][A-Z0-9_]*)=(?P<value>.*)$")
MAX_VALUE = 4096
FIRST_PRINTABLE = 0x20


class AnswerError(Exception):
    """One or more questions are unanswered or answered wrongly; names only."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("\n".join(problems))
        self.problems = problems


def _token() -> str:
    return secrets.token_hex(16)


def read_answers(text: str) -> dict[str, str]:
    """``KEY=VALUE`` lines; blank lines and ``#`` comments are skipped."""
    answers: dict[str, str] = {}
    problems: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or not _KEY.match(key):
            problems.append(f"line {number}: no KEY=VALUE line")
        elif key in answers:
            problems.append(f"line {number}: {key} answered twice")
        elif len(value) > MAX_VALUE or any(ord(c) < FIRST_PRINTABLE for c in value):
            problems.append(f"line {number}: {key} has a control character or is too long")
        else:
            answers[key] = value
    if problems:
        raise AnswerError(problems)
    return answers


def _check(key: str, value: str, prompt: Mapping[str, Any]) -> list[str]:
    """Problems of one answered value against its question; never the value."""
    if len(value) > MAX_VALUE or any(ord(c) < FIRST_PRINTABLE for c in value):
        return [f"{key}: the answer has a control character or is too long"]
    pattern = prompt.get("pattern")
    if isinstance(pattern, str) and not re.search(pattern, value):
        return [f"{key}: the answer does not match {pattern}"]
    if prompt.get("type") == "integer":
        try:
            number = int(value)
        except ValueError:
            return [f"{key}: the answer is no integer"]
        low, high = prompt.get("min"), prompt.get("max")
        if isinstance(low, int) and number < low:
            return [f"{key}: the answer is below {low}"]
        if isinstance(high, int) and number > high:
            return [f"{key}: the answer is above {high}"]
    return []


def _from_question(
    key: str,
    prompt: Mapping[str, Any] | None,
    core_env: Mapping[str, str],
    token: Callable[[], str],
) -> tuple[str | None, bool, str | None]:
    """A ``CHANGE_ME`` answered as the installer would: (value, to check, problem)."""
    if prompt is None:
        return None, False, f"{key}: CHANGE_ME without a question in env_prompts"
    core_key = prompt.get("default_from_core")
    core_value = core_env.get(str(core_key), "") if core_key else ""
    if core_value and core_value != CHANGE_ME and not core_value.startswith(GENERATED):
        return core_value, True, None
    if "default" in prompt:
        return str(prompt["default"]), True, None
    if prompt.get("secret") is True:
        return token(), False, None
    origin = f"the core has no {core_key}" if core_key else "no value of the core"
    label = prompt.get("label", key)
    problem = f"{key}: unanswered prompt {label!r} (no answer of the smoke, {origin}, no default)"
    return None, False, problem


def seed(
    example: str,
    manifest: Mapping[str, Any],
    answers: Mapping[str, str],
    core_env: Mapping[str, str],
    token: Callable[[], str] = _token,
) -> list[str]:
    """The lines of ``.env.example`` with every question answered."""
    prompts = manifest.get("env_prompts") or {}
    if not isinstance(prompts, Mapping):
        raise AnswerError(["env_prompts: no mapping"])
    problems: list[str] = []
    lines: list[str] = []
    keys: set[str] = set()
    for line in example.splitlines():
        match = _LINE.match(line)
        if not match:
            lines.append(line)
            continue
        key, value = match.group("key"), match.group("value")
        keys.add(key)
        found = prompts.get(key)
        prompt = found if isinstance(found, Mapping) else None
        problem: str | None = None
        if value.startswith(GENERATED):
            if key in answers:
                problem = f"{key}: generated per run, the smoke may not answer it"
            value, check = token(), False
        elif key in answers:
            value, check = answers[key], True
        elif value == CHANGE_ME:
            answered, check, problem = _from_question(key, prompt, core_env, token)
            value = value if answered is None else answered
        else:
            check = False
        if problem:
            problems.append(problem)
        elif check and prompt is not None:
            problems += _check(key, value, prompt)
        lines.append(f"{key}={value}")
    core_problems, core_lines = _core_keys(keys, answers, core_env)
    problems += core_problems
    if problems:
        raise AnswerError(problems)
    return lines + core_lines


def _core_keys(
    keys: set[str], answers: Mapping[str, str], core_env: Mapping[str, str]
) -> tuple[list[str], list[str]]:
    """(problems, lines) of the keys the core owns: none may be a line of
    ``.env.example``; each comes last, the smoke's answer before the core's."""
    problems = [f"{key}: a line of the core in .env.example" for key in sorted(keys & {*CORE_KEYS})]
    unknown = set(answers) - keys - set(CORE_KEYS)
    problems += [f"{key}: no line in .env.example" for key in sorted(unknown)]
    lines = ["# The keys the core owns, last as the core passes them."]
    for key in CORE_KEYS:
        value = answers.get(key) or core_env.get(key, "")
        if value:
            lines.append(f"{key}={value}")
    return problems, lines


def _env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = _LINE.match(line.strip())
        if match:
            values[match.group("key")] = match.group("value")
    return values


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Answer the questions of the add-on bundle")
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--answers", type=Path, action="append", default=[])
    parser.add_argument("--core-env", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = yaml.safe_load((args.bundle / "papaia-app.yaml").read_text(encoding="utf-8"))
        if not isinstance(manifest, Mapping):
            raise AnswerError(["papaia-app.yaml: no mapping"])
        answers: dict[str, str] = {}
        for path in args.answers:
            more = read_answers(path.read_text(encoding="utf-8"))
            twice = sorted(set(answers) & set(more))
            if twice:
                raise AnswerError([f"{key}: answered twice" for key in twice])
            answers.update(more)
        lines = seed(
            (args.bundle / ".env.example").read_text(encoding="utf-8"),
            manifest,
            answers,
            _env_file(args.core_env),
        )
    except AnswerError as error:
        print("smoke-answers: the questions of the bundle are not answered:", file=sys.stderr)
        print("\n".join(error.problems), file=sys.stderr)
        return 1
    except (OSError, yaml.YAMLError) as error:
        print(f"smoke-answers: {type(error).__name__}", file=sys.stderr)
        return 1
    descriptor = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
