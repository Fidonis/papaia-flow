"""Every shipped provider whose contract declares secrets has its way to redeem them (FLOW-112).

A call of a connection with secrets carries a one-time reference; the
provider redeems it at flow-ingress over mTLS with its own certificate and
the signing secret of the stream bridge (ADR 0053). A provider without that
way answers every such call ``auth``; the delivery must not ship one.

The declarations are read from the manifests of the core (``spec.connection
.secrets``) without importing it: the edition's test environment holds no
core package. Static, no container needed.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import yaml

EDITION = Path(__file__).resolve().parent.parent
CORE = EDITION.parent.parent
HOST = CORE / "packages/flow-services/src/papaia_flow_services/provider_host.py"
PROVIDERS = CORE / "packages/flow-providers/src/papaia_flow_providers"
INGRESS = "https://flow-ingress:8443"
# The settings of the redemption channel, as provider_host builds it.
CHANNEL = (
    "FLOW_INGRESS_URL",
    "FLOW_PROVIDER_CERT",
    "FLOW_PROVIDER_KEY",
    "FLOW_SERVICE_CA",
    "FLOW_SIGNING_SECRET",
)


def _shipped() -> dict[str, str]:
    """Provider name -> module of its manifest, from ``SHIPPED`` of the host."""
    tree = ast.parse(HOST.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "SHIPPED" for t in node.targets
        ):
            assert isinstance(node.value, ast.Dict)
            found = {}
            for key, value in zip(node.value.keys, node.value.values, strict=True):
                assert isinstance(key, ast.Constant)
                assert isinstance(value, ast.Attribute) and isinstance(value.value, ast.Name)
                found[str(key.value)] = value.value.id
            return found
    raise AssertionError("no SHIPPED in provider_host")


def _key(node: ast.Dict, name: str) -> ast.expr | None:
    for key, value in zip(node.keys, node.values, strict=True):
        if isinstance(key, ast.Constant) and key.value == name:
            return value
    return None


def declared(module: str) -> frozenset[str]:
    """The secrets the manifest of ``module`` declares for its connection."""
    tree = ast.parse((PROVIDERS / f"{module}.py").read_text(encoding="utf-8"))
    for node in tree.body:
        value: ast.expr | None = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            value = node.value if node.target.id == "MANIFEST" else None
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            first = node.targets[0]
            value = node.value if isinstance(first, ast.Name) and first.id == "MANIFEST" else None
        if value is None:
            continue
        assert isinstance(value, ast.Dict), module
        spec = _key(value, "spec")
        assert isinstance(spec, ast.Dict), module
        connection = _key(spec, "connection")
        if not isinstance(connection, ast.Dict):
            return frozenset()
        secrets = _key(connection, "secrets")
        return frozenset(ast.literal_eval(secrets)) if secrets is not None else frozenset()
    raise AssertionError(f"no MANIFEST in {module}")


def _networks(service: dict[str, Any]) -> set[str]:
    networks = service.get("networks") or []
    return set(networks if isinstance(networks, list) else networks)


def missing_channels(compose: dict[str, Any]) -> list[str]:
    """Findings: a provider service whose contract declares secrets and that
    cannot redeem them at flow-ingress."""
    shipped = _shipped()
    services = compose["services"]
    ingress = _networks(services["flow-ingress"])
    findings = []
    for name, service in sorted(services.items()):
        env = service.get("environment") or {}
        provider = env.get("FLOW_PROVIDER")
        if provider is None:
            continue
        if provider not in shipped:
            findings.append(f"{name}: {provider} is no shipped provider")
            continue
        if not declared(shipped[provider]):
            continue
        absent = [key for key in CHANNEL if not env.get(key)]
        if absent:
            findings.append(f"{name}: declares secrets, without {', '.join(absent)}")
        elif env["FLOW_INGRESS_URL"] != INGRESS:
            findings.append(f"{name}: redeems elsewhere than {INGRESS}")
        if not _networks(service) & ingress:
            findings.append(f"{name}: shares no network with flow-ingress")
    return findings


def _compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((EDITION / "docker-compose.yml").read_text("utf-8"))
    return data


def test_the_declarations_are_read_from_the_manifests_of_the_core() -> None:
    shipped = _shipped()
    assert {"files", "schedule", "http"} <= set(shipped)
    assert declared(shipped["files"]) == frozenset()
    assert declared(shipped["schedule"]) == frozenset()
    assert declared(shipped["mqtt"]) == {"username", "password"}
    assert declared(shipped["http"]) == {
        "token",
        "username",
        "password",
        "api_key",
        "signing_secret",
    }


def test_every_provider_of_the_delivery_can_redeem_what_its_contract_declares() -> None:
    assert missing_channels(_compose()) == []


def test_a_provider_with_declared_secrets_and_no_channel_is_found() -> None:
    compose = _compose()
    services = compose["services"]
    services["provider-http"] = {
        "environment": {"FLOW_PROVIDER": "http"},
        "networks": ["flow-p-http"],
    }
    services["provider-files"]["environment"] = {
        **services["provider-files"]["environment"],
        "FLOW_PROVIDER": "nothing-shipped",
    }
    assert missing_channels(compose) == [
        "provider-files: nothing-shipped is no shipped provider",
        "provider-http: declares secrets, without " + ", ".join(CHANNEL),
        "provider-http: shares no network with flow-ingress",
    ]
