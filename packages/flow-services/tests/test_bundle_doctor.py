"""``flow-doctor --bundle``: the diagnosis of the installed bundle in the stack
(FLO-44-A2, FL-31), without any credential (P33, T58).

It reads the platform catalog the core renders, the halt folder of the core
and the public discovery document of the realm. Each check point prints one
line; the last line sums them up. The realm objects themselves are the core's
(realm sync); the doctor only sees whether the core has published them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from catalog_support import entry, services

from papaia_flow_services import bundle_doctor, directory_report, doctor, names

DISCOVERY = {"issuer": "https://auth.example.org/realms/papaia", "scopes_supported": ["openid"]}


def _console(
    state: str = "running", roles: tuple[str, ...] = names.CATALOG_ROLES
) -> dict[str, Any]:
    return {
        "id": "flow.console",
        "provider": "papaia-flow",
        "version": "0.1.0",
        "kind": "ui",
        "state": state,
        "trust": "platform",
        "title": {"de": "Flow", "en": "Flow"},
        "identity": ["person"],
        "ui": [
            {
                "id": "flow",
                "title": {"de": "Flow", "en": "Flow"},
                "icon": "flow",
                "order": 30,
                "public_url": "https://flow.example.org/",
                "visible_for_roles": list(names.CATALOG_ROLES),
                "opens_in": "same_tab",
            }
        ],
        "roles": [{"name": r, "title": {"de": r, "en": r}} for r in roles],
    }


def _runs(state: str = "running") -> dict[str, Any]:
    return entry(
        "flow.runs",
        provider="papaia-flow",
        kind="rest",
        state=state,
        audience="flow",
        address="http://flow-module-relay:8080/",
        events=[],
    )


def _setup(tmp_path: Path, *entries: dict[str, Any], halt: str | None = None) -> tuple[Path, Path]:
    platform = tmp_path / "platform"
    platform.mkdir()
    (platform / "services.json").write_bytes(services(*entries))
    state = tmp_path / "state"
    state.mkdir()
    if halt is not None:
        (state / "halt.json").write_text(halt, encoding="utf-8")
    _reported(tmp_path, directory_report.FILLED)
    return platform / "services.json", state


def _reported(tmp_path: Path, state: str) -> Path:
    path = tmp_path / "directory.json"
    path.write_text(json.dumps({"state": state, "at": "2026-12-16T10:00:00Z"}), encoding="utf-8")
    return path


def _realm(scopes: list[str]) -> Mapping[str, Any]:
    return {**DISCOVERY, "scopes_supported": scopes}


def _run(catalog: Path, halt: Path, discovery: object) -> list[bundle_doctor.Result]:
    def fetch() -> object:
        if isinstance(discovery, Exception):
            raise discovery
        return discovery

    return bundle_doctor.check(
        catalog=catalog,
        halt_dir=halt,
        discovery=fetch,
        directory_state=halt.parent / "directory.json",
    )


def _failed(results: list[bundle_doctor.Result]) -> dict[str, str]:
    return {r.name: r.detail for r in results if not r.ok}


def test_a_complete_installation_is_green(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs(), halt='{"halted": false}')
    results = _run(catalog, halt, _realm(["openid", names.API_SCOPE]))
    assert [r.name for r in results] == list(bundle_doctor.CHECKS)
    assert _failed(results) == {}
    found = {r.name: r.detail for r in results}
    assert "running" in found["catalog"]
    assert "flow-admin" in found["roles"]


def test_a_missing_catalog_is_reported(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    catalog.unlink()
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert set(failed) == {"catalog", "roles"}
    assert "not readable" in failed["catalog"]


def test_a_catalog_against_the_schema_is_reported(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    catalog.write_text(json.dumps({"format": "papaia.platform-services/1"}), encoding="utf-8")
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert "not valid" in failed["catalog"]


def test_flow_missing_from_the_catalog_is_reported(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _runs())
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert "flow.console" in failed["catalog"]


def test_the_state_the_core_sets_is_shown(tmp_path: Path) -> None:
    # FLO-49-A3: the state comes from the core; stopped is reported, not hidden.
    catalog, halt = _setup(tmp_path, _console("stopped"), _runs("stopped"))
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert "stopped" in failed["catalog"]


def test_an_untrusted_certificate_of_the_realm_is_named_with_its_remedy(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    untrusted = bundle_doctor.UnreachableError(bundle_doctor.UNTRUSTED)
    failed = _failed(_run(catalog, halt, untrusted))
    assert "PAPAIA_FLOW_SSL_CERT_FILE" in failed["realm"]
    assert "OSError" not in failed["realm"]
    # Any other failure keeps the name of its class, never its text.
    other = _failed(_run(catalog, halt, OSError("https://idp.example/secret")))
    assert other["realm"].endswith("(OSError)")


def test_missing_roles_are_named(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(roles=("flow-member",)), _runs())
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert set(failed) == {"roles"}
    assert "flow-admin" in failed["roles"]
    assert "flow-author" in failed["roles"]


def test_a_realm_without_the_scope_of_flow_is_reported(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    failed = _failed(_run(catalog, halt, _realm(["openid"])))
    assert set(failed) == {"realm"}
    assert names.API_SCOPE in failed["realm"]


def test_an_unreachable_realm_is_reported_without_details_of_the_answer(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    failed = _failed(_run(catalog, halt, OSError("connection refused by 10.0.0.1")))
    assert set(failed) == {"realm"}
    assert "not reachable" in failed["realm"]
    assert "10.0.0.1" not in failed["realm"]


@pytest.mark.parametrize("scopes", [None, "aud-flow", [1, 2]])
def test_a_discovery_document_of_another_shape_is_reported(tmp_path: Path, scopes: Any) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    failed = _failed(_run(catalog, halt, {"issuer": "x", "scopes_supported": scopes}))
    assert set(failed) == {"realm"}


def test_an_unreadable_halt_state_is_reported(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs(), halt="{not json")
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert set(failed) == {"halt"}


def test_a_missing_halt_folder_is_reported(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    halt.rmdir()
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert set(failed) == {"halt"}


def test_no_halt_file_means_no_halt(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    assert _failed(_run(catalog, halt, _realm([names.API_SCOPE]))) == {}


def _arguments(catalog: Path, halt: Path) -> list[str]:
    state = halt.parent / "directory.json"
    return [
        "--bundle", "--catalog", str(catalog), "--halt-dir", str(halt),
        "--directory-state", str(state), "--realm", "papaia",
    ]  # fmt: skip


def test_an_installation_without_the_directory_client_is_green_with_a_note(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The platform does not create the client: the administrator reads what is
    missing and where the README says how to set it up, without the log."""
    catalog, halt = _setup(tmp_path, _console(), _runs())
    _reported(tmp_path, directory_report.NO_ACCOUNT)
    monkeypatch.setattr(
        bundle_doctor, "fetch_discovery", lambda *_: lambda: _realm([names.API_SCOPE])
    )
    assert doctor.main(_arguments(catalog, halt)) == 0
    lines = capsys.readouterr().out.splitlines()
    (line,) = [x for x in lines if " directory: " in x]
    assert line.startswith("NOTE  directory: no client flow-directory")
    for part in ("notifications reach nobody", "deputy", '"Person directory"', "10:00:00Z"):
        assert part in line
    assert (
        lines[-1] == f"OK    bundle: all {len(bundle_doctor.CHECKS)} checks passed, 1 with a note"
    )


