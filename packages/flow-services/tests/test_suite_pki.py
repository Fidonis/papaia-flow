"""Consumer of the suite PKI (contract papaia.platform-pki/1, ADR 0128)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from papaia_flow_services import suite_pki


def _dir(tmp_path: Path, generation: str = "1") -> Path:
    for name in ("ca.crt", "tls.crt", "tls.key"):
        (tmp_path / name).write_text("x")
    (tmp_path / "generation").write_text(generation + "\n")
    return tmp_path


def test_without_the_setting_there_is_no_suite_pki() -> None:
    assert suite_pki.from_env({}) is None
    assert suite_pki.from_env({suite_pki.ENV: " "}) is None


def test_the_service_names_the_files_it_needs(tmp_path: Path) -> None:
    tls = suite_pki.from_env({suite_pki.ENV: str(_dir(tmp_path))})
    assert tls is not None
    assert tls.require("ca.crt", "tls.crt", "tls.key") is tls
    assert (tls.ca, tls.cert, tls.key) == (
        tmp_path / "ca.crt",
        tmp_path / "tls.crt",
        tmp_path / "tls.key",
    )
    assert tls.generation() == "1"


def test_a_missing_file_stops_the_start(tmp_path: Path) -> None:
    tls = suite_pki.ServiceTls(_dir(tmp_path))
    with pytest.raises(suite_pki.SuitePkiError, match="client.key"):
        tls.require("ca.crt", "client.key")
    with pytest.raises(ValueError, match="unknown"):
        tls.require("root.key")


def test_a_new_generation_restarts_the_process_once(tmp_path: Path) -> None:
    tls = suite_pki.ServiceTls(_dir(tmp_path))
    calls: list[str] = []

    async def scenario() -> None:
        task = asyncio.create_task(
            suite_pki.watch_generation(tls, lambda: calls.append("restart"), 0.01)
        )
        await asyncio.sleep(0.05)
        assert calls == []  # same generation, nothing happens
        (tmp_path / "generation").write_text("2\n")
        await asyncio.wait_for(task, 1)

    asyncio.run(scenario())
    assert calls == ["restart"]


def test_a_generation_being_written_is_not_a_change(tmp_path: Path) -> None:
    tls = suite_pki.ServiceTls(_dir(tmp_path))
    (tmp_path / "generation").unlink()
    assert tls.generation() is None
