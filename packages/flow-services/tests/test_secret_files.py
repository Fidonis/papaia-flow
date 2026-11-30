"""Secrets reach a process as files, never as environment values (FLO-53-A1).

A delivery names the file in ``<NAME>_FILE``; the process reads it at its
start. The database password of ``FLOW_DSN`` comes from
``FLOW_DSN_PASSWORD_FILE``. No error text carries a value.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from papaia_flow_services import secret_files
from papaia_flow_services.secret_files import SecretFileError

VALUE = "file-value-for-the-test"  # noqa: S105 - test value


def _file(tmp_path: Path, text: str, name: str = "value") -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_a_secret_named_by_its_file_is_read(tmp_path: Path) -> None:
    env = {"FLOW_CONNECT_CLIENT_SECRET_FILE": str(_file(tmp_path, VALUE + "\n"))}
    secret_files.apply(env)
    assert env["FLOW_CONNECT_CLIENT_SECRET"] == VALUE


def test_a_missing_optional_secret_file_leaves_the_secret_unset(tmp_path: Path) -> None:
    """Compose mounts no file for an empty secret; the setting stays off."""
    env = {"FLOW_CONNECT_CLIENT_SECRET_FILE": str(tmp_path / "absent")}
    secret_files.apply(env)
    assert "FLOW_CONNECT_CLIENT_SECRET" not in env


def test_value_and_file_together_are_refused(tmp_path: Path) -> None:
    env = {
        "FLOW_CONNECT_CLIENT_SECRET": VALUE,
        "FLOW_CONNECT_CLIENT_SECRET_FILE": str(_file(tmp_path, VALUE)),
    }
    with pytest.raises(SecretFileError) as caught:
        secret_files.apply(env)
    assert VALUE not in str(caught.value)


def test_the_dsn_password_comes_from_its_file(tmp_path: Path) -> None:
    password = "p@ss/wo:rd%"  # noqa: S105 - characters a URL must escape
    env = {
        "FLOW_DSN": "postgresql://flow_api@flow-db:5432/flow?sslmode=verify-full",
        "FLOW_DSN_PASSWORD_FILE": str(_file(tmp_path, password)),
    }
    secret_files.apply(env)
    assert env["FLOW_DSN"] == (
        "postgresql://flow_api:p%40ss%2Fwo%3Ard%25@flow-db:5432/flow?sslmode=verify-full"
    )
    assert "FLOW_DSN_PASSWORD_FILE" in env


def test_the_dsn_password_file_works_with_several_hosts(tmp_path: Path) -> None:
    env = {
        "FLOW_DSN": "postgres://flow_owner@db1:5432,db2:5432/flow",
        "FLOW_DSN_PASSWORD_FILE": str(_file(tmp_path, "abc")),
    }
    secret_files.apply(env)
    assert env["FLOW_DSN"] == "postgres://flow_owner:abc@db1:5432,db2:5432/flow"


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql://flow_api:inline@flow-db:5432/flow",  # a second password
        "postgresql://flow-db:5432/flow",  # no role
        "mysql://flow_api@flow-db/flow",  # not PostgreSQL
    ],
)
def test_a_dsn_the_password_file_cannot_complete_is_refused(tmp_path: Path, dsn: str) -> None:
    env = {"FLOW_DSN": dsn, "FLOW_DSN_PASSWORD_FILE": str(_file(tmp_path, VALUE))}
    with pytest.raises(SecretFileError) as caught:
        secret_files.apply(env)
    assert VALUE not in str(caught.value)
    assert env["FLOW_DSN"] == dsn


def test_a_missing_dsn_password_file_stops_the_start(tmp_path: Path) -> None:
    env = {
        "FLOW_DSN": "postgresql://flow_api@flow-db:5432/flow",
        "FLOW_DSN_PASSWORD_FILE": str(tmp_path / "absent"),
    }
    with pytest.raises(SecretFileError, match="FLOW_DSN_PASSWORD_FILE"):
        secret_files.apply(env)


@pytest.mark.parametrize("text", ["", "\n", "a\nb", "x" * (secret_files.MAX_BYTES + 1)])
def test_empty_multi_line_or_oversized_files_are_refused(tmp_path: Path, text: str) -> None:
    env = {"FLOW_CONNECT_CLIENT_SECRET_FILE": str(_file(tmp_path, text))}
    with pytest.raises(SecretFileError) as caught:
        secret_files.apply(env)
    assert "FLOW_CONNECT_CLIENT_SECRET_FILE" in str(caught.value)
    assert "FLOW_CONNECT_CLIENT_SECRET" not in env


def test_a_directory_is_no_secret_file(tmp_path: Path) -> None:
    env = {"FLOW_CONNECT_CLIENT_SECRET_FILE": str(tmp_path)}
    with pytest.raises(SecretFileError):
        secret_files.apply(env)


def test_nothing_named_nothing_changes() -> None:
    env = {"FLOW_DSN": "postgresql://flow_api:inline@flow-db:5432/flow"}
    secret_files.apply(env)
    assert env == {"FLOW_DSN": "postgresql://flow_api:inline@flow-db:5432/flow"}
