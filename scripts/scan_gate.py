"""Gate of the image and dependency scans (FLO-47-A3, PLT-36-A4, PLT-36-A9).

``make image-scan`` and ``make deps-scan`` let the scanner write its complete
JSON report (every severity, fixed and not fixed) per image and platform and
hand the reports to this gate, which decides:

- a "critical" or "high" finding with a fixed version fails the run. Only a
  finding of a third-party image can be waived, and only by an entry of
  ``security/exceptions.yaml`` for exactly the scanned digest, package and id
  that ends at most 14 days after it was added. A finding of the own image or
  of a lock file with a fixed version is fixed, never waived;
- a "critical" or "high" finding without a fixed version passes and is listed
  in ``no-fix.txt``, in the output and in the step summary;
- "medium", "low" and "unknown" are counted, not gated.

An entry that is wider than the rules of ``release_images.py check`` allow,
an expired entry and an entry that covers only findings without a fix fail
the run. Titles and descriptions of the report are never printed.

Usage::

    scan_gate.py --out DIR --scan KIND IMAGE PLATFORM REPORT [--scan ...]

``KIND`` is ``own`` (the image built here, ``IMAGE`` its name with version and
digest, or ``lock-files`` with the platform ``source``) or ``foreign`` (one of
the images the deliveries pin, as they name it). Exit 0: passed; 1: blocked;
2: a scan or a report that cannot be read.

Standard library and PyYAML only.
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import json
import os
import re
import sys
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import release_images as ri
import yaml

GATED = ("CRITICAL", "HIGH")
COUNTED = ("MEDIUM", "LOW", "UNKNOWN")
KINDS = ("own", "foreign")
NO_FIX_FILE = "no-fix.txt"
SUMMARY_FILE = "summary.md"
SUMMARY_VARIABLE = "GITHUB_STEP_SUMMARY"
SCHEMA_VERSION = 2
LOCK_FILES = "lock-files"
_MAX_REPORT = 512 * 1024 * 1024
_PLATFORM = re.compile(r"^(linux/(amd64|arm64)|source)$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,99}$")
_TEXT = re.compile(r"^[^\s]{1,200}$")
# A fixed version of a language package may name one per release line: "1.24.9, 1.25.3".
_FIXED = re.compile(r"^[^\s,]{1,100}(?:, [^\s,]{1,100}){0,9}$")
_PURL = re.compile(r"^pkg:[^\s]{1,500}$")


class GateError(Exception):
    """A scan or a report the gate cannot decide on."""


@dataclass(frozen=True)
class Scan:
    kind: str
    image: str
    platform: str
    report: Path


@dataclass(frozen=True)
class Finding:
    id: str
    package: str
    installed: str
    fixed: str
    severity: str
    path: str
    purl: str


@dataclass
class Tally:
    failing: int = 0
    excepted: int = 0
    no_fix: int = 0
    counted: int = 0


# --- input --------------------------------------------------------------------


def _scan(raw: Sequence[str]) -> Scan:
    kind, image, platform, report = raw
    if kind not in KINDS:
        raise GateError(f"scan kind {kind!r} is not one of {', '.join(KINDS)}")
    if not _PLATFORM.fullmatch(platform):
        raise GateError(f"platform {platform!r} is not linux/amd64, linux/arm64 or source")
    if kind == "own" and image == LOCK_FILES:
        if platform != "source":
            raise GateError("the lock files are scanned with the platform 'source'")
    else:
        name, _, digest = ri.split_ref(image)
        if not digest or not ri._NAME.fullmatch(name) or len(image) > 300:  # noqa: PLR2004, SLF001
            raise GateError(f"image {image!r} is not named with its digest")
    return Scan(kind, image, platform, Path(report))


def _text(vuln: dict[str, Any], key: str, pattern: re.Pattern[str], *, empty: bool) -> str:
    value = vuln.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str) or ((value or not empty) and not pattern.fullmatch(value)):
        raise GateError(f"{key} {str(value)[:80]!r} cannot be read")
    return value


def _finding(vuln: object) -> Finding:
    if not isinstance(vuln, dict):
        raise GateError("a finding is not an object")
    severity = vuln.get("Severity")
    if severity not in GATED + COUNTED:
        raise GateError(f"severity {str(severity)[:20]!r} is unknown")
    identifier = vuln.get("PkgIdentifier") or {}
    if not isinstance(identifier, dict):
        raise GateError("PkgIdentifier is not an object")
    return Finding(
        id=_text(vuln, "VulnerabilityID", _ID, empty=False),
        package=_text(vuln, "PkgName", _TEXT, empty=False),
        installed=_text(vuln, "InstalledVersion", _TEXT, empty=False),
        fixed=_text(vuln, "FixedVersion", _FIXED, empty=True),
        severity=str(severity),
        path=_text(vuln, "PkgPath", _TEXT, empty=True),
        purl=_text(identifier, "PURL", _PURL, empty=True),
    )


def load_report(path: Path) -> list[Finding]:
    """Every finding of one report of the scanner, each once."""
    try:
        if path.stat().st_size > _MAX_REPORT:
            raise GateError(f"{path}: larger than {_MAX_REPORT} bytes")
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GateError(f"{path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("SchemaVersion") != SCHEMA_VERSION:
        raise GateError(f"{path}: not a report of schema version {SCHEMA_VERSION}")
    results = data.get("Results")
    results = [] if results is None else results
    if not isinstance(results, list):
        raise GateError(f"{path}: Results is not a list")
    findings: dict[tuple[str, str, str, str], Finding] = {}
    for result in results:
        if not isinstance(result, dict):
            raise GateError(f"{path}: a result is not an object")
        vulns = result.get("Vulnerabilities")
        vulns = [] if vulns is None else vulns
        if not isinstance(vulns, list):
            raise GateError(f"{path}: Vulnerabilities is not a list")
        target = result.get("Target")
        for vuln in vulns:
            try:
                finding = _finding(vuln)
            except GateError as exc:
                raise GateError(f"{path}: {exc}") from exc
            if not finding.path and isinstance(target, str) and _TEXT.fullmatch(target):
                finding = replace(finding, path=target)
            key = (finding.id, finding.package, finding.installed, finding.path)
            findings.setdefault(key, finding)
    return list(findings.values())


def load_exceptions(path: Path) -> object:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise GateError(f"{path}: {exc}") from exc


# --- exceptions ---------------------------------------------------------------


def _entries(data: object) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    return [entry for entry in data.get("vulnerabilities") or [] if isinstance(entry, dict)]


def _expired(entry: dict[str, Any], today: datetime.date) -> datetime.date | None:
    term = ri.third_party_term(entry)
    end = term[1] if term else ri._as_date(entry.get("expired_at"))  # noqa: SLF001
    return end if end is not None and end < today else None


def entry_problems(
    data: object,
    pinned: Collection[str],
    today: datetime.date,
    deliveries: ri.Deliveries | None = None,
) -> list[str]:
    """The rules of ``check-images`` and the end date: an expired entry fails the run."""
    problems = ri.exception_problems(data, today, pinned, deliveries)
    for index, entry in enumerate(_entries(data)):
        end = _expired(entry, today)
        if end is not None:
            problems.append(f"{ri.EXCEPTIONS_PATH}: vulnerabilities[{index}]: expired on {end}")
    return problems


def _purl_matches(scope: str, purl: str) -> bool:
    base = re.split(r"[?#]", purl, maxsplit=1)[0]
    return base == scope if "@" in scope else base.split("@", 1)[0] == scope


def _own_entry_matches(entry: dict[str, Any], finding: Finding) -> bool:
    if entry.get("id") != finding.id:
        return False
    paths = entry.get("paths") or []
    purls = entry.get("purls") or []
    return any(fnmatch.fnmatchcase(finding.path, str(p)) for p in paths) or any(
        finding.purl and _purl_matches(str(p), finding.purl) for p in purls
    )


def _matches(entry: dict[str, Any], scan: Scan, finding: Finding) -> bool:
    if "image" in entry:
        return (
            scan.kind == "foreign"
            and entry.get("image") == scan.image
            and entry.get("package") == finding.package
            and entry.get("id") == finding.id
        )
    return scan.kind == "own" and _own_entry_matches(entry, finding)


# --- decision -----------------------------------------------------------------


def _line(scan: Scan, finding: Finding) -> str:
    return " ".join((scan.image, scan.platform, finding.id, finding.package, finding.installed))


def run(  # noqa: PLR0913
    scans: Sequence[Scan],
    out: Path,
    *,
    exceptions: object,
    pinned: Collection[str],
    today: datetime.date,
    summary: Path | None,
    deliveries: ri.Deliveries | None = None,
    echo: Callable[[str], None] = print,
) -> int:
    """Decide on every scan; write ``no-fix.txt`` and ``summary.md`` into ``out``."""
    problems = entry_problems(exceptions, pinned, today, deliveries)
    valid = [
        entry
        for index, entry in enumerate(_entries(exceptions))
        if not any(f"vulnerabilities[{index}]:" in problem for problem in problems)
    ]
    usage: dict[int, list[Finding]] = {}
    tallies: dict[tuple[str, str], Tally] = {}
    no_fix: set[str] = set()
    for scan in scans:
        tally = tallies.setdefault((scan.image, scan.platform), Tally())
        for finding in sorted(load_report(scan.report), key=lambda f: (f.id, f.package, f.path)):
            if finding.severity in COUNTED:
                tally.counted += 1
                continue
            covering = [i for i, entry in enumerate(valid) if _matches(entry, scan, finding)]
            for index in covering:
                usage.setdefault(index, []).append(finding)
            if not finding.fixed:
                tally.no_fix += 1
                no_fix.add(
                    "\t".join(
                        (
                            scan.image,
                            scan.platform,
                            finding.id,
                            finding.package,
                            finding.installed,
                            finding.severity,
                        )
                    )
                )
                echo(f"NO-FIX {_line(scan, finding)} {finding.severity}")
            elif scan.kind == "foreign" and covering:
                tally.excepted += 1
                ends = min(str(valid[i].get("expires")) for i in covering)
                echo(f"EXCEPTED {_line(scan, finding)} {finding.severity} until {ends}")
            else:
                tally.failing += 1
                echo(f"FAIL {_line(scan, finding)} {finding.severity} fixed in {finding.fixed}")
    for index, covered in sorted(usage.items()):
        if all(not finding.fixed for finding in covered):
            entry = valid[index]
            problems.append(
                f"{ri.EXCEPTIONS_PATH}: entry {entry.get('id')} covers only findings without"
                " a fix; remove it (no-fix.txt lists them)"
            )
    for problem in problems:
        echo(f"EXCEPTION {problem}")
    out.mkdir(parents=True, exist_ok=True)
    (out / NO_FIX_FILE).write_text(
        "".join(f"{line}\n" for line in sorted(no_fix)), encoding="utf-8"
    )
    failing = sum(t.failing for t in tallies.values())
    text = _summary(tallies, failing, len(problems))
    (out / SUMMARY_FILE).write_text(text, encoding="utf-8")
    if summary is not None:
        with summary.open("a", encoding="utf-8") as handle:
            handle.write(text)
    for (image, platform), tally in tallies.items():
        echo(
            f"scan-gate: {image} {platform}: {tally.failing} failing, {tally.excepted} excepted,"
            f" {tally.no_fix} without fix, {tally.counted} counted"
        )
    return 1 if failing or problems else 0


def _summary(tallies: dict[tuple[str, str], Tally], failing: int, problems: int) -> str:
    verdict = "blocked" if failing or problems else "passed"
    rows = [
        "### Scan gate: " + verdict,
        "",
        "Critical and high findings with a fix fail; findings without a fix are listed"
        f" in `{NO_FIX_FILE}` of the artifact; medium, low and unknown are counted.",
        "",
        "| Image | Platform | Failing | Excepted | Without fix | Counted |",
        "|---|---|---|---|---|---|",
    ]
    rows += [
        f"| {image} | {platform} | {t.failing} | {t.excepted} | {t.no_fix} | {t.counted} |"
        for (image, platform), t in tallies.items()
    ]
    if problems:
        rows += ["", f"{problems} problems of `{ri.EXCEPTIONS_PATH}` (see the job output)."]
    return "\n".join(rows) + "\n\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="directory for no-fix.txt and summary.md")
    parser.add_argument(
        "--scan",
        nargs=4,
        action="append",
        default=[],
        metavar=("KIND", "IMAGE", "PLATFORM", "REPORT"),
    )
    args = parser.parse_args(argv)
    try:
        if not args.scan:
            raise GateError("no scan given")
        scans = [_scan(raw) for raw in args.scan]
        root = ri.REPO_ROOT
        pinned = ri.foreign_refs(root, ri.load_config(root))
        exceptions = load_exceptions(root / ri.EXCEPTIONS_PATH)
        step = os.environ.get(SUMMARY_VARIABLE) or None
        return run(
            scans,
            Path(args.out),
            exceptions=exceptions,
            pinned=pinned,
            deliveries=ri.delivery_pins(root),
            today=datetime.datetime.now(tz=datetime.UTC).date(),
            summary=Path(step) if step else None,
        )
    except (GateError, ri.ImageError) as exc:
        print(f"scan-gate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
