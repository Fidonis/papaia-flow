"""The smoke test as a maintenance action of the bundle (FLOW-088; FLO-20, FLO-44-A1, BE-33).

``papaia-ctl addon run papaia-flow smoke`` runs ``flow-smoke`` with fixed
arguments. The check accounts are persons of the platform realm named by an
installer question; their passwords lie in a file of the add-on's
configuration folder that only the action mounts, read-only, and only the
action's own user can read. No container needed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
COMPOSE = yaml.safe_load((ADDON / "docker-compose.yml").read_text())
SERVICES: dict[str, Any] = COMPOSE["services"]
SMOKE = SERVICES["flow-smoke"]
PKI_INIT = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text()
SMOKE_SH = (ADDON / "tests" / "smoke.sh").read_text()
CHECK_DIR = "${PAPAIA_CONFIG_DIR:?set in .env}/addons/papaia-flow/check"


def _mounts(service: dict[str, Any]) -> list[dict[str, Any]]:
    found = []
    for volume in service.get("volumes", []):
        if isinstance(volume, str):
            # source:target[:ro]; the source may hold ${NAME:-default}.
            short, read_only = volume.removesuffix(":ro"), volume.endswith(":ro")
            source, target = short.rsplit(":", 1)
            found.append({"source": source, "target": target, "read_only": read_only})
        else:
            found.append(volume)
    return found


def test_the_action_smoke_runs_flow_smoke_with_fixed_arguments() -> None:
    action = MANIFEST["actions"]["smoke"]
    assert action["service"] == "flow-smoke"
    assert action["args"] == []
    assert action.get("destructive", False) is False
    assert "Rauchtest" in action["description"] or "smoke" in action["description"]
    assert SMOKE["profiles"] == ["actions"]
    assert SMOKE["restart"] == "no"
    assert SMOKE["entrypoint"] == ["flow-smoke"]
    assert "command" not in SMOKE


def test_the_installer_asks_for_the_three_check_accounts() -> None:
    prompt = MANIFEST["env_prompts"]["PAPAIA_FLOW_CHECK_ACCOUNTS"]
    assert not prompt.get("secret")
    assert prompt["type"] == "text"
    pattern = re.compile(prompt["pattern"])
    assert pattern.fullmatch("check-a,check-b,check-c")
    assert pattern.fullmatch("anna.pruef@example.org,b,c")
    assert pattern.fullmatch("")
    for wrong in ("check-a,check-b", "a,b,c,d", "a, b, c", "a,,c", "-a,b,c"):
        assert not pattern.fullmatch(wrong), wrong
    # Flow learns them from the same answer: the directory reconciliation
    # gives them the check grant only, flow-api knows C as the data owner of
    # the check folder (FLOW-087, E-86).
    for name in ("flow-api", "flow-control"):
        env = SERVICES[name]["environment"]
        assert env["FLOW_CHECK_ACCOUNTS"] == "${PAPAIA_FLOW_CHECK_ACCOUNTS:-}", name
    assert SMOKE["environment"]["FLOW_CHECK_ACCOUNTS"] == "${PAPAIA_FLOW_CHECK_ACCOUNTS:-}"


def test_the_password_file_is_mounted_read_only_into_the_action_only() -> None:
    sources = {
        name: [m for m in _mounts(svc) if str(m.get("source", "")).startswith(CHECK_DIR)]
        for name, svc in SERVICES.items()
    }
    assert {name for name, found in sources.items() if found} == {"flow-smoke"}
    (mount,) = sources["flow-smoke"]
    assert mount["source"] == CHECK_DIR
    assert mount["target"] == "/run/flow-check"
    assert mount["read_only"] is True
    assert SMOKE["environment"]["FLOW_CHECK_ACCOUNTS_FILE"] == "/run/flow-check/accounts"
    # A user of its own: the services that mount the whole configuration
    # folder (uid 10001) cannot read the file of mode 0600.
    assert SMOKE["user"] == "10002:10002"
    users = {svc.get("user") for name, svc in SERVICES.items() if name != "flow-smoke"}
    assert "10002:10002" not in users


def test_the_action_sees_no_secret_of_another_service() -> None:
    """Its own directory of flow-pki (trust of flow-api, public anchor key,
    database password for a read-only session), the CA files, nothing else."""
    pki = [m for m in _mounts(SMOKE) if m.get("source") == "flow-pki"]
    assert pki == [
        {
            "type": "volume",
            "source": "flow-pki",
            "target": "/run/flow-smoke",
            "read_only": True,
            "volume": {"subpath": "smoke"},
        }
    ]
    others = {m["target"] for m in _mounts(SMOKE)} - {"/run/flow-smoke", "/run/flow-check"}
    assert others == {"/certs", "/etc/papaia-flow/ca-bundle.crt"}
    env = SMOKE["environment"]
    assert env["FLOW_GOVERNANCE_PUBLIC_KEY"] == "/run/flow-smoke/governance.pub"
    assert "FLOW_GOVERNANCE_KEY" not in env
    assert env["FLOW_DSN_PASSWORD_FILE"] == "/run/flow-smoke/db.password"
    assert "default_transaction_read_only=on" in env["FLOW_DSN"]
    assert env["FLOW_SMOKE_API_TRUST"] == "/run/flow-smoke/api-ca.pem"
    # pki-init fills that directory for uid 10002 only.
    assert 'put_secret PAPAIA_FLOW_DB_PASSWORD "$PKI/smoke/db.password" 10002:10002' in PKI_INIT
    assert 'cp "$PKI/api/api-ca.pem" "$PKI/smoke/api-ca.pem"' in PKI_INIT
    assert 'cp "$PKI/public/governance-event-key.pem" "$PKI/smoke/governance.pub"' in PKI_INIT
    assert 'chown -R 10002:10002 "$PKI/smoke"' in PKI_INIT
    assert 'chmod 0500 "$PKI/smoke"' in PKI_INIT


def test_the_action_reaches_flow_api_the_database_and_keycloak_only() -> None:
    """No new network: flow-data for flow-api and the database, flow-idp for
    the link to Keycloak; never the shared network, no port, no capability."""
    assert set(SMOKE["networks"]) == {"flow-data", "flow-idp"}
    assert "ports" not in SMOKE
    assert "cap_add" not in SMOKE
    assert SMOKE["read_only"] is True
    assert SMOKE["cap_drop"] == ["ALL"]
    # A stopped database stays stopped: the action starts nothing (FLO-20-A2).
    assert "depends_on" not in SMOKE
    env = SMOKE["environment"]
    assert env["FLOW_SMOKE_API"] == "https://flow-api:8444"
    assert env["FLOW_SMOKE_IDP"] == "https://keycloak:8443"
    assert env["FLOW_CONSOLE_URL"] == "${FLOW_HOST:?set in .env}"
    assert env["FLOW_OIDC_ISSUER"] == "${OIDC_ISSUER:?set in .env}"


def test_the_bundle_smoke_runs_the_action_with_throw_away_accounts() -> None:
    """FLOW-057's smoke: full list, equal counts, the database stopped, and
    no password in the output (asserted by the script)."""
    assert "run --rm -T flow-smoke" in SMOKE_SH
    assert "PAPAIA_FLOW_CHECK_ACCOUNTS=" in SMOKE_SH
    assert "stop flow-db" in SMOKE_SH
    assert "a password of a check account is in the output" in SMOKE_SH
    assert "Rauchtest bestanden." in SMOKE_SH
    assert "Bestand unverändert" in SMOKE_SH


def test_readme_and_changelog_describe_the_smoke() -> None:
    readme = (ADDON / "README.md").read_text()
    assert "## Rauchtest" in readme
    section = readme.split("## Rauchtest", 1)[1].split("\n## ", 1)[0]
    for word in ("papaia-ctl addon run papaia-flow smoke", "PAPAIA_FLOW_CHECK_ACCOUNTS", "0600"):
        assert word in section, word
    release = (ADDON / "CHANGELOG.md").read_text().split("\n## [0.1.0] - ", 1)[1]
    assert "smoke" in release.split("\n## ", 1)[0]
