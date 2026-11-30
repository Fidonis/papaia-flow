"""Only the allowed Markdown files live at the repository root (PLT-55, RE-49).

The repository root is the first thing a reader of a published repository
sees. It carries the product documentation files listed in :data:`ALLOWED`,
among them a short contributor reference that points to ``CONTRIBUTING.md``,
and nothing else in Markdown; working notes belong in ``docs/``. The check
fails for any other root-level Markdown file that git tracks or would track
(new, not ignored files).
Names are compared exactly, so ``readme.md`` next to ``README.md`` fails.
Standard library only.

Usage: uv run python scripts/check_root_markdown.py [--root DIR]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
ALLOWED = frozenset(
    {
        "AGENTS.md",
        "CHANGELOG.md",
        "CONTRIBUTING.md",
        "README.md",
        "SECURITY.md",
        "THIRD_PARTY_LICENSES.md",
        "TRADEMARK.md",
    }
)
MARKDOWN_SUFFIXES = frozenset({".md", ".markdown"})


def root_files(root: Path) -> list[str]:
    """Root-level files that git tracks or would track (not ignored)."""
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "--", ":(top,glob)*"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return sorted({p for p in out.split("\0") if p and "/" not in p})


def is_markdown(name: str) -> bool:
    return PurePosixPath(name).suffix.lower() in MARKDOWN_SUFFIXES


def scan(root: Path) -> list[str]:
    """Root-level Markdown files that are not allowed, sorted by name."""
    return [name for name in root_files(root) if is_markdown(name) and name not in ALLOWED]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Allowed Markdown files at the repository root")
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    args = parser.parse_args(argv)
    found = scan(args.root)
    if found:
        print("Root-level Markdown files that are not allowed (PLT-55):", file=sys.stderr)
        print("\n".join(found), file=sys.stderr)
        print("Allowed: " + ", ".join(sorted(ALLOWED)), file=sys.stderr)
        return 1
    print("check-root-markdown: only allowed Markdown files at the repository root.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
