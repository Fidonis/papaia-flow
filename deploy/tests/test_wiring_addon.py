"""The add-on builds the same adapters as before the wiring existed (ADR 0109).

Central no-regression test of the integrated path: the environment of
``deploy/papaia-addon/docker-compose.yml`` is read as the core would see it
(``${VAR:-default}`` resolved, required values set to test values, files
under ``/run/flow`` replaced by generated test keys) and handed to the
composition root.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from papaia_flow_contract.context import ContextAssertions
from papaia_flow_release.drift import detect
from papaia_flow_release.evaluation import llm_steps
from papaia_flow_release.lock import LockFile, build
from papaia_flow_release.routes import CLASS, platform_routes
from papaia_flow_services import connected_services, security_profile, wiring
from papaia_flow_services.broker import SubjectVault
from papaia_flow_services.control import load_environment
from papaia_flow_services.directory import Directory, KeycloakDirectory
from papaia_flow_services.exchange import KeycloakExchange, StepAuth
from papaia_flow_services.llm_control import LlmControl
from papaia_flow_services.oidc import ClaimMapping, Jwks, OidcVerifier
from papaia_flow_services.secret_store import BuiltinSecrets
from release_cases import registry

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy" / "papaia-addon" / "docker-compose.yml"
ISSUER = "https://id.example.test/realms/papaia"
# FLOW_HOST is an https origin by the pattern of its prompt (papaia-app.yaml).
REQUIRED = {"OIDC_ISSUER": ISSUER, "FLOW_HOST": "https://flow.example.test"}
_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?:(:?[-?])([^}]*))?\}")


def _resolve(value: str) -> str:
    def one(match: re.Match[str]) -> str:
        name, op, arg = match.group(1), match.group(2), match.group(3)
        if name in REQUIRED:
            return REQUIRED[name]
        if op in {":-", "-"}:
            return arg or ""
        if op in {":?", "?"}:
            return f"test-{name.lower()}"
        return ""

    return _VAR.sub(one, value)


def service_env(service: str) -> dict[str, str]:
    compose = yaml.safe_load(COMPOSE.read_text("utf-8"))
    env = compose["services"][service].get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    # An empty value is an unset setting for the core, as compose passes it.
    return {k: _resolve(str(v)) for k, v in env.items() if _resolve(str(v)) != ""}


def _pem(path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def _identity(directory: Path, name: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    _pem(directory / f"{name}.pem")
    (directory / f"{name}-jwks.json").write_text('{"keys": [{"kid": "' + name + '-k"}]}')


@pytest.fixture
def control_env(tmp_path: Path) -> dict[str, str]:
    env = service_env("flow-control")
    run = tmp_path / "run"
    run.mkdir()
    out = {}
    for name, value in env.items():
        out[name] = (
            str(run / value.removeprefix("/run/flow/")) if value.startswith("/run/flow/") else value
        )
    _pem(Path(out["FLOW_IDP_CLIENT_KEY"]))
    _pem(Path(out["FLOW_CONTEXT_KEY"]))
    Path(out["FLOW_IDP_IDENTITY_KEYS"]).mkdir()
    _identity(Path(out["FLOW_DIRECTORY_IDP_KEYS"]), "flow-directory")
    keys = Path(out["FLOW_SECRET_KEYS"])
    keys.mkdir()
    (keys / "k1.key").write_bytes(os.urandom(32))
    (keys / "k1.key").chmod(0o600)
    return out


def test_addon_environment_is_read() -> None:
    env = service_env("flow-control")
    assert env["FLOW_DIRECTORY_SOURCE"] == "idp"
    assert env["FLOW_OIDC_ISSUER"] == ISSUER
    assert env["FLOW_IDP_TOKEN_URL"].endswith("/realms/papaia/protocol/openid-connect/token")
    # The add-on sets every address, so it never discovers (ADR 0109).
    assert "FLOW_OIDC_JWKS_URL" in env
    for name in ("FLOW_OIDC_ROLES_CLAIM", "FLOW_OIDC_ALGORITHMS", "FLOW_STEP_TOKENS"):
        assert name not in env


def test_addon_reads_the_groups_of_the_core_realm() -> None:
    """The core's realm names the group paths "groups"; flow-api and
    flow-control read them there, so sharing with and approval by a group
    take effect (probe installation of 2026-12-25)."""
    for service in ("flow-api", "flow-control"):
        env = service_env(service)
        assert env["FLOW_OIDC_GROUPS_CLAIM"] == "groups"
        claims = {"groups": ["/hr/leads"], "kc_groups": ["/other"]}
        assert ClaimMapping.from_env(env).groups_of(claims) == frozenset({"/hr/leads"})


def test_pki_init_leaves_the_journal_socket_alone() -> None:
    """flow-lifecycle replaces a stale socket itself; pki-init removing it on
    a later start broke the running service (probe installation of 2026-12-25)."""
    init_sh = Path(__file__).parents[1] / "papaia-addon/integration/papaia-flow/pki-init.sh"
    init = init_sh.read_text("utf-8")
    assert not re.search(r"^\s*rm[^\n]*journal\.sock", init, re.M)


def test_flow_control_builds_the_platform_adapters(control_env: dict[str, str]) -> None:
    pool: Any = object()
    secrets = wiring.secret_store(control_env, pool)
    assert type(secrets) is BuiltinSecrets
    vault = wiring.subject_vault(control_env, pool, secrets)
    assert type(vault) is SubjectVault
    assert type(vault.verifier) is OidcVerifier
    assert vault.verifier.issuer == ISSUER
    assert vault.verifier.audience == "flow"
    # A caller run started on the MCP surface use hands over a token for
    # papaia-flow-use (ADR 0183).
    assert vault.verifier.surfaces == {"papaia-flow-use", "papaia-flow-me"}
    assert vault.verifier.mapping == ClaimMapping(groups="groups")
    assert type(vault.verifier.keys) is Jwks

    auth = wiring.step_auth(control_env, vault)
    assert type(auth) is StepAuth
    assert type(auth.exchange) is KeycloakExchange
    assert auth.exchange.token_url == control_env["FLOW_IDP_TOKEN_URL"]
    assert auth.exchange.issuer == ISSUER
    # ISB-P01, RE-01: the engine exchanges; flow is only the audience of the API.
    assert auth.exchange.client_id == "flow-engine"
    assert auth.exchange.api_audience == "flow"
    assert auth.exchange.kid == "flow-idp-1"
    assert auth.exchange.identity_keys == {}
    assert auth.exchange.mapping == ClaimMapping(groups="groups")
    assert type(auth.assertions) is ContextAssertions
    assert auth.resources == {}
    assert auth.vault is vault

    directory, reader, interval = wiring.directory_parts(control_env, pool)
    assert type(directory) is Directory
    assert directory.source == "idp"
    assert type(reader) is KeycloakDirectory
    assert reader.admin_base == "https://keycloak:8443/admin/realms/papaia"
    assert interval == 300.0


def test_flow_api_builds_the_platform_verifier() -> None:
    env = service_env("flow-api")
    http = httpx.AsyncClient()
    verifier = wiring.verifier(env, http)
    assert type(verifier) is OidcVerifier
    assert verifier.issuer == ISSUER
    assert verifier.audience == "flow"
    assert verifier.mapping == ClaimMapping(groups="groups")
    assert type(verifier.keys) is Jwks
    assert verifier.keys.url == env["FLOW_OIDC_JWKS_URL"]


def test_flow_worker_calls_the_model_gateway_in_the_addon(tmp_path: Path) -> None:
    """FL-32: in the add-on llm@1 goes through the platform gateway with the
    key file Compose hands over; the operator may switch it off with an
    empty address (no model steps then)."""
    env = service_env("flow-worker")
    assert env["FLOW_LLM_GATEWAY_URL"] == "http://model-gateway:4000/v1"
    key = tmp_path / "flow-llm.key"
    key.write_text("placeholder-module-key\n", encoding="utf-8")
    local, evaluate = wiring.language_model(
        {**env, "FLOW_LLM_GATEWAY_KEY_FILE": str(key)}, httpx.AsyncClient()
    )
    assert set(local) == {"llm", "llm.tools"}
    assert evaluate is not None
    off = {k: v for k, v in env.items() if k != "FLOW_LLM_GATEWAY_URL"}
    assert wiring.language_model(off, httpx.AsyncClient()) == ({}, None)


CHAT = {"alias": "papaia-chat", "features": ["chat"], "context": 8192, "max_class": "internal"}
MODEL_STEP = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: catalog-route, folder: ops, title: Catalog route}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-sa}
  triggers:
    - {id: go, type: api@1}
  steps:
    - id: classify
      type: llm@1
      model: papaia-chat
      system: "Classify the request."
      input: {text: "${trigger.data.text}"}
      output_schema:
        type: object
        required: [intent]
        properties: {intent: {enum: [offer, question]}}
      tests:
        min_pass: 0.5
        cases:
          - input: {text: "Offer for 20 chairs, please."}
            expect: {schema: true, fields: {intent: offer}}
          - input: {text: "When do you open?"}
            expect: {schema: true, fields: {intent: question}}
"""


