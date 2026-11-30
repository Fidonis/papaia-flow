"""C4-04 / C4-05 / OS-16 acceptance, including the counter-test from OS-16."""

from __future__ import annotations

import base64
import subprocess
from pathlib import Path

import pytest

import check_foreign_marks


def _decode(value: str) -> str:
    return base64.b64decode(value).decode()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "README.md").write_text("# clean\n")
    return tmp_path


def test_clean_tree_passes(repo: Path) -> None:
    assert check_foreign_marks.scan(repo) == []


def test_injected_foreign_license_notice_fails(repo: Path) -> None:
    # OS-16 counter-test: a planted file with the notice must make the check fail.
    (repo / "planted.txt").write_text(_decode("U3VzdGFpbmFibGUgVXNlIExpY2Vuc2U=") + "\n")
    assert check_foreign_marks.scan(repo)


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("docs/a.md", "Our tool is a " + _decode("ZHJvcC1pbiByZXBsYWNlbWVudA==") + ".\n"),
        ("x.json", '{"type": "' + _decode("bjhuLW5vZGVzLQ==") + 'base.x"}\n'),
        ("package.json", '{"dependencies": {"' + _decode("bjhu") + '": "1.0.0"}}\n'),
        ("src/ee/feature.py", "x = 1\n"),
        ("src/thing.ee.ts", "x\n"),
        ("src/vendored.py", "# Copy" + "right (c) 2020 Someone Else\n"),
        ("src/other.py", "# SPDX-License-" + "Identifier: GPL-3.0-only\n"),
        ("src/keys.py", "def check_license" + "_key(k): ...\n"),
    ],
)
def test_findings(repo: Path, path: str, content: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    assert check_foreign_marks.scan(repo), path


def test_ignored_files_are_out_of_scope(repo: Path) -> None:
    (repo / ".gitignore").write_text("ignored/\n")
    (repo / "ignored").mkdir()
    (repo / "ignored" / "x.txt").write_text(_decode("bjhuIEdtYkg=") + "\n")
    assert check_foreign_marks.scan(repo) == []


def test_own_copyright_is_allowed(repo: Path) -> None:
    (repo / "a.py").write_text("# Copy" + "right (c) 2026 Fidonis GmbH and contributors\n")
    assert check_foreign_marks.scan(repo) == []


_NAME = base64.b64decode("bjhu").decode()


@pytest.mark.parametrize(
    "content",
    [f"see {_NAME} for details", f"{_NAME.upper()} export", f"({_NAME})"],
)
def test_bare_product_name_fails(repo: Path, content: str) -> None:
    (repo / "notes.md").write_text(content + "\n", encoding="utf-8")
    assert any("blocked product name" in f for f in check_foreign_marks.scan(repo))


def test_name_inside_other_word_passes(repo: Path) -> None:
    (repo / "notes.md").write_text(f"x{_NAME}y and {_NAME}2\n", encoding="utf-8")
    assert check_foreign_marks.scan(repo) == []


def test_product_name_in_path_fails(repo: Path) -> None:
    (repo / f"{_NAME}-import.md").write_text("ok\n", encoding="utf-8")
    assert any("path" in f for f in check_foreign_marks.scan(repo))


# -- the standalone edition is MIT like the rest of the repository (ADR 0181) ----------------

EDITION_SPDX = "# SPDX-License-" + "Identifier: LicenseRef-Fidonis-Undecided\n"
RESERVED = "Copy" + "right (c) 2026 Fidonis GmbH. All rights reserved.\n"
MIT_TEXT = (
    "MIT License\n\nCopy" + "right (c) 2026 Fidonis GmbH and contributors\n\n"
    "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
)


def test_edition_under_mit_passes(repo: Path) -> None:
    edition = repo / "editions" / "standalone"
    (edition / "src").mkdir(parents=True)
    (edition / "src" / "a.py").write_text("# SPDX-License-" + "Identifier: MIT\n")
    (edition / "LICENSE").write_text(MIT_TEXT)
    assert check_foreign_marks.scan(repo) == []


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("editions/standalone/LICENSE", RESERVED),
        ("editions/standalone/src/a.py", EDITION_SPDX),
        ("packages/x/a.py", EDITION_SPDX),
        ("editions/other/a.py", EDITION_SPDX),
        ("LICENSE", RESERVED),
        ("packages/x/LICENSE", RESERVED),
        ("editions/other/LICENSE", RESERVED),
        ("editions/standalone/src/keys.py", "def check_license" + "_key(k): ...\n"),
    ],
)
def test_license_other_than_mit_fails_everywhere(repo: Path, path: str, content: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    assert check_foreign_marks.scan(repo), path


def test_third_party_license_files_stay_allowed(repo: Path) -> None:
    fonts = repo / "design" / "fonts"
    fonts.mkdir(parents=True)
    (fonts / "LICENSE").write_text("Copy" + "right 2020 The Font Authors\nSIL Open Font License\n")
    assert check_foreign_marks.scan(repo) == []


def test_mit_license_of_fidonis_passes(repo: Path) -> None:
    (repo / "LICENSE").write_text(
        "MIT License\n\nCopy" + "right (c) 2026 Fidonis GmbH and contributors\n\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
    )
    assert check_foreign_marks.scan(repo) == []


def test_the_notice_file_may_carry_third_party_notices(repo: Path) -> None:
    (repo / "NOTICE").write_text(
        "react\n    MIT, Copy" + "right (c) Meta Platforms, Inc. and affiliates.\n"
    )
    assert check_foreign_marks.scan(repo) == []


def test_a_third_party_notice_in_another_file_still_fails(repo: Path) -> None:
    (repo / "NOTES").write_text("MIT, Copy" + "right (c) Someone Else\n")
    assert check_foreign_marks.scan(repo) != []
