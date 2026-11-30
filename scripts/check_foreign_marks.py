"""Foreign notices, blocked identifiers and blocked phrases (C4-04, C4-05; OS-12, OS-13,
OS-16, OS-19).

Scans every file git would version (tracked plus new, not ignored) for:

* license texts and copyright holders of the tool the clean-room rules protect
  against, its package and image names, its identifier prefixes;
* blocked marketing phrases next to that tool's name (OS-19);
* foreign copyright notices and non-MIT SPDX identifiers outside the files
  that are meant to carry them;
* a ``LICENSE`` of Fidonis other than MIT anywhere, including the standalone
  edition under ``editions/standalone/`` (ADR 0181);
* "enterprise" directories (``ee``) and ``.ee.`` file names;
* license-key code;
* the name of the protected product itself, anywhere.

All markers come from license texts and published documentation, not from
source code. They are stored base64-encoded so that this file does not match
itself.

Usage: uv run python scripts/check_foreign_marks.py [--root DIR]
"""

from __future__ import annotations

import argparse
import base64
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent


def _b64(value: str) -> str:
    return base64.b64decode(value).decode("utf-8")


# Content markers (case-insensitive substrings).
_CONTENT_MARKERS = [
    _b64(v)
    for v in (
        "U3VzdGFpbmFibGUgVXNlIExpY2Vuc2U=",
        "bjhuIEVudGVycHJpc2UgTGljZW5zZQ==",
        "bjhuIEdtYkg=",
        "bjhuLW5vZGVzLQ==",
        "bjhuaW8v",
        "QG44bi8=",
        "ZHJvcC1pbiByZXBsYWNlbWVudA==",
        "bjhuLWNvbXBhdGlibGU=",
        "Y29tcGF0aWJsZSB3aXRoIG44bg==",
        "bjhuIGFsdGVybmF0aXZl",
        "YWx0ZXJuYXRpdmUgdG8gbjhu",
        "b25lLWNsaWNrIG1pZ3JhdGlvbg==",
    )
]
_BLOCKED_NAME = _b64("bjhu")

# Package names in manifests and lock files.
_MANIFESTS = {"package.json", "package-lock.json", "pyproject.toml", "uv.lock", "requirements.txt"}
_PACKAGE_RE = re.compile(
    r"""(?:["']|^name\s*=\s*["'])(?:@?""" + _BLOCKED_NAME + r"""(?:[-/][\w.-]+)?)["']""",
    re.IGNORECASE | re.MULTILINE,
)

_COPYRIGHT_RE = re.compile(r"copyright\s*(?:\(c\)|©)", re.IGNORECASE)
_SPDX_RE = re.compile(r"SPDX-License-Identifier:\s*(\S+)")
_LICENSE_KEY_RE = re.compile(r"license[_-]?key", re.IGNORECASE)
# The protected product is not named anywhere in the repository (docs/clean-room.md, rule 5).
_NAME_RE = re.compile(r"(?<![a-z0-9])" + _BLOCKED_NAME + r"(?![a-z0-9])", re.IGNORECASE)

# Files that are meant to carry third-party notices.
_NOTICE_FILES = {"LICENSE", "NOTICE", "THIRD_PARTY_LICENSES.md"}
_MIT_GRANT = "permission is hereby granted, free of charge"
_SELF = PurePosixPath("scripts/check_foreign_marks.py")


def tracked_files(root: Path) -> list[PurePosixPath]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout.decode("utf-8")
    return [PurePosixPath(p) for p in out.split("\0") if p]


def check_path(path: PurePosixPath) -> list[str]:
    findings = []
    if "ee" in path.parts[:-1]:
        findings.append("enterprise directory 'ee'")
    if ".ee." in path.name:
        findings.append("'.ee.' file name")
    if _CONTENT_MARKERS[3].lower() in str(path).lower() or _NAME_RE.search(str(path)):
        findings.append("blocked identifier in path")
    return findings


def check_text(path: PurePosixPath, text: str) -> list[str]:
    findings = []
    lower = text.lower()
    if path.name == "LICENSE" and "fidonis" in lower and _MIT_GRANT not in lower:
        findings.append("license of Fidonis other than MIT")
    for marker in _CONTENT_MARKERS:
        if marker.lower() in lower:
            findings.append(f"blocked marker #{_CONTENT_MARKERS.index(marker) + 1}")
    for lineno, line in enumerate(text.splitlines(), 1):
        if _NAME_RE.search(line):
            findings.append(f"blocked product name (line {lineno})")
    if path.name in _MANIFESTS and _PACKAGE_RE.search(text):
        findings.append("blocked package name in manifest")
    if path.name not in _NOTICE_FILES:
        for lineno, line in enumerate(text.splitlines(), 1):
            if _COPYRIGHT_RE.search(line) and "fidonis" not in line.lower():
                findings.append(f"foreign copyright notice (line {lineno})")
            spdx = _SPDX_RE.search(line)
            if spdx and spdx.group(1) != "MIT":
                findings.append(f"foreign SPDX identifier {spdx.group(1)} (line {lineno})")
            if _LICENSE_KEY_RE.search(line):
                findings.append(f"license-key code (line {lineno})")
    return findings


def scan(root: Path) -> list[str]:
    report = []
    for rel in tracked_files(root):
        if rel == _SELF:
            continue
        findings = check_path(rel)
        file = root / rel
        if file.is_file():
            try:
                text = file.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = ""
            findings += check_text(rel, text)
        report += [f"  {rel}: {f}" for f in findings]
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="C4-04/C4-05 foreign marks check")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    report = scan(args.root)
    if report:
        print("Foreign marks check failed (C4-04, C4-05):", file=sys.stderr)
        print("\n".join(report), file=sys.stderr)
        return 1
    print("check-foreign-marks: no foreign notices, blocked identifiers or phrases.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
