"""Security profile ``kritis`` (ADR 0110).

``FLOW_SECURITY_PROFILE`` is ``standard`` (default) or ``kritis``. Under
``kritis`` a process refuses to start while a setting weakens transport
security, verification or isolation; ``standard`` changes nothing. An
unknown profile refuses the start in any case.
"""

from __future__ import annotations

import importlib
import inspect

import pytest

from papaia_flow_services import security_profile
from papaia_flow_services.security_profile import ProfileError, enforce, findings, profile_of

KRITIS = {"FLOW_SECURITY_PROFILE": "kritis"}
REGISTRY_MTLS = {
    "FLOW_CONNECT_URL": "https://connect.example.test",
    "FLOW_CONNECT_CLIENT_CERT": "/etc/flow/config/registry.pem",
    "FLOW_CONNECT_CLIENT_KEY": "/etc/flow/config/registry.key",
}

WEAKENING: list[tuple[dict[str, str], str]] = [
    ({"FLOW_CONNECT_ALLOW_PLAINTEXT": "true"}, "FLOW_CONNECT_ALLOW_PLAINTEXT"),
    ({"FLOW_CONNECT_ALLOW_PLAINTEXT": "TRUE"}, "FLOW_CONNECT_ALLOW_PLAINTEXT"),
    ({"FLOW_CONNECT_URL": "http://connect:8080"}, "FLOW_CONNECT_URL"),
    (
        {"FLOW_CONNECT_URL": "https://connect.example.test"},
        "FLOW_CONNECT_CLIENT_CERT",
    ),
    (
        {
            "FLOW_CONNECT_URL": "https://connect.example.test",
            "FLOW_CONNECT_CLIENT_CERT": "/c.pem",
        },
        "FLOW_CONNECT_CLIENT_KEY",
    ),
    ({"FLOW_OIDC_ISSUER": "http://keycloak:8080/realms/papaia"}, "FLOW_OIDC_ISSUER"),
    ({"FLOW_OIDC_JWKS_URL": "http://keycloak/certs"}, "FLOW_OIDC_JWKS_URL"),
    ({"FLOW_OIDC_DISCOVERY_URL": "http://keycloak/.well-known"}, "FLOW_OIDC_DISCOVERY_URL"),
    ({"FLOW_IDP_TOKEN_URL": "http://keycloak/token"}, "FLOW_IDP_TOKEN_URL"),
    ({"FLOW_IDP_ADMIN_BASE": "http://keycloak/admin"}, "FLOW_IDP_ADMIN_BASE"),
    ({"FLOW_LLM_GATEWAY_URL": "http://gateway:4000/v1"}, "FLOW_LLM_GATEWAY_URL"),
    ({"FLOW_CONTROL_URL": "http://flow-control:8445"}, "FLOW_CONTROL_URL"),
    ({"FLOW_INGRESS_URL": "http://flow-ingress:8443"}, "FLOW_INGRESS_URL"),
    ({"FLOW_CALLBACK_BASE": "http://flow-ingress:8443"}, "FLOW_CALLBACK_BASE"),
    ({"FLOW_API_URL": "http://flow-api:8444"}, "FLOW_API_URL"),
    ({"FLOW_MCP_URL": "http://mcp:9000"}, "FLOW_MCP_URL"),
    (
        {"FLOW_OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"},
        "FLOW_OTEL_EXPORTER_OTLP_ENDPOINT",
    ),
    ({"FLOW_MAIL_ALLOW_PLAINTEXT": "1"}, "FLOW_MAIL_ALLOW_PLAINTEXT"),
    ({"FLOW_MQTT_ALLOW_PLAINTEXT": "1"}, "FLOW_MQTT_ALLOW_PLAINTEXT"),
    ({"FLOW_CONTEXT_MODE": "log"}, "FLOW_CONTEXT_MODE"),
    ({"FLOW_CONTEXT_MODE": "off"}, "FLOW_CONTEXT_MODE"),
    ({"FLOW_LLM_ACCEPT_STANDIN": "1"}, "FLOW_LLM_ACCEPT_STANDIN"),
    ({"FLOW_WORKER_STANDINS": "sql,llm"}, "FLOW_WORKER_STANDINS"),
    ({"FLOW_PROVIDER": "sql-standin"}, "FLOW_PROVIDER"),
    ({"FLOW_DSN": "postgresql://u:p@db/flow?sslmode=disable"}, "FLOW_DSN"),
    ({"FLOW_DSN": "postgresql://u:p@db/flow?sslmode=prefer"}, "FLOW_DSN"),
    ({"FLOW_API_EDGE_PORT": "8080"}, "FLOW_API_EDGE_CERT"),
]