def _stack_environment(service: str, catalog: Path) -> Any:
    """The environment ``service`` builds at its start in the stack, from its
    Compose settings, with the catalog the core renders at ``catalog``."""
    env = {**service_env(service), "PAPAIA_MODE": "suite"}
    assert env["FLOW_PLATFORM_CATALOG"] == "/etc/flow/platform/services.json", service
    env["FLOW_PLATFORM_CATALOG"] = str(catalog)
    shipped = ROOT / "deploy/papaia-addon/integration/papaia-flow/environment-prod.json"
    assert env["FLOW_ENVIRONMENT"] == "/etc/flow/environment.json", service
    return connected_services.environment_for(load_environment(str(shipped)), env, stack=True)


def _catalog(tmp_path: Path, *models: dict[str, Any]) -> Path:
    path = tmp_path / "services.json"
    data = {
        "format": "papaia.platform-services/1",
        "generated_at": "2026-11-22T08:00:00Z",
        "addon_api": 12,
        "identity": {
            "issuer": ISSUER,
            "token_endpoint_internal": "https://keycloak:8443/realms/papaia/token",
            "jwks_uri_internal": "https://keycloak:8443/realms/papaia/certs",
        },
        "services": [],
        "models": list(models),
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_the_check_and_the_claim_see_the_same_catalog_routes(tmp_path: Path) -> None:
    """FLO-45-A8, ADR 0155: in the shipped add-on flow-api (release check,
    lock pins) and flow-control (claim, drift) take the model routes from
    the platform catalog, so a step on a catalog alias is approved, pinned
    with the catalog route's digest and admitted at the claim."""
    catalog = _catalog(tmp_path, CHAT)
    expected = platform_routes([CHAT])["papaia-chat"]
    api = _stack_environment("flow-api", catalog)
    control = _stack_environment("flow-control", catalog)
    assert api.model_routes.routes == control.model_routes.routes == {"papaia-chat": expected}
    assert api.model_routes.digest == control.model_routes.digest

    result = build(MODEL_STEP, registry(), api)
    assert result.issues == [], result.issues
    assert result.lock is not None
    lock = result.lock.to_dict()
    (pinned,) = [step["route"] for step in llm_steps(lock).values()]
    assert pinned["digest"] == expected.digest
    # flow-control finds no drift against the pin and checks the claim
    # against the same route: the class of the alias passes, one above it
    # is refused before any budget is read.
    assert detect(LockFile.from_dict(lock), registry(), control).entries == []
    claim = LlmControl(cast(Any, None), control.model_routes)
    assert claim.routes.refusal("papaia-chat", "internal") == ""
    assert asyncio.run(_admit(claim, "confidential")) == (CLASS, None)


async def _admit(control: LlmControl, data_class: str) -> tuple[str, int | None]:
    return await control.admit(
        run_id=1,
        workflow="catalog-route",
        environment="prod",
        deployment_digest="d",
        model="papaia-chat",
        data_class=data_class,
        max_tokens=10,
    )


def test_in_the_stack_flow_api_refuses_a_class_above_the_catalog_alias(tmp_path: Path) -> None:
    """FLO-45-A8: refused when submitted, against the catalog, not against
    a list of Flow's own."""
    api = _stack_environment("flow-api", _catalog(tmp_path, CHAT))
    result = build(
        MODEL_STEP.replace("data_class: internal", "data_class: personal"), registry(), api
    )
    assert [i.code for i in result.issues] == ["FLOW-MODEL-CLASS"]


@pytest.mark.parametrize(
    "service",
    [
        "flow-control",
        "flow-api",
        "flow-ingress",
        "flow-worker",
        "flow-poller",
        "flow-egress",
        "provider-files",
        "provider-schedule",
    ],
)
def test_the_addon_defaults_pass_the_profile_kritis(service: str) -> None:
    # ADR 0110: the shipped settings weaken nothing; kritis refuses only what
    # an operator turns on.
    env = {**service_env(service), "FLOW_SECURITY_PROFILE": "kritis"}
    if service == "flow-worker":
        # The core's gateway speaks http today; under kritis the operator
        # names its TLS address (ADR 0111) or switches model steps off with
        # an empty PAPAIA_FLOW_LLM_GATEWAY_URL. Nothing else is refused.
        assert [f.variable for f in security_profile.findings(env)] == ["FLOW_LLM_GATEWAY_URL"]
        env = {k: v for k, v in env.items() if k != "FLOW_LLM_GATEWAY_URL"}
    assert security_profile.findings(env) == []
    plaintext = {**env, "FLOW_CONNECT_ALLOW_PLAINTEXT": "true"}
    assert [f.variable for f in security_profile.findings(plaintext)] == [
        "FLOW_CONNECT_ALLOW_PLAINTEXT"
    ]


def test_the_approval_at_install_is_a_setting_of_the_installation() -> None:
    # ADR 0122 as changed by ADR 0141: off unless switched on (FLO-58),
    # refused on under kritis; the ceiling of writes defaults to internal and
    # reaches the policy of flow-control.
    from papaia_flow_services import link_install  # noqa: PLC0415

    env = service_env("flow-control")
    assert "FLOW_LINK_APPROVE_AT_INSTALL" not in env
    assert env["FLOW_LINK_INSTALL_MAX_CLASS"] == "internal"
    policy = link_install.policy_from(env)
    assert (policy.enabled, policy.ceiling) == (False, "internal")
    switched = link_install.policy_from({**env, "FLOW_LINK_APPROVE_AT_INSTALL": "on"})
    assert switched.enabled is True
    kritis = link_install.policy_from({**env, "FLOW_SECURITY_PROFILE": "kritis"})
    assert kritis.enabled is False
    compose = COMPOSE.read_text("utf-8")
    assert "${PAPAIA_FLOW_LINK_APPROVE_AT_INSTALL:-}" in compose
    assert "${PAPAIA_FLOW_LINK_INSTALL_MAX_CLASS:-internal}" in compose
    # Nothing is known to be inside until the operator names it.
    assert "${PAPAIA_FLOW_LINK_INTERNAL_HOSTS:-}" in compose
    assert policy.internal_hosts == frozenset()
