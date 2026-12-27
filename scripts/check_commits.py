"""Commit checks for a revision range (C4-01 DCO, C4-02 rights register; OS-18, OS-10, OS-80).

C4-01: every non-merge commit carries ``Signed-off-by: <author name> <author email>``.
C4-02: every commit author is listed in ``docs/provenance/rights-register.toml``
with a rights grant to Fidonis GmbH and uses an address in an allowed domain.
No clean-room declaration is required (ADR 0037).

A ``[[commit]]`` entry of the register names one published commit by its full
SHA and the registered address it counts as. Both checks then run with that
address, so the commit still needs the sign-off of the registered person.

Usage:
    uv run python scripts/check_commits.py BASE..HEAD [--register FILE] [--only dco|register]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REGISTER = REPO_ROOT / "docs" / "provenance" / "rights-register.toml"


@dataclass(frozen=True)
class Commit:
    sha: str
    author: str
    email: str
    signoffs: tuple[str, ...]


@dataclass(frozen=True)
class Register:
    domains: tuple[str, ...]
    people: dict[str, dict[str, object]]  # keyed by lower-case email
    counts_as: dict[str, str] = field(default_factory=dict)  # full SHA -> registered address


def load_register(path: Path) -> Register:
    if not path.is_file():
        raise SystemExit(f"rights register missing: {path}")
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    people = {str(p["email"]).lower(): p for p in data.get("person", [])}
    counts_as = {str(c["sha"]): str(c["counts_as"]) for c in data.get("commit", [])}
    return Register(
        domains=tuple(d.lower() for d in data["allowed_domains"]),
        people=people,
        counts_as=counts_as,
    )


def commits(rev_range: str, cwd: Path) -> list[Commit]:
    fmt = "%H%x1f%an%x1f%ae%x1f%(trailers:key=Signed-off-by,valueonly,separator=%x1e)%x1d"
    out = subprocess.run(
        ["git", "log", "--no-merges", f"--format={fmt}", rev_range],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    result = []
    for raw in out.split("\x1d"):
        entry = raw.strip("\n")
        if not entry:
            continue
        sha, author, email, trailers = entry.split("\x1f")
        signoffs = tuple(s.strip() for s in trailers.split("\x1e") if s.strip())
        result.append(Commit(sha=sha, author=author, email=email, signoffs=signoffs))
    return result


def check_dco(commit: Commit) -> str | None:
    expected = f"{commit.author} <{commit.email}>"
    if expected not in commit.signoffs:
        return f"no 'Signed-off-by: {expected}' (git commit -s)"
    return None


def check_register(commit: Commit, register: Register) -> str | None:
    email = commit.email.lower()
    domain = email.rsplit("@", 1)[-1]
    if domain not in register.domains:
        return f"author address {commit.email} is outside {', '.join(register.domains)}"
    person = register.people.get(email)
    if person is None:
        return f"author {commit.email} is not in the rights register"
    if not person.get("rights_grant"):
        return f"author {commit.email} has no rights grant (OS-80)"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="C4-01/C4-02 commit checks")
    parser.add_argument("rev_range")
    parser.add_argument("--register", type=Path, default=DEFAULT_REGISTER)
    parser.add_argument("--only", choices=["dco", "register"])
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)

    register = load_register(args.register)
    failures = []
    found = [
        replace(c, email=register.counts_as.get(c.sha, c.email))
        for c in commits(args.rev_range, args.repo)
    ]
    for commit in found:
        reasons = []
        if args.only != "register":
            reasons.append(check_dco(commit))
        if args.only != "dco":
            reasons.append(check_register(commit, register))
        failures += [f"  {commit.sha[:12]}: {r}" for r in reasons if r]
    if failures:
        print("Commit checks failed:", file=sys.stderr)
        print("\n".join(failures), file=sys.stderr)
        return 1
    print(f"check-commits: {len(found)} commits passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