def test_default_profile_is_standard() -> None:
    assert profile_of({}) == "standard"
    assert profile_of({"FLOW_SECURITY_PROFILE": ""}) == "standard"
    assert profile_of({"FLOW_SECURITY_PROFILE": "standard"}) == "standard"
    assert profile_of(KRITIS) == "kritis"


@pytest.mark.parametrize("value", ["KRITIS", "strict", "none", "kritis "])
def test_an_unknown_profile_refuses_the_start(value: str) -> None:
    with pytest.raises(ProfileError, match="FLOW_SECURITY_PROFILE"):
        enforce({"FLOW_SECURITY_PROFILE": value})


@pytest.mark.parametrize(("env", "variable"), WEAKENING)
def test_standard_leaves_every_setting_as_it_was(env: dict[str, str], variable: str) -> None:
    assert enforce(env) == "standard"
    assert enforce({**env, "FLOW_SECURITY_PROFILE": "standard"}) == "standard"


@pytest.mark.parametrize(("env", "variable"), WEAKENING)
def test_kritis_refuses_a_weakening_setting(env: dict[str, str], variable: str) -> None:
    with pytest.raises(ProfileError, match=variable):
        enforce({**KRITIS, **env})


def test_kritis_names_every_finding_at_once() -> None:
    env = {
        **KRITIS,
        "FLOW_CONNECT_ALLOW_PLAINTEXT": "true",
        "FLOW_CONNECT_URL": "http://connect:8080",
        "FLOW_OIDC_ISSUER": "http://keycloak/realms/papaia",
    }
    found = findings(env)
    assert {f.variable for f in found} == {
        "FLOW_CONNECT_ALLOW_PLAINTEXT",
        "FLOW_CONNECT_URL",
        "FLOW_OIDC_ISSUER",
    }
    with pytest.raises(ProfileError) as caught:
        enforce(env)
    for f in found:
        assert f.variable in str(caught.value)


def test_kritis_accepts_a_hardened_configuration() -> None:
    env = {
        **KRITIS,
        **REGISTRY_MTLS,
        "FLOW_CONNECT_ALLOW_PLAINTEXT": "false",
        "FLOW_OIDC_ISSUER": "https://id.example.test/realms/papaia",
        "FLOW_OIDC_JWKS_URL": "https://keycloak:8443/realms/papaia/protocol/openid-connect/certs",
        "FLOW_CONTROL_URL": "https://flow-control:8445",
        "FLOW_CONTEXT_MODE": "enforce",
        "FLOW_MAIL_ALLOW_PLAINTEXT": "0",
        "FLOW_WORKER_STANDINS": "",
        "FLOW_PROVIDER": "files",
        "FLOW_DSN": "postgresql://u:p@db1,db2/flow?sslmode=verify-full",
        # A forward proxy for CONNECT; TLS runs end to end through it (ADR 0098).
        "FLOW_SIEM_PROXY": "http://10.231.50.10:3128",
    }
    assert findings(env) == []
    assert enforce(env) == "kritis"


def test_every_rule_is_listed_for_the_record() -> None:
    # The ADR lists the same variables; a new rule needs a new line there.
    listed = {variable for variable, _ in security_profile.RULES}
    assert {variable for _, variable in WEAKENING} <= listed


@pytest.mark.parametrize(
    "module",
    [
        "control",
        "api_service",
        "ingress_service",
        "worker",
        "poller_service",
        "egress",
        "provider_host",
    ],
)
def test_every_service_entry_point_enforces_the_profile_first(module: str) -> None:
    source = inspect.getsource(importlib.import_module(f"papaia_flow_services.{module}").main)
    body = source.split(":", 1)[1]
    assert "security_profile.enforce(" in body, module
    assert body.index("security_profile.enforce(") < body.index("asyncio.run("), module
