"""Signing secrets of add-on events that the platform core provisions (ADR 0184)."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from papaia_flow_services import event_secrets, links

A = base64.b64encode(b"a" * 32).decode()
B = base64.b64encode(b"b" * 32).decode()
UNTIL = 1_800_000_000


def test_one_link_with_its_secret() -> None:
    found, problems = event_secrets.parse(f"paperless-documents:{A}")
    assert problems == []
    assert found == {"paperless-documents": event_secrets.Provisioned(b"a" * 32)}
    assert found["paperless-documents"].secrets(UNTIL) == (b"a" * 32,)


def test_the_previous_secret_counts_until_the_window_ends() -> None:
    found, problems = event_secrets.parse(f"paperless-documents:{B}:{A}:{UNTIL};other:{A}")
    assert problems == []
    rotated = found["paperless-documents"]
    assert rotated.secrets(UNTIL - 1) == (b"b" * 32, b"a" * 32)
    assert rotated.secrets(UNTIL) == (b"b" * 32,)
    assert found["other"].secrets(0) == (b"a" * 32,)


def test_empty_means_no_link() -> None:
    assert event_secrets.parse("") == ({}, [])
    assert event_secrets.parse(" ; ") == ({}, [])


@pytest.mark.parametrize(
    ("value", "problem"),
    [
        (f"Paperless:{A}", "item 1: no link name"),
        (f"paperless-documents:{A[:-4]}", "link paperless-documents has no valid secret"),
        ("paperless-documents:" + base64.b64encode(b"a" * 16).decode(), "has no valid secret"),
        (f"paperless-documents:{A}:{B}", "has no valid secret"),
        (f"paperless-documents:{A}:{B}:soon", "has no valid secret"),
        (
            f"paperless-documents:{A};paperless-documents:{B}",
            "item 2: link paperless-documents named twice",
        ),
    ],
)
def test_a_malformed_item_is_left_out_and_named_without_its_value(value: str, problem: str) -> None:
    found, problems = event_secrets.parse(value)
    assert len(problems) == 1
    assert problem in problems[0]
    assert A not in problems[0] and B not in problems[0]
    # Only the first of a doubled link counts.
    assert found in ({}, {"paperless-documents": event_secrets.Provisioned(b"a" * 32)})


def test_too_many_links_are_refused_whole() -> None:
    value = ";".join(f"l{n}:{A}" for n in range(event_secrets.ITEMS_MAX + 1))
    found, problems = event_secrets.parse(value)
    assert found == {}
    assert problems == [f"{event_secrets.VARIABLE}: more than {event_secrets.ITEMS_MAX} links"]


class _NoStore:
    async def read(self, *_args: Any) -> Any:  # pragma: no cover - must not be asked
        raise AssertionError("the stored secret of a provisioned link is not read")


def test_a_provisioned_secret_replaces_the_stored_one() -> None:
    found, _ = event_secrets.parse(f"paperless-documents:{B}:{A}:{UNTIL}")
    now = [UNTIL - 10.0]
    registry = links.Links(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        _NoStore(),  # type: ignore[arg-type]
        provisioned=lambda: found,
        clock=lambda: now[0],
    )
    assert asyncio.run(registry.signing_secrets("paperless-documents")) == (b"b" * 32, b"a" * 32)
    now[0] = UNTIL
    assert asyncio.run(registry.signing_secrets("paperless-documents")) == (b"b" * 32,)


def test_a_link_the_core_does_not_provision_keeps_the_stored_secret() -> None:
    found, _ = event_secrets.parse(f"paperless-documents:{A}")
    registry = links.Links(None, None, None, provisioned=lambda: found)  # type: ignore[arg-type]
    # Without a store: no stored secret, as before.
    assert asyncio.run(registry.signing_secrets("crm")) == ()


def _write(path: Path, value: str) -> None:
    # As flow-pki-init does: a new file moved in place.
    new = path.with_name(path.name + ".new")
    new.write_bytes(value.encode("ascii"))
    new.chmod(0o600)
    os.replace(new, path)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_the_file_is_read_again_when_a_start_writes_it_anew(tmp_path: Path) -> None:
    path = tmp_path / "event-secrets"
    read = event_secrets.SecretsFile(path)
    assert read() == {}
    _write(path, f"paperless-documents:{A}")
    assert read()["paperless-documents"].current == b"a" * 32
    _write(path, f"paperless-documents:{B}:{A}:{UNTIL}")
    assert read()["paperless-documents"].previous == b"a" * 32
    path.unlink()
    assert read() == {}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes and links")
def test_a_link_or_a_file_others_may_write_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    _write(target, f"paperless-documents:{A}")
    path = tmp_path / "event-secrets"
    path.symlink_to(target)
    assert event_secrets.SecretsFile(path)() == {}
    path.unlink()
    _write(path, f"paperless-documents:{A}")
    path.chmod(0o620)
    assert event_secrets.SecretsFile(path)() == {}


class _Stored:
    """A secret store with the secrets `flow link secret` keeps for one link."""

    def __init__(self, link: str) -> None:
        self.link = link

    async def read(self, connection: str, name: str) -> Any:
        if connection != links.SECRET_CONNECTION + self.link:
            raise links.SecretError("unknown")
        value = {"signing": B, "signing_previous": A}[name]
        return type("Read", (), {"value": value})()


def test_without_the_file_of_an_older_core_the_stored_secret_counts(tmp_path: Path) -> None:
    # A core below generation 23 renders no FLOW_EVENT_SECRETS: flow-pki-init writes no
    # file, and the secret of `flow link secret` counts as before.
    registry = links.Links(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        _Stored("archive"),  # type: ignore[arg-type]
        provisioned=event_secrets.SecretsFile(tmp_path / "event-secrets"),
    )
    assert asyncio.run(registry.signing_secrets("archive")) == (b"b" * 32, b"a" * 32)
    # Only a delivered secret replaces it.
    _write(tmp_path / "event-secrets", f"archive:{A}")
    if sys.platform != "win32":
        assert asyncio.run(registry.signing_secrets("archive")) == (b"a" * 32,)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes")
def test_a_link_the_file_does_not_name_keeps_the_stored_secret(tmp_path: Path) -> None:
    _write(tmp_path / "event-secrets", f"paperless-documents:{A}")
    registry = links.Links(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        _Stored("archive"),  # type: ignore[arg-type]
        provisioned=event_secrets.SecretsFile(tmp_path / "event-secrets"),
    )
    assert asyncio.run(registry.signing_secrets("paperless-documents")) == (b"a" * 32,)
    assert asyncio.run(registry.signing_secrets("archive")) == (b"b" * 32, b"a" * 32)
