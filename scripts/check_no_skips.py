"""Fail when a JUnit report of pytest holds a skipped test or no test at all.

The live run of the shipped providers (``make test-providers-live``) starts
real servers so that no server test may skip; a skip there means a variable
was not set or a server was not reached, and the run is not complete.
Standard library only.

Usage: uv run python scripts/check_no_skips.py REPORT.xml [--min-tests N]
"""

from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET  # noqa: S405 - a report pytest wrote in this run
from pathlib import Path


def _suites(root: ET.Element) -> list[ET.Element]:
    if root.tag == "testsuite":
        return [root]
    if root.tag == "testsuites":
        return list(root.iter("testsuite"))
    return []


def check(report: Path, min_tests: int) -> tuple[int, list[str]]:
    """Number of tests and the problems of ``report``."""
    try:
        root = ET.parse(report).getroot()  # noqa: S314 - local report of this run
    except (OSError, ET.ParseError) as exc:
        return 0, [f"{report}: no readable report ({exc.__class__.__name__})"]
    suites = _suites(root)
    cases = [case for suite in suites for case in suite.iter("testcase")]
    problems: list[str] = []
    for case in cases:
        for skip in case.iter("skipped"):
            name = f"{case.get('classname', '?')}::{case.get('name', '?')}"
            problems.append(f"skipped: {name}: {skip.get('message', '')}")
    counted = sum(int(suite.get("skipped", "0") or "0") for suite in suites)
    if counted and not problems:
        problems.append(f"skipped: {counted} by the count of the report")
    if len(cases) < max(min_tests, 1):
        problems.append(f"{len(cases)} tests in the report, at least {max(min_tests, 1)} expected")
    return len(cases), problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="No skipped test in a JUnit report")
    parser.add_argument("report", type=Path)
    parser.add_argument("--min-tests", type=int, default=1)
    args = parser.parse_args(argv)
    count, problems = check(args.report, args.min_tests)
    if problems:
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1
    print(f"{count} tests, 0 skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
