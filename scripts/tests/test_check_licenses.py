"""C4-03 / OS-51 acceptance: the allowlist check rejects the named test packages."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import check_licenses
from check_licenses import Record, evaluate, load_policy

POLICY = load_policy(check_licenses.REPO_ROOT / "license-allowlist.toml")


@pytest.mark.parametrize(
    ("name", "license_text"),
    [
        ("aioimaplib", "GNU General Public License v3 (GPLv3)"),
        ("PyMuPDF", "GNU Affero General Public License v3"),
        ("mysqlclient", "GNU General Public License v2 or later (GPLv2+)"),
        ("empty", ""),
        ("unknown", "Some Custom License"),
        ("busl", "BUSL-1.1"),
        ("psycopg", "LGPL-3.0-only"),
    ],
)
def test_rejects(name: str, license_text: str) -> None:
    assert evaluate(Record(name, license_text), POLICY) is not None


@pytest.mark.parametrize(
    ("name", "license_text"),
    [
        ("asyncpg", "Apache License, Version 2.0"),
        ("httpx", "BSD-3-Clause"),
        ("paho-mqtt", "EPL-2.0 OR BSD-3-Clause"),
        ("cryptography", "Apache-2.0 OR BSD-3-Clause"),
        ("certifi", "Mozilla Public License 2.0 (MPL 2.0)"),
        ("classifiers", "MIT License; BSD License"),
        ("typing-extensions", "PSF-2.0"),
    ],
)
def test_accepts(name: str, license_text: str) -> None:
    assert evaluate(Record(name, license_text), POLICY) is None


def test_dev_scope_allows_weak_copyleft_and_listed_gpl_tool() -> None:
    assert evaluate(Record("pathspec", "MPL-2.0", scope="dev"), POLICY) is None
    assert evaluate(Record("yamllint", "GPL-3.0-or-later", scope="dev"), POLICY) is None
    assert evaluate(Record("other-gpl-tool", "GPL-3.0-only", scope="dev"), POLICY) is not None
    assert evaluate(Record("yamllint", "GPL-3.0-or-later"), POLICY) is not None


def test_cli_fails_on_negative_records(tmp_path: Path) -> None:
    records = tmp_path / "records.json"
    records.write_text(json.dumps([{"name": "aioimaplib", "license": "GPL-3.0-only"}]))
    assert check_licenses.main(["--records", str(records)]) == 1


def test_cli_fails_without_allowlist(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="allowlist missing"):
        check_licenses.main(["--allowlist", str(tmp_path / "missing.toml")])
