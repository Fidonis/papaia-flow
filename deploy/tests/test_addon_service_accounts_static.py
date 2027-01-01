"""Runs no person starts have a declared account in the add-on (ADR 0209).

A webhook of a sender, a schedule or an event starts a run that acts as a
service account (ADR 0133). In the add-on Flow accepts only the accounts its
manifest declares (ADR 0169); the account of the notifications is reserved.
These checks keep one account for such runs declared, and keep it without a
realm role, an audience or a key in a container.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from papaia_flow_engine.run_identity import EVENTS_ACCOUNT
from papaia_flow_services.declared_accounts import RESERVED, DeclaredAccounts

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST_PATH = ADDON / "papaia-app.yaml"
MANIFEST = yaml.safe_load(MANIFEST_PATH.read_text(encoding="utf-8"))
COMPOSE_TEXT = (ADDON / "docker-compose.yml").read_text(encoding="utf-8")


def _accounts() -> list[dict[str, Any]]:
    return [a for e in MANIFEST["exposes"] for a in e.get("service_accounts", [])]


def test_the_manifest_declares_an_account_a_workflow_may_run_as() -> None:
    """Without one, every workflow with a webhook, a schedule or an event is
    refused with FLOW-SERVICE-ACCOUNT-UNDECLARED."""
    declared = DeclaredAccounts.read(MANIFEST_PATH)
    assert declared.accounts - RESERVED
    assert EVENTS_ACCOUNT in declared.accounts


def test_the_events_account_has_no_role_no_audience_and_a_key() -> None:
    (account,) = [a for a in _accounts() if a["id"] == EVENTS_ACCOUNT]
    assert account["roles"] == []
    assert account["audiences"] == []
    assert account["realm_management_roles"] == []
    assert account["credential"] == "private_key_jwt"
    assert set(account["effects"]) <= {"read", "write", "send", "delete", "check"}
    assert set(account["purpose"]) == {"de", "en"}


def test_the_events_account_has_two_persons_asked_for() -> None:
    (account,) = [a for a in _accounts() if a["id"] == EVENTS_ACCOUNT]
    person = MANIFEST["env_prompts"]["PAPAIA_FLOW_BOOTSTRAP_ADMIN"]["pattern"]
    names = []
    for field in ("owner_sub", "deputy_sub"):
        found = re.fullmatch(r"\$\{([A-Z][A-Z0-9_]*)\}", account[field])
        assert found, field
        names.append(found[1])
        prompt = MANIFEST["env_prompts"][found[1]]
        assert prompt["pattern"] == person
        assert EVENTS_ACCOUNT in prompt["hint"]
    assert names[0] != names[1]


def test_no_container_gets_the_key_of_the_events_account() -> None:
    """No step asks the identity provider for a token of this account yet."""
    assert f"service-accounts/{EVENTS_ACCOUNT}" not in COMPOSE_TEXT


KNOWLEDGE_ACCOUNT = "svc-flow-knowledge"
PKI_INIT = (ADDON / "integration/papaia-flow/pki-init.sh").read_text(encoding="utf-8")
S5 = (
    Path(__file__).resolve().parents[2]
    / "packages/flow-definition/src/papaia_flow_definition/templates"
    / "s5-knowledge-document-summary/workflow.yaml"
)


def test_the_account_template_s5_runs_as_is_declared() -> None:
    """Issue 169: the template named an account the add-on did not declare,
    so its release was refused with FLOW-SERVICE-ACCOUNT-UNDECLARED."""
    run_as = yaml.safe_load(S5.read_text(encoding="utf-8"))["spec"]["run_as"]
    assert run_as == {"mode": "service", "identity": KNOWLEDGE_ACCOUNT}
    assert KNOWLEDGE_ACCOUNT in DeclaredAccounts.read(MANIFEST_PATH).accounts


def test_the_knowledge_account_reads_the_search_server_and_nothing_else() -> None:
    (account,) = [a for a in _accounts() if a["id"] == KNOWLEDGE_ACCOUNT]
    assert account["audiences"] == ["mcp-qdrant"]
    assert account["effects"] == ["read"]
    assert account["roles"] == []
    assert account["realm_management_roles"] == []
    assert account["credential"] == "private_key_jwt"
    assert set(account["purpose"]) == {"de", "en"}
    # Runs started by webhooks and schedules get no way to the documents.
    (events,) = [a for a in _accounts() if a["id"] == EVENTS_ACCOUNT]
    assert events["audiences"] == []


def test_the_key_of_the_knowledge_account_reaches_the_identities_of_workflows_only() -> None:
    """The core keeps the key; flow-pki-init alone reads its folder and
    copies it next to the keys of the other service identities."""
    folder = f"service-accounts/{KNOWLEDGE_ACCOUNT}"
    assert COMPOSE_TEXT.count(folder) == 1
    compose = yaml.safe_load(COMPOSE_TEXT)
    holders = [
        name
        for name, service in compose["services"].items()
        for volume in service.get("volumes", [])
        if isinstance(volume, dict) and folder in str(volume.get("source", ""))
    ]
    assert holders == ["flow-pki-init"]
    line = re.search(rf"flow-pki idp-account {KNOWLEDGE_ACCOUNT} [^\n]*\\\n[^\n]*", PKI_INIT)
    assert line is not None
    assert "/knowledge-account/private-key.pem" in line[0]
    assert '"$PKI/control/idp-identities"' in line[0]


MAIL_ACCOUNT = "svc-flow-mail"


def test_the_mail_account_has_no_role_and_no_audience_of_its_own() -> None:
    """ADR 0239: the add-on it calls names it among its callers; Flow adds no
    audience to the manifest for it."""
    (account,) = [a for a in _accounts() if a["id"] == MAIL_ACCOUNT]
    assert account["audiences"] == []
    assert account["roles"] == []
    assert account["realm_management_roles"] == []
    assert account["credential"] == "private_key_jwt"
    assert set(account["purpose"]) == {"de", "en"}
    assert MAIL_ACCOUNT in DeclaredAccounts.read(MANIFEST_PATH).accounts


def test_the_key_of_the_mail_account_reaches_the_identities_of_workflows_only() -> None:
    folder = f"service-accounts/{MAIL_ACCOUNT}"
    assert COMPOSE_TEXT.count(folder) == 1
    compose = yaml.safe_load(COMPOSE_TEXT)
    holders = [
        name
        for name, service in compose["services"].items()
        for volume in service.get("volumes", [])
        if isinstance(volume, dict) and folder in str(volume.get("source", ""))
    ]
    assert holders == ["flow-pki-init"]
    line = re.search(rf"flow-pki idp-account {MAIL_ACCOUNT} [^\n]*\\\n[^\n]*", PKI_INIT)
    assert line is not None
    assert "/mail-account/private-key.pem" in line[0]
    assert '"$PKI/control/idp-identities"' in line[0]
