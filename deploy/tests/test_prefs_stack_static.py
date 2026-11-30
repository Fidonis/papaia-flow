"""The notification preference of the core in the stack (FL-25, FLO-38,
PLT-84; ADR 0153). No containers needed.

In the stack Flow reads the preference of a person from the core service
``prefs`` (W-16: ``http://prefs:8080/api/v1/preferences/{sub}``) with its
own service account ``svc-flow-notify`` (role ``prefs-read``). These checks
hold the bundle to that: ``prefs`` attached, the address set without a
prompt, a link container as flow-control's only way there, and the account
declared with the read right and nothing more, so the realm sync of the
core creates it and its key reaches flow-control and no workflow.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text(encoding="utf-8"))
COMPOSE_TEXT = (ADDON / "docker-compose.yml").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
SERVICES = COMPOSE["services"]
ENV_EXAMPLE = (ADDON / ".env.example").read_text(encoding="utf-8")
PKI_INIT = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text(encoding="utf-8")
ACCOUNT = "svc-flow-notify"
KEY_FOLDER = f"${{PAPAIA_CONFIG_DIR:?set in .env}}/security/service-accounts/{ACCOUNT}"


def _networks(service: str) -> set[str]:
    nets = SERVICES[service].get("networks", [])
    return set(nets if isinstance(nets, list) else nets.keys())


def _accounts() -> list[dict[str, Any]]:
    return [a for e in MANIFEST["exposes"] for a in e.get("service_accounts", [])]


def test_prefs_is_attached_to_flows_network() -> None:
    """Generation 8 makes ``prefs`` attachable; the core joins it to Flow's network."""
    assert "prefs" in MANIFEST["networks"]["attach"]
    assert max(MANIFEST["requires"]["addon_api"]) >= 8  # noqa: PLR2004 - generation 8


def test_flow_control_reaches_prefs_only_through_its_link() -> None:
    """flow-control stays off the shared network (ADR 0055): the link answers
    under the name prefs on an internal network of its own."""
    link = SERVICES["flow-prefs-link"]
    assert link["command"] == ["TCP-LISTEN:8080,fork,reuseaddr", "TCP:prefs:8080"]
    assert link["user"] == "10001:10001"
    assert _networks("flow-prefs-link") == {"app", "flow-prefs"}
    assert link["networks"]["flow-prefs"]["aliases"] == ["prefs"]
    assert COMPOSE["networks"]["flow-prefs"]["internal"] is True
    members = {name for name in SERVICES if "flow-prefs" in _networks(name)}
    assert members == {"flow-prefs-link", "flow-control"}
    assert "app" not in _networks("flow-control")


def test_the_address_of_prefs_is_set_without_a_prompt() -> None:
    """W-16: the address is fixed by the platform; the operator answers no
    question for it."""
    for name in ("flow-control", "flow-api"):
        value = SERVICES[name]["environment"]["FLOW_PREFS_URL"]
        # Unset: the address of W-16; set empty: off, for a core without prefs.
        assert value == "${PAPAIA_FLOW_PREFS_URL-http://prefs:8080}", name
    assert "PAPAIA_FLOW_PREFS_URL" not in MANIFEST["env_prompts"]
    # Documented, and left unset by a copy of the example.
    assert re.search(r"^#PAPAIA_FLOW_PREFS_URL=$", ENV_EXAMPLE, re.M)
    assert not re.search(r"^PAPAIA_FLOW_PREFS_URL=", ENV_EXAMPLE, re.M)
    assert "http://prefs:8080" in ENV_EXAMPLE


def test_svc_flow_notify_is_declared_with_the_read_right_only() -> None:
    """The realm sync of the core creates the account from this declaration:
    role prefs-read, audience papaia-prefs, effect read, no write scope, no
    management role, a key and no secret."""
    (account,) = [a for a in _accounts() if a["id"] == ACCOUNT]
    assert account["roles"] == ["prefs-read"]
    assert account["audiences"] == ["papaia-prefs"]
    assert account["effects"] == ["read"]
    assert account["realm_management_roles"] == []
    assert account["credential"] == "private_key_jwt"
    assert set(account["purpose"]) == {"de", "en"}


def test_owner_and_deputy_of_the_account_are_asked_for_as_persons() -> None:
    (account,) = [a for a in _accounts() if a["id"] == ACCOUNT]
    placeholders = []
    for field in ("owner_sub", "deputy_sub"):
        found = re.fullmatch(r"\$\{([A-Z][A-Z0-9_]*)\}", account[field])
        assert found, field
        placeholders.append(found[1])
    assert placeholders[0] != placeholders[1]
    person = MANIFEST["env_prompts"]["PAPAIA_FLOW_BOOTSTRAP_ADMIN"]["pattern"]
    for var in placeholders:
        prompt = MANIFEST["env_prompts"][var]
        assert prompt["pattern"] == person
        assert not prompt.get("secret")
        assert re.search(rf"^{var}=", ENV_EXAMPLE, re.M), var


def test_the_key_of_the_account_comes_from_the_core_into_its_own_folder() -> None:
    """The core keeps the key in its configuration directory; flow-pki-init
    copies it read-only into a folder only flow-control reads, apart from
    the keys of the service identities of workflows."""
    init = SERVICES["flow-pki-init"]
    mounts = [m for m in init["volumes"] if isinstance(m, dict) and m.get("source") == KEY_FOLDER]
    assert mounts == [
        {
            "type": "bind",
            "source": KEY_FOLDER,
            "target": "/notify-account",
            "read_only": True,
            "bind": {"create_host_path": False},
        }
    ]
    assert f"idp-account {ACCOUNT} --from /notify-account/private-key.pem" in PKI_INIT
    assert '--out "$PKI/control/idp-notify"' in PKI_INIT
    env = SERVICES["flow-control"]["environment"]
    assert env["FLOW_PREFS_IDENTITY_KEYS"] == "/run/flow/idp-notify"
    assert env["FLOW_IDP_IDENTITY_KEYS"] != env["FLOW_PREFS_IDENTITY_KEYS"]
    for name, service in SERVICES.items():
        if name == "flow-pki-init":
            continue
        sources = {m.get("source") for m in service.get("volumes", []) if isinstance(m, dict)}
        assert KEY_FOLDER not in sources, name
        assert "FLOW_PREFS_IDENTITY_KEYS" not in service.get("environment", {}) or (
            name == "flow-control"
        ), name


def test_no_workflow_identity_is_the_notify_account() -> None:
    """The account reads preferences; no run acts as it: its key never goes
    to the keys of the service identities, and Flow makes none of its own."""
    assert "idp-identity svc-flow-notify" not in PKI_INIT
    copies = [line for line in PKI_INIT.splitlines() if "idp-identities" in line]
    assert copies and not [line for line in copies if "notify" in line]
    identities = re.search(r"^PAPAIA_FLOW_SERVICE_IDENTITIES=(.*)$", ENV_EXAMPLE, re.M)
    assert identities is not None and ACCOUNT not in identities[1]
