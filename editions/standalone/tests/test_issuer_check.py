"""The check of an external issuer before the installation (FLO-18-A4)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

EDITION = Path(__file__).resolve().parent.parent
ISSUER = "https://id.example.org/realms/works"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("issuer_check", EDITION / "idp/issuer_check.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


issuer_check = _module()


def _document(**changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "issuer": ISSUER,
        "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
        "grant_types_supported": ["authorization_code", EXCHANGE],
    }
    document.update(changes)
    return document


def _fetch(document: Any, seen: list[str] | None = None) -> Any:
    def fetch(url: str) -> bytes:
        if seen is not None:
            seen.append(url)
        return json.dumps(document).encode()

    return fetch


def test_a_fitting_issuer_names_its_address_and_the_token_exchange() -> None:
    seen: list[str] = []
    found = issuer_check.check(ISSUER, _fetch(_document(), seen))
    assert found == ("https://id.example.org", True)
    assert seen == [f"{ISSUER}/.well-known/openid-configuration"]
    port = issuer_check.check(
        "https://id.example.org:8443",
        _fetch(
            {
                "issuer": "https://id.example.org:8443",
                "token_endpoint": "https://id.example.org:8443/token",
                "jwks_uri": "https://id.example.org:8443/keys",
            }
        ),
    )
    assert port == ("https://id.example.org:8443", False)


def test_a_provider_without_the_grant_has_no_token_exchange() -> None:
    document = _document(grant_types_supported=["authorization_code", "client_credentials"])
    assert issuer_check.check(ISSUER, _fetch(document))[1] is False


@pytest.mark.parametrize(
    ("document", "code"),
    [
        (_document(issuer="https://id.example.org/realms/other"), 11),
        (_document(issuer=ISSUER + "/"), 11),
        (["not", "an", "object"], 11),
        (_document(**{"token_endpoint": "https://tokens.example.net/token"}), 12),
        (_document(jwks_uri="http://id.example.org/certs"), 12),
        (_document(jwks_uri=None), 12),
        (_document(grant_types_supported="all"), 11),
    ],
)
def test_a_document_that_does_not_fit_is_refused(document: Any, code: int) -> None:
    with pytest.raises(issuer_check.IssuerError) as failure:
        issuer_check.check(ISSUER, _fetch(document))
    assert failure.value.code == code


def test_an_issuer_that_does_not_answer_is_unreachable() -> None:
    def fetch(url: str) -> bytes:
        raise OSError("connection refused")

    with pytest.raises(issuer_check.IssuerError) as failure:
        issuer_check.check(ISSUER, fetch)
    assert failure.value.code == 10
    with pytest.raises(issuer_check.IssuerError) as broken:
        issuer_check.check(ISSUER, lambda url: b"<html>")
    assert broken.value.code == 11


@pytest.mark.parametrize(
    "issuer",
    [
        "http://id.example.org/realms/works",
        "https://id.example.org/realms/works?x=1",
        "https://id.example.org/realms/works#x",
        "https://user:pw@id.example.org/",
        "https:///realms",
        "https://id.example.org:99999",
        "https://" + "a" * 2050,
    ],
)
def test_the_issuer_is_checked_before_it_is_called(issuer: str) -> None:
    seen: list[str] = []
    with pytest.raises(issuer_check.IssuerError) as failure:
        issuer_check.check(issuer, _fetch(_document(), seen))
    assert failure.value.code == 2
    assert seen == []


def test_the_program_prints_two_lines_and_the_exit_status(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert issuer_check.main(["--issuer", ISSUER], _fetch(_document())) == 0
    assert capsys.readouterr().out == "origin=https://id.example.org\ntoken_exchange=yes\n"
    wrong = _fetch(_document(issuer="https://elsewhere.example.org"))
    assert issuer_check.main(["--issuer", ISSUER], wrong) == 11
    assert capsys.readouterr().out == ""
