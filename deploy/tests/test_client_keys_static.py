"""Every client Flow signs in with has a way for its key (FLO-44-A1, ADR 0147).

Static checks, no container needed. The realm sync of the core gives a client
of Flow ``private_key_jwt`` only with the public key Flow hands over: a file
in ``keys/`` of the add-on's configuration folder, declared under
``client_keys`` of the manifest. A client without one keeps ``client-secret``
and no key, Keycloak answers it with 401, and nothing in Flow's own tests
notices: ``flow-idp setup``, which stands in for the realm sync there, takes
the keys from Flow's volume.

So the list of clients is read from the bundle, not written down here: the
clients the manifest has the realm sync set up for a sign-in, and every
setting of a service that names the key of a client.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from papaia_flow_services import names, pki_cli

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
MANIFEST: dict[str, Any] = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
SERVICES: dict[str, Any] = yaml.safe_load((ADDON / "docker-compose.yml").read_text())["services"]
PKI_INIT = ADDON / "integration" / "papaia-flow" / "pki-init.sh"
SCRIPT = PKI_INIT.read_text()
SMOKE = (ADDON / "tests" / "smoke.sh").read_text()

DECLARED = {entry["client"]: entry["jwks_file"] for entry in MANIFEST["client_keys"]}
ACCOUNTS = {
    account["id"] for entry in MANIFEST["exposes"] for account in entry.get("service_accounts", [])
}
# The key of a client at the identity provider, by the setting that names it
# and the service that signs with it.
CLIENT_OF_SETTING = {
    ("flow-control", "FLOW_IDP_CLIENT_KEY"): names.ENGINE,
    ("flow-api", "FLOW_CONSOLE_CLIENT_KEY"): names.CONSOLE,
    ("flow-control", "FLOW_DIRECTORY_IDP_KEYS"): "flow-directory",
    ("flow-control", "FLOW_PREFS_IDENTITY_KEYS"): "svc-flow-notify",
}
# No key of a client at the identity provider: certificates of TLS
# connections, and the keys of service identities. The bundle declares no
# account a workflow may act as, so flow-control asks for no token with them
# (PLT-15, ADR 0169); see test_no_workflow_acts_as_an_undeclared_account.
OTHER_SETTINGS = {
    ("flow-control", "FLOW_IDP_IDENTITY_KEYS"),
    ("flow-control", "FLOW_SIEM_CLIENT_KEY"),
    ("flow-control", "FLOW_CONNECT_CLIENT_KEY"),
    ("flow-api", "FLOW_CLIENT_KEY"),
    ("flow-ingress", "FLOW_CLIENT_KEY"),
}
# The realm sync creates no account with rights on the administration API, so
# the operator sets this client up by hand or goes without a directory.
BY_HAND = {"flow-directory"}


def _handed_over() -> dict[str, str]:
    """File under ``/client-keys`` -> source in the volume, by pki-init.sh."""
    calls = re.findall(
        r'^\s*write_client_jwks "\$PKI/([^"]+)" /client-keys/(\S+) \|\|', SCRIPT, flags=re.M
    )
    return {target: source for source, target in calls}


def test_every_client_with_a_sign_in_address_has_its_key_declared() -> None:
    with_address = {entry["client"] for entry in MANIFEST["client_addresses"]}
    assert with_address == {names.CONSOLE, names.ENGINE}
    assert with_address <= set(DECLARED)


def test_the_holder_of_the_delegations_has_its_key_declared() -> None:
    holders = [e["id"] for e in MANIFEST["exposes"] if "delegation" in e]
    assert holders == ["flow.runs"]
    assert names.ENGINE in DECLARED


def test_every_key_a_service_signs_in_with_has_a_way_to_the_realm() -> None:
    settings = {
        (service, name)
        for service, spec in SERVICES.items()
        for name in spec.get("environment") or {}
        if re.search(r"(CLIENT_KEY|IDP_KEYS|IDENTITY_KEYS)$", name)
    }
    # A new setting of this kind is entered above with its client.
    assert settings == set(CLIENT_OF_SETTING) | OTHER_SETTINGS
    for client in CLIENT_OF_SETTING.values():
        assert client in set(DECLARED) | ACCOUNTS | BY_HAND, client


def test_no_client_is_declared_that_flow_does_not_sign_in_with() -> None:
    assert set(DECLARED) <= set(CLIENT_OF_SETTING.values())


def test_flow_pki_init_writes_each_declared_file_from_the_key_the_service_uses() -> None:
    handed = _handed_over()
    assert {f"keys/{target}" for target in handed} == set(DECLARED.values())
    # flow-control signs with a copy of keys/idp-client.pem, flow-api with the
    # key made in its own directory; the public half lies next to each.
    assert "for key in proof.key context.pem idp-client.pem" in SCRIPT
    assert 'cp "$PKI/keys/$key" "$PKI/control/$key"' in SCRIPT
    assert SERVICES["flow-control"]["environment"]["FLOW_IDP_CLIENT_KEY"] == (
        "/run/flow/idp-client.pem"
    )
    assert handed["flow-engine.jwks.json"] == "keys/idp-client-jwks.json"
    assert SERVICES["flow-api"]["environment"]["FLOW_CONSOLE_CLIENT_KEY"] == (
        "/run/flow/flow-console.pem"
    )
    assert handed["flow-console.jwks.json"] == "api/flow-console-jwks.json"


def _write(source: Path, target: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed arguments of the test
        [
            "/bin/sh",
            "-c",
            f'. "{PKI_INIT}" && write_client_jwks "$1" "$2"',
            "sh",
            str(source),
            str(target),
        ],
        env={"PATH": "/usr/bin:/bin", "PKI_INIT_LIB": "1"},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("client", sorted(DECLARED))
def test_the_written_document_meets_the_rules_of_the_core(client: str, tmp_path: Path) -> None:
    """The core takes exactly ``{"keys": [...]}`` with one or two public EC
    P-256 keys for signing, each with a ``kid``, in a file nobody else may
    change; anything else refuses its whole realm sync."""
    volume = tmp_path / "pki"
    pki_cli.keys(volume / "keys")
    pki_cli.idp_identity(volume / "api", names.CONSOLE)
    folder = tmp_path / "keys"
    folder.mkdir(mode=0o755)
    target = tmp_path / DECLARED[client]
    done = _write(volume / _handed_over()[target.name], target)
    assert done.returncode == 0, done.stderr
    document = json.loads(target.read_text())
    assert set(document) == {"keys"}
    assert len(document["keys"]) == 1
    (key,) = document["keys"]
    assert set(key) == {"kty", "crv", "x", "y", "kid", "use", "alg"}
    assert (key["kty"], key["crv"], key["use"], key["alg"]) == ("EC", "P-256", "sig", "ES256")
    assert re.fullmatch(r"[A-Za-z0-9._:+/=-]{1,128}", key["kid"])
    assert oct(target.stat().st_mode & 0o777) == "0o644"
    assert [p.name for p in folder.iterdir()] == [target.name]
    # The key the service signs with, under the kid it puts into its assertion.
    signs = {names.ENGINE: "keys/idp-client-jwks.json", names.CONSOLE: "api/flow-console-jwks.json"}
    assert document == json.loads((volume / signs[client]).read_text())


def test_the_engine_signs_under_the_kid_of_the_document(tmp_path: Path) -> None:
    pki_cli.keys(tmp_path)
    (key,) = json.loads((tmp_path / "idp-client-jwks.json").read_text())["keys"]
    environment = SERVICES["flow-control"]["environment"]
    assert environment.get("FLOW_IDP_CLIENT_KID", "flow-idp-1") == key["kid"]


def test_no_workflow_acts_as_an_undeclared_account() -> None:
    """The accounts of the manifest are Flow's own (ADR 0153, ADR 0197,
    ADR 0209). The one for events has no audience, so Flow gets no token and
    needs no key for it; the one for the knowledge base reads the search
    server with a key of the core; flow-control refuses a token for any
    other."""
    assert sorted(ACCOUNTS) == [
        "svc-flow-events",
        "svc-flow-knowledge",
        "svc-flow-mail",
        "svc-flow-notify",
    ]
    assert SERVICES["flow-control"]["environment"]["FLOW_MANIFEST"] == "/etc/flow/papaia-app.yaml"


def test_the_smoke_test_registers_the_files_handed_to_the_core() -> None:
    """``flow-idp setup`` stands in for the realm sync in the smoke test; with
    the keys from Flow's volume it would hide a key that is not handed over."""
    assert 'manifest["client_keys"]' in SMOKE
    for setting, client in (
        ("engine_client_jwks", names.ENGINE),
        ("console_client_jwks", names.CONSOLE),
    ):
        assert f'{setting} = "/client-keys/{Path(DECLARED[client]).name}"' in SMOKE
    assert '-v "$KEYS:/client-keys:ro"' in SMOKE
