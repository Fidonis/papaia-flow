"""The conformance suite finds every built-in violation of the reference
provider (AR-60) and passes the shipped providers."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import httpx
import pytest

from papaia_flow_contract.context import ContextAssertions, ContextVerifier, jwks_keys
from papaia_flow_providers import files, standins
from papaia_flow_sdk import badprovider, conformance
from papaia_flow_sdk.conformance import Target, run_suite

REFERENCE = Target(
    action="echo",
    input={"value": "v-{n}"},
    invalid_input={"nothing": 1},
    trigger="items",
)


CASCADE = {"position_size": {"poll_resume"}, "unstable_ids": {"poll_resume"}}


def _suite(app: object, target: Target, levels: list[str]) -> conformance.Report:
    async def go() -> conformance.Report:
        transport = httpx.ASGITransport(app=app)  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=transport, base_url="http://provider") as http:
            return await run_suite(http, target, levels)

    return asyncio.run(go())


def test_correct_reference_provider_passes_all_checks() -> None:
    report = _suite(badprovider.create_app(), REFERENCE, ["core", "pull"])
    assert report.passed, [r for r in report.results if not r.passed]
    assert {r.name for r in report.results} == set(badprovider.VIOLATIONS.values())
    body = report.as_dict()
    assert body["digest"].startswith("sha256:")


@pytest.mark.parametrize(("violation", "check"), sorted(badprovider.VIOLATIONS.items()))
def test_every_violation_is_found(violation: str, check: str) -> None:
    report = _suite(badprovider.create_app({violation}), REFERENCE, ["core", "pull"])
    assert check in report.failed(), report.results
    # Each fault is found by its own check. Two faults necessarily also break
    # paging from the marker; nothing else fails along.
    assert report.failed() - {check} <= CASCADE.get(violation, set()), report.failed()


def test_all_violations_at_once() -> None:
    report = _suite(
        badprovider.create_app(set(badprovider.VIOLATIONS)), REFERENCE, ["core", "pull"]
    )
    assert report.failed() == set(badprovider.VIOLATIONS.values())


def test_unknown_violation() -> None:
    with pytest.raises(ValueError, match="unknown"):
        badprovider.create_app({"nope"})


def _files_root(tmp_path: Path) -> Path:
    inbox = tmp_path / "in"
    inbox.mkdir()
    past = time.time() - 60
    for i in range(3):
        f = inbox / f"f{i}.txt"
        f.write_text(str(i))
        os.utime(f, (past + i, past + i))
    return tmp_path


FILES = Target(
    action="write_file",
    input={"path": "out/{n}.txt", "text": "x"},
    invalid_input={"path": 5},
    trigger="new_file",
    trigger_config={"directory": "in", "settle_s": 0},
)


def test_files_provider_passes_core_and_pull(tmp_path: Path) -> None:
    report = _suite(files.create_app(_files_root(tmp_path)), FILES, ["core", "pull"])
    assert report.passed, [r for r in report.results if not r.passed]


FILES_MOVE = Target(
    action="move_file",
    input={"from": "in/f0.txt", "to": "moved/f0.txt"},
    invalid_input={"from": 5},
)


def test_files_move_file_passes_core(tmp_path: Path) -> None:
    report = _suite(files.create_app(_files_root(tmp_path)), FILES_MOVE, ["core"])
    assert report.passed, [r for r in report.results if not r.passed]
    assert (tmp_path / "moved" / "f0.txt").read_text() == "0"
    assert not (tmp_path / "in" / "f0.txt").exists()


def test_sql_stand_in_passes_core(tmp_path: Path) -> None:
    target = Target(action="query", input={"statement": "SELECT {n}"}, invalid_input={})
    report = _suite(standins.create_app(tmp_path), target, ["core"])
    assert report.passed, [r for r in report.results if not r.passed]


def test_levels_select_checks() -> None:
    report = _suite(badprovider.create_app(), Target(), ["core"])
    assert {r.name for r in report.results} == {"manifest_valid", "health", "connection_check"}


def test_transport_errors_are_reported() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    async def go() -> conformance.Report:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(broken), base_url="http://x"
        ) as http:
            return await run_suite(http, Target(), ["core"])

    report = asyncio.run(go())
    assert not report.passed
    assert all("ConnectError" in r.detail for r in report.results)


def test_non_json_answer_fails_the_check() -> None:
    def text(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="hello")

    async def go() -> conformance.Report:
        async with httpx.AsyncClient(transport=httpx.MockTransport(text), base_url="http://x") as h:
            return await run_suite(h, Target(action="a", input={}), ["core"])

    report = asyncio.run(go())
    assert "idempotency" in report.failed()


def test_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    app = badprovider.create_app({"health"})
    real = httpx.AsyncClient

    def client(**kw: object) -> httpx.AsyncClient:
        kw.pop("timeout", None)
        return real(transport=httpx.ASGITransport(app=app), **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", client)
    code = conformance.main(
        [
            "http://provider",
            "--level",
            "core",
            "--action",
            "echo",
            "--input",
            '{"value": "{n}"}',
            "--invalid-input",
            "{}",
        ]
    )
    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert [r["name"] for r in report["results"] if not r["passed"]] == ["health"]


# -- level context (ADR 0056): an OIDC resource must enforce the assertion ------------


def _context_target() -> tuple[Target, ContextVerifier]:
    from cryptography.hazmat.primitives.asymmetric import ec  # noqa: PLC0415

    signer = ContextAssertions(ec.generate_private_key(ec.SECP256R1()), "t1", "urn:conf", "t")
    verifier = ContextVerifier("urn:conf", "provider-sql", jwks_keys(signer.jwks()))
    target = Target(
        action="query",
        input={"statement": "SELECT {n}"},
        invalid_input={},
        context=signer,
        context_audience="provider-sql",
    )
    return target, verifier


def test_enforcing_stand_in_passes_core_and_context(tmp_path: Path) -> None:
    target, verifier = _context_target()
    app = standins.create_app(tmp_path, context=verifier)  # enforce is the default
    report = _suite(app, target, ["core", "context"])
    assert report.passed, [r for r in report.results if not r.passed]
    assert {r.name for r in report.results if r.level == "context"} == {
        "context_missing",
        "context_token_binding",
        "context_replay",
    }


@pytest.mark.parametrize("mode", ["log", "off"])
def test_stand_in_that_does_not_enforce_fails_context(tmp_path: Path, mode: str) -> None:
    target, verifier = _context_target()
    app = standins.create_app(tmp_path, context=verifier, context_mode=mode)
    report = _suite(app, target, ["context"])
    assert report.failed() == {"context_missing", "context_token_binding", "context_replay"}


def test_cli_refuses_level_context_without_key() -> None:
    with pytest.raises(SystemExit):
        conformance.main(["http://127.0.0.1:1", "--level", "context"])
