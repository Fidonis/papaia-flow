"""The console in the standalone delivery (FLO-01, ADR 0147).

Read without starting anything: flow-api, and only flow-api, gets the client
key of ``flow-console`` and the settings of its sign-in; flow-pki-init makes
the key once; the realm setup registers the public half and the addresses of
the installation; the edge serves the console's pages, the sign-in under
``/auth/`` with a rate limit per client address, and the bundle.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

EDITION = Path(__file__).resolve().parent.parent
CLIENT_KEY = "/run/flow/flow-console.pem"
CONSOLE_DIR = "/opt/flow-console"
INSIDE = "https://flow-idp:8443/idp/realms/flow/protocol/openid-connect"


def _services() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((EDITION / "docker-compose.yml").read_text())
    services: dict[str, Any] = data["services"]
    return services


def _realm_setup() -> ModuleType:
    spec = importlib.util.spec_from_file_location("realm_setup", EDITION / "idp" / "realm_setup.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _edge() -> str:
    return (EDITION / "edge" / "nginx.conf").read_text(encoding="utf-8")


def _https_server() -> str:
    match = re.search(r"server \{\s*listen 8443 ssl;(.*?)\n    \}", _edge(), re.DOTALL)
    assert match is not None
    return match[1]


def _locations() -> dict[str, str]:
    """Every location of the https server with its body."""
    return {
        m[1].strip(): m[2]
        for m in re.finditer(r"location ([^{]+)\{(.*?)\}", _https_server(), re.DOTALL)
    }


# --- flow-api ---------------------------------------------------------------------------


def test_flow_api_gets_the_client_key_and_the_console_directory() -> None:
    api = _services()["flow-api"]
    env = api["environment"]
    assert env["FLOW_CONSOLE_CLIENT_KEY"] == CLIENT_KEY
    assert env["FLOW_CONSOLE_DIR"] == CONSOLE_DIR
    assert env["FLOW_CONSOLE_URL"] == "${FLOW_PUBLIC_URL:?written by flowctl install}"
    (pki,) = [v for v in api["volumes"] if isinstance(v, dict) and v.get("source") == "flow-pki"]
    assert pki["target"] == "/run/flow" and pki["read_only"] is True
    assert pki["volume"] == {"subpath": "api"}


def test_no_other_service_gets_the_client_key() -> None:
    holders = {
        name
        for name, svc in _services().items()
        if "FLOW_CONSOLE_CLIENT_KEY" in (svc.get("environment") or {})
    }
    assert holders == {"flow-api"}


def test_the_sign_in_endpoints_follow_the_identity_mode() -> None:
    env = _services()["flow-api"]["environment"]
    # Bundled: written by flowctl install; external: empty, from discovery.
    assert env["FLOW_CONSOLE_AUTHORIZE_URL"] == "${FLOW_CONSOLE_AUTHORIZE_URL-}"
    assert env["FLOW_CONSOLE_LOGOUT_URL"] == "${FLOW_CONSOLE_LOGOUT_URL-}"
    assert env["FLOW_IDP_TOKEN_URL"] == f"${{FLOW_IDP_TOKEN_URL-{INSIDE}/token}}"
    example = (EDITION / ".env.example").read_text()
    assert (
        "FLOW_CONSOLE_AUTHORIZE_URL="
        "https://flow.example.com/idp/realms/flow/protocol/openid-connect/auth\n"
    ) in example
    assert f"FLOW_CONSOLE_LOGOUT_URL={INSIDE}/logout\n" in example
    flowctl = (EDITION / "flowctl").read_text()
    # install writes the browser's address of the bundled provider ...
    assert (
        '-e "s|^FLOW_CONSOLE_AUTHORIZE_URL=.*|FLOW_CONSOLE_AUTHORIZE_URL='
        '$url/idp/realms/$REALM/protocol/openid-connect/auth|"'
    ) in flowctl
    # ... and an external issuer names its endpoints in its discovery document.
    assert 'set_line "$INSTALL_ENV" FLOW_CONSOLE_AUTHORIZE_URL ""' in flowctl
    assert 'set_line "$INSTALL_ENV" FLOW_CONSOLE_LOGOUT_URL ""' in flowctl


# --- key and realm ----------------------------------------------------------------------


def test_pki_init_makes_the_console_key_once_for_flow_api() -> None:
    script = (EDITION / "pki" / "pki-init.sh").read_text()
    assert 'flow-pki idp-identity flow-console --out "$PKI/api"' in script
    assert 'chmod 0600 "$PKI/api/flow-console.pem"' in script
    # The realm setup reads the public half from flow-control's directory.
    assert 'cp "$PKI/api/flow-console-jwks.json" "$PKI/control/flow-console-jwks.json"' in script
    assert "flow-console.pem" not in script.replace('"$PKI/api/flow-console.pem"', "")


def test_the_realm_setup_registers_the_console() -> None:
    text = (EDITION / "idp" / "idp-setup.toml").read_text()
    assert re.search(r'^console_client_jwks = "flow-console-jwks.json"$', text, re.M)
    assert "flow-dev-cli" not in text
    # The console decides approvals (FLO-09, FLO-10-A4; SE-48 b): it is the one
    # client that may ask for flow:approval.decide, for one decision at a time.
    assert re.search(r'^decision_clients = \["flow-console"\]$', text, re.M)
    # flow-api refuses a decision of any other client (FLO-30-A6, FL-16).
    assert _services()["flow-api"]["environment"]["FLOW_DECISION_CLIENTS"] == "flow-console"
    setup = _services()["flow-idp-setup"]["environment"]
    assert setup["FLOW_CONSOLE_URL"] == "${FLOW_PUBLIC_URL:?written by flowctl install}"


def test_the_setup_command_names_the_console_address(tmp_path: Path) -> None:
    module = _realm_setup()
    url = module.console_url({"FLOW_CONSOLE_URL": "https://flow.example.com:8443"})
    command = module.setup_command("https://flow-idp:8443/idp", tmp_path / "t", url)
    assert command[:2] == ["flow-idp", "setup"]
    assert command[command.index("--console-url") + 1] == "https://flow.example.com:8443"
    assert "--admin-token-file" in command


@pytest.mark.parametrize(
    "value",
    ["", "http://flow.example.com", "https://flow.example.com/x", "https://a b", "x" * 300],
)
def test_the_console_address_is_checked(value: str) -> None:
    module = _realm_setup()
    with pytest.raises(module.SetupError, match="FLOW_CONSOLE_URL"):
        module.console_url({"FLOW_CONSOLE_URL": value})


# --- edge -------------------------------------------------------------------------------


def test_the_edge_serves_the_console_and_nothing_beyond_it() -> None:
    assert set(_locations()) == {
        "/api/",
        "/mcp/",
        "= /.well-known/security.txt",
        "/auth/",
        "/assets/",
        "/",
        "= /healthz",
        "= /readyz",
        "= /metrics",
        "/.well-known/",
        "/idp/",
        # Webhooks only under the receiver's own host name (ADR 0200).
        "/hooks/",
    }
    for name in ("/auth/", "/assets/", "/"):
        body = _locations()[name]
        assert "proxy_pass https://flow-api:8444;" in body, name
        assert "proxy_ssl_name flow-api;" in body, name
    for name in ("= /healthz", "= /readyz", "= /metrics", "/.well-known/", "/idp/", "/hooks/"):
        assert _locations()[name].strip() == "return 404;", name


def test_the_sign_in_is_rate_limited_per_client_address() -> None:
    conf = _edge()
    assert re.search(
        r"^\s*limit_req_zone \$binary_remote_addr zone=flow_auth:10m rate=10r/s;$", conf, re.M
    )
    assert re.search(r"^\s*limit_req_status 429;$", conf, re.M)
    auth = _locations()["/auth/"]
    assert "limit_req zone=flow_auth burst=20 nodelay;" in auth
    # Only the sign-in is limited; pages and the bundle are not.
    assert conf.count("limit_req zone=") == 1


def test_the_console_reaches_the_bundled_provider_unchanged() -> None:
    bundled = (EDITION / "edge" / "idp-bundled.conf").read_text()
    assert "location /idp/realms/flow/" in bundled
    assert "/auth/" not in bundled.replace("/protocol/openid-connect/auth", "")
