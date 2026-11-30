"""Adapters selected by kind, built in or named by an entry point (ADR 0109).

The core never asks which edition runs: a setting names a kind, the kind is
a built-in adapter or an entry point ``<port>.<kind>`` of the group
``papaia_flow.adapters``. Anything else refuses the start.
"""

from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import EntryPoint, EntryPoints
from pathlib import Path
from typing import Any

import pytest
from adapter_support import FakeReader, FakeTokens, fake_reader, fake_tokens
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_services import adapters, wiring
from papaia_flow_services.adapters import GROUP, AdapterError
from papaia_flow_services.exchange import KeycloakExchange
from papaia_flow_services.secret_store import BuiltinSecrets

ISSUER = "https://idp.example/realms/ops"
NO_BUILTINS: dict[str, Callable[..., Any]] = {}


def _points(*names: tuple[str, str]) -> Any:
    eps = EntryPoints(EntryPoint(name, value, GROUP) for name, value in names)

    def select(**params: Any) -> EntryPoints:
        return eps.select(**params)

    return select


@pytest.fixture
def none_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapters, "entry_points", _points())


def test_default_kinds_are_the_platform_adapters() -> None:
    assert adapters.kind_of({}, "step_tokens") == "keycloak"
    assert adapters.kind_of({}, "directory_reader") == "keycloak"
    assert adapters.kind_of({}, "secret_store") == "builtin"
    assert adapters.kind_of({"FLOW_STEP_TOKENS": " "}, "step_tokens") == "keycloak"
    assert adapters.kind_of({"FLOW_STEP_TOKENS": "oidc"}, "step_tokens") == "oidc"


@pytest.mark.parametrize("kind", ["Keycloak", "a b", "../x", "x" * 65, "a:b"])
def test_malformed_kind_refuses_the_start(kind: str) -> None:
    with pytest.raises(AdapterError, match="FLOW_STEP_TOKENS"):
        adapters.kind_of({"FLOW_STEP_TOKENS": kind}, "step_tokens")


def test_unknown_port_is_a_programming_error() -> None:
    with pytest.raises(KeyError):
        adapters.kind_of({}, "licence")


def test_built_in_kind_is_used(none_installed: None) -> None:
    def builtin(env: dict[str, str]) -> str:
        return "built-in"

    assert adapters.load("step_tokens", "keycloak", {"keycloak": builtin}) is builtin


def test_unknown_kind_refuses_the_start(none_installed: None) -> None:
    with pytest.raises(AdapterError, match="no adapter 'oidc' for step_tokens"):
        adapters.load("step_tokens", "oidc", {"keycloak": fake_tokens})


def test_entry_point_is_loaded_by_port_and_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        adapters,
        "entry_points",
        _points(
            ("step_tokens.oidc", "adapter_support:fake_tokens"),
            ("directory_reader.oidc", "adapter_support:fake_reader"),
        ),
    )
    assert adapters.load("step_tokens", "oidc", NO_BUILTINS) is fake_tokens
    assert adapters.load("directory_reader", "oidc", NO_BUILTINS) is fake_reader


def test_entry_point_cannot_replace_a_built_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        adapters, "entry_points", _points(("step_tokens.keycloak", "adapter_support:fake_tokens"))
    )
    with pytest.raises(AdapterError, match="built-in"):
        adapters.load("step_tokens", "keycloak", {"keycloak": fake_tokens})


def test_two_entry_points_of_one_kind_refuse_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        adapters,
        "entry_points",
        _points(
            ("step_tokens.oidc", "adapter_support:fake_tokens"),
            ("step_tokens.oidc", "adapter_support:fake_reader"),
        ),
    )
    with pytest.raises(AdapterError, match="more than one"):
        adapters.load("step_tokens", "oidc", NO_BUILTINS)


def test_entry_point_that_does_not_load_refuses_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        adapters, "entry_points", _points(("step_tokens.oidc", "no_such_module_x:f"))
    )
    with pytest.raises(AdapterError, match="cannot be loaded"):
        adapters.load("step_tokens", "oidc", NO_BUILTINS)


# -- through the wiring ---------------------------------------------------------------------


def _pem(path: Path) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(path)


def _idp_env(tmp_path: Path) -> dict[str, str]:
    return {
        "FLOW_IDP_TOKEN_URL": "https://idp.example/token",
        "FLOW_IDP_CLIENT_KEY": _pem(tmp_path / "client.pem"),
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_OIDC_JWKS_URL": "https://idp.example/keys",
    }


def test_wiring_defaults_to_keycloak_step_tokens(tmp_path: Path, none_installed: None) -> None:
    assert isinstance(wiring.step_tokens(_idp_env(tmp_path)), KeycloakExchange)


def test_wiring_loads_step_tokens_of_another_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        adapters, "entry_points", _points(("step_tokens.oidc", "adapter_support:fake_tokens"))
    )
    env = _idp_env(tmp_path) | {"FLOW_STEP_TOKENS": "oidc"}
    source = wiring.step_tokens(env)
    assert isinstance(source, FakeTokens)
    assert source.env == env


def test_wiring_refuses_an_unknown_kind(tmp_path: Path, none_installed: None) -> None:
    env = _idp_env(tmp_path) | {"FLOW_STEP_TOKENS": "oidc"}
    with pytest.raises(AdapterError):
        wiring.step_auth(env, None)
    with pytest.raises(AdapterError):
        wiring.secret_store({"FLOW_SECRET_STORE": "vault"}, object())


def test_wiring_refuses_an_adapter_without_the_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        adapters, "entry_points", _points(("step_tokens.odd", "adapter_support:not_a_token_source"))
    )
    with pytest.raises(AdapterError, match="StepTokenSource"):
        wiring.step_tokens(_idp_env(tmp_path) | {"FLOW_STEP_TOKENS": "odd"})


def test_wiring_loads_a_directory_reader_of_another_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        adapters, "entry_points", _points(("directory_reader.oidc", "adapter_support:fake_reader"))
    )
    env = {"FLOW_DIRECTORY_SOURCE": "scim", "FLOW_DIRECTORY_READER": "oidc"}
    directory, reader, interval = wiring.directory_parts(env, object())
    assert directory is not None
    assert directory.source == "scim"
    assert isinstance(reader, FakeReader)
    assert interval == 300.0


def test_builtin_secret_store_stays_the_default(tmp_path: Path, none_installed: None) -> None:
    keys = tmp_path / "keys"
    keys.mkdir()
    (keys / "k1.key").write_bytes(b"k" * 32)
    (keys / "k1.key").chmod(0o600)
    env = {"FLOW_SECRET_KEYS": str(keys), "FLOW_SECRET_ACTIVE_KID": "k1"}
    assert isinstance(wiring.secret_store(env, object()), BuiltinSecrets)
    assert wiring.secret_store({}, object()) is None
