"""Flow's clients and scopes follow the platform naming register (RE-01, RE-57, FLO-35).

``make check-names`` checks the same names against the register of the kit.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from test_oidc import ISSUER

from papaia_flow_services import names, wiring
from papaia_flow_services.exchange import KeycloakExchange


def test_flow_has_four_clients_and_only_its_api_is_an_audience() -> None:
    assert names.CLIENTS == ("flow", "flow-engine", "flow-console", "flow-cli")
    assert names.API == "flow"
    assert names.ENGINE == "flow-engine"
    assert names.API_SCOPE == "aud-flow"
    assert names.check_audience("provider-sql") == "provider-sql"
    assert set(names.NEVER_AUDIENCE_SCOPES.values()) == names.NEVER_AUDIENCE


@pytest.mark.parametrize("client", ["flow-engine", "flow-console", "flow-cli"])
def test_an_exchanging_or_sign_in_client_is_never_an_audience(client: str) -> None:
    # Separation rule (ISB-P01, RE-57): no scope aud-flow-engine and the like.
    with pytest.raises(ValueError, match="never an audience"):
        names.check_audience(client)


def test_one_audience_at_a_time() -> None:
    with pytest.raises(TypeError):
        names.check_audience(["flow", "provider-sql"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "flow"),
    [
        ("flow", True),
        ("flow-engine", True),
        ("flow-dev-cli", True),
        ("flow-sa-demo", True),
        ("svc-flow-events", True),
        ("papaia-flow-mcp-chat", True),
        ("flowx", False),
        ("librechat", False),
        ("papaia-studio-gateway", False),
        ("svc-studio-notify", False),
    ],
)
def test_flow_clients_are_recognised_by_name(name: str, flow: bool) -> None:
    assert names.is_flow_client(name) is flow


def _env(tmp_path: Path) -> dict[str, str]:
    pem = tmp_path / "engine.pem"
    key = ec.generate_private_key(ec.SECP256R1())
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return {
        "FLOW_IDP_TOKEN_URL": "https://idp/token",
        "FLOW_IDP_CLIENT_KEY": str(pem),
        "FLOW_OIDC_ISSUER": ISSUER,
        "FLOW_OIDC_JWKS_URL": "https://idp/keys",
    }


def test_the_engine_exchanges_and_the_api_audience_is_not_the_exchanging_client(
    tmp_path: Path,
) -> None:
    source = wiring.keycloak_step_tokens(_env(tmp_path))
    assert isinstance(source, KeycloakExchange)
    assert source.platform_scopes is False
    suite = wiring.keycloak_step_tokens(_env(tmp_path) | {"PAPAIA_MODE": "suite"})
    assert isinstance(suite, KeycloakExchange)
    assert suite.platform_scopes is True
    assert source.client_id == "flow-engine"
    with pytest.raises(ValueError, match="separation"):
        wiring.keycloak_step_tokens(_env(tmp_path) | {"FLOW_IDP_CLIENT_ID": "flow"})
    with pytest.raises(ValueError, match="separation"):
        wiring.keycloak_step_tokens(
            _env(tmp_path) | {"FLOW_IDP_CLIENT_ID": "x-api", "FLOW_OIDC_AUDIENCE": "x-api"}
        )


@pytest.mark.parametrize("client", ["flow-console", "flow-cli"])
def test_only_the_engine_exchanges_for_the_steps(tmp_path: Path, client: str) -> None:
    """flow-console exchanges its own tokens to the task sources only, flow-cli
    never: neither may exchange for the steps of a run (RE-01, RE-97)."""
    with pytest.raises(ValueError, match="separation"):
        wiring.keycloak_step_tokens(_env(tmp_path) | {"FLOW_IDP_CLIENT_ID": client})
