"""The console is the one decision client of the add-on (SE-48 b, FLO-09, FLO-10-A4).

Static checks, no container needed: the manifest declares ``flow-console`` as
the only client that may ask for ``flow:approval.decide`` (the realm sync of
the core reads it), the realm setup that stands in for it outside the stack
names the same client and registers it, and flow-pki-init hands the public
half of the console's key to that setup. The console asks for the scope for
one decision only (ADR 0147).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract_core.context import ContextAssertions
from papaia_flow_services import console, decision_clients, idp_setup, names

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
SETUP = ADDON / "integration" / "papaia-flow" / "idp-setup.toml"
DEV = ROOT / "deploy" / "compose" / "dev"
PKI_INIT = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text()


def test_the_manifest_declares_the_console_as_the_one_decision_client() -> None:
    assert MANIFEST["decision_clients"] == [names.CONSOLE]
    # The client the manifest registers a key for is the one that decides.
    assert names.CONSOLE in [entry["client"] for entry in MANIFEST["client_keys"]]


def _public_jwks(folder: Path, name: str) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    jwks = ContextAssertions(key, name, "", "").jwks()
    (folder / name).parent.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(jwks), "utf-8")


def test_the_realm_setup_of_the_addon_lets_only_the_console_ask_for_the_scope(
    tmp_path: Path,
) -> None:
    for name in (
        "idp-client-jwks.json",
        "flow-console-jwks.json",
        "idp-directory/flow-directory-jwks.json",
    ):
        _public_jwks(tmp_path, name)
    desired = idp_setup.load(SETUP, tmp_path)
    assert desired.decision_clients == (names.CONSOLE,)
    # The setup creates the client it names (a decision client must exist).
    assert desired.console_jwks is not None


def test_pki_init_hands_the_console_key_to_the_realm_setup() -> None:
    assert 'cp "$PKI/api/flow-console-jwks.json" "$PKI/control/flow-console-jwks.json"' in PKI_INIT
    # Only the public half: the private key stays with flow-api.
    assert '"$PKI/control/flow-console.pem"' not in PKI_INIT


@pytest.mark.parametrize("scope", [console.SCOPE, console.DECISION_SCOPE])
def test_the_console_asks_for_the_decision_scope_only_for_a_decision(scope: str) -> None:
    asked = scope.split()
    assert asked[:2] == ["openid", names.API_SCOPE]
    assert ("flow:approval.decide" in asked) is (scope == console.DECISION_SCOPE)


def _api_env(compose: Path) -> dict[str, str]:
    services = yaml.safe_load(compose.read_text())["services"]
    env: dict[str, str] = services["flow-api"]["environment"]
    return env


def _setup_clients(setup: Path) -> frozenset[str]:
    text = setup.read_text()
    (line,) = [x for x in text.splitlines() if x.startswith("decision_clients = ")]
    return frozenset(json.loads(line.partition("=")[2]))


def test_flow_api_of_the_addon_refuses_every_client_the_manifest_does_not_name() -> None:
    """FLO-30-A6: the server-side list of flow-api is the manifest's, fixed in
    the compose file (no operator setting widens it)."""
    env = _api_env(ADDON / "docker-compose.yml")
    listed = decision_clients.from_env(env)
    assert listed == frozenset(MANIFEST["decision_clients"]) == _setup_clients(SETUP)
    assert "$" not in env[decision_clients.SETTING]


def test_flow_api_of_the_dev_stack_lets_only_the_dev_cli_decide() -> None:
    env = _api_env(DEV / "docker-compose.yml")
    listed = decision_clients.from_env(env)
    assert listed == _setup_clients(DEV / "keycloak" / "idp-setup.toml") == {"flow-dev-cli"}