def test_a_failing_reconciliation_is_an_error(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    _reported(tmp_path, directory_report.FAILING)
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert set(failed) == {"directory"}
    assert "log of flow-control" in failed["directory"]


def test_before_the_first_round_the_directory_is_a_note(tmp_path: Path) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    (tmp_path / "directory.json").unlink()
    (found,) = [r for r in _run(catalog, halt, _realm([names.API_SCOPE])) if r.name == "directory"]
    assert found.ok
    assert found.note


@pytest.mark.parametrize("text", ["{", "[]", '{"state": "other"}', "x" * 5000])
def test_a_report_of_another_form_is_an_error(tmp_path: Path, text: str) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    (tmp_path / "directory.json").write_text(text, encoding="utf-8")
    failed = _failed(_run(catalog, halt, _realm([names.API_SCOPE])))
    assert set(failed) == {"directory"}


def test_the_command_prints_one_line_per_check_and_a_summary(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    monkeypatch.setattr(bundle_doctor, "fetch_discovery", lambda *_: lambda: _realm(["openid"]))
    code = doctor.main(_arguments(catalog, halt))
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert len(lines) == len(bundle_doctor.CHECKS) + 1
    assert lines[-1] == f"ERROR bundle: 1 of {len(bundle_doctor.CHECKS)} checks failed"
    assert [line.split()[0] for line in lines[:-1]] == ["OK", "OK", "ERROR", "OK", "OK"]


def test_the_command_is_green_on_a_complete_installation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, halt = _setup(tmp_path, _console(), _runs())
    monkeypatch.setattr(
        bundle_doctor, "fetch_discovery", lambda *_: lambda: _realm([names.API_SCOPE])
    )
    code = doctor.main(_arguments(catalog, halt))
    assert code == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last == f"OK    bundle: all {len(bundle_doctor.CHECKS)} checks passed"


def test_the_bundle_check_takes_no_token_file() -> None:
    with pytest.raises(SystemExit):
        doctor.main(["--bundle", "--admin-token-file", "/x", "--realm", "papaia"])
