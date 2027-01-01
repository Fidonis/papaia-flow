"""Static checks of the papaia add-on bundle (ADR 0074, no containers needed)."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import yaml

from papaia_flow_services import edge

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
DEV = Path(__file__).resolve().parents[1] / "compose" / "dev"
OWN = ADDON / "integration" / "papaia-flow"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
COMPOSE_TEXT = (ADDON / "docker-compose.yml").read_text()
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
SERVICES = COMPOSE["services"]
PKI_INIT = (OWN / "pki-init.sh").read_text()
ENV_KEYS = {
    m["k"]
    for m in (
        re.match(r"^#?\s*(?P<k>[A-Z][A-Z0-9_]*)=", line)
        for line in (ADDON / ".env.example").read_text().splitlines()
    )
    if m
}
FLOOR = {
    "employee_ranking",
    "employee_scoring",
    "llm_employee_evaluation",
    "emotion_inference",
    "recruitment_screening",
}


def _networks(service: str) -> set[str]:
    nets = SERVICES[service].get("networks", [])
    return set(nets if isinstance(nets, list) else nets.keys())


def test_no_service_publishes_a_port() -> None:
    assert not [name for name, svc in SERVICES.items() if "ports" in svc]


def test_every_service_is_hardened() -> None:
    for name, svc in SERVICES.items():
        assert svc.get("read_only") is True, name
        assert svc.get("cap_drop") == ["ALL"], name
        assert "no-new-privileges:true" in svc.get("security_opt", []), name


def test_only_the_setup_keeps_capabilities() -> None:
    added = {name for name, svc in SERVICES.items() if svc.get("cap_add")}
    # flow-provider-enrol writes for uid 10001 below a directory of the
    # operator (ADR 0231, test_addon_enrol_static.py).
    assert added == {"flow-pki-init", "flow-provider-enrol"}


def test_every_image_is_a_variable_with_an_exact_default() -> None:
    images = re.findall(r"^\s+image:\s*(.+)$", COMPOSE_TEXT, re.M)
    assert images
    for value in images:
        found = re.fullmatch(r"\$\{([A-Z_]+):-([^}\s]+)\}", value.strip())
        assert found, value
        assert found[1] in {c["image_var"] for c in MANIFEST["components"]}


def test_flow_control_never_joins_the_shared_network() -> None:
    # ADR 0055: flow-control holds the database and the keys; it reaches
    # Keycloak only through the link container.
    assert "app" not in _networks("flow-control")
    assert _networks("flow-idp-link") == {"app", "flow-idp"}
    link = SERVICES["flow-idp-link"]["networks"]["flow-idp"]
    assert link["aliases"] == ["keycloak"]


def test_only_api_and_link_share_the_app_network() -> None:
    shared = {name for name in SERVICES if "app" in _networks(name)}
    # flow-link-in relays signed events of add-ons to flow-ingress (ADR 0118);
    # flow-notice-out relays signed notifications to one receiver (ADR 0120).
    # flow-model-link is the worker's only way to the model gateway (FL-32),
    # flow-prefs-link flow-control's only way to prefs (FL-25) and
    # flow-audit-link its only way to papaia-audit (ADR 0132); flow-hook-relay
    # is the only way to the webhook receiver (ADR 0207).
    # flow-module-relay is the address of flow.runs for the core's own
    # services, the personal area and doctor's probe (ADR 0203).
    assert shared == {
        "flow-api",
        "flow-audit-link",
        "flow-hook-relay",
        "flow-idp-link",
        "flow-link-in",
        "flow-model-link",
        "flow-module-relay",
        "flow-notice-out",
        "flow-prefs-link",
    }
    assert COMPOSE["networks"]["app"]["name"] == MANIFEST["networks"]["app_network"]


def test_the_worker_reaches_the_model_gateway_only_through_its_link() -> None:
    """FL-32, FLO-45-A1, M-02: the worker calls ``http://model-gateway:4000/v1``
    with the module key the core made for Flow, read from a file; the link
    container is its only way there, and the worker stays off the shared
    network. The core attaches the gateway to Flow's network."""
    assert "model-gateway" in MANIFEST["networks"]["attach"]
    link = SERVICES["flow-model-link"]
    assert link["command"] == ["TCP-LISTEN:4000,fork,reuseaddr", "TCP:model-gateway:4000"]
    assert _networks("flow-model-link") == {"app", "flow-model"}
    assert link["networks"]["flow-model"]["aliases"] == ["model-gateway"]
    assert {n for n in SERVICES if "flow-model" in _networks(n)} == {
        "flow-model-link",
        "flow-worker",
    }
    assert COMPOSE["networks"]["flow-model"]["internal"] is True
    worker = SERVICES["flow-worker"]
    url = worker["environment"]["FLOW_LLM_GATEWAY_URL"]
    assert url == "${PAPAIA_FLOW_LLM_GATEWAY_URL-http://model-gateway:4000/v1}"
    # The key comes from the add-on's .env the core writes; flow-pki-init
    # writes it into the worker's own directory, never into an environment
    # value (FLO-53-A1). Compose refuses a secret from the environment in a
    # read-only service.
    assert worker["environment"]["FLOW_LLM_GATEWAY_KEY_FILE"] == "/run/flow/flow-llm.key"
    assert "secrets" not in worker
    assert "secrets" not in COMPOSE
    assert "PAPAIA_MODEL_KEY" not in COMPOSE_TEXT
    assert 'put_secret PAPAIA_MODEL_KEY "$PKI/worker/flow-llm.key" 10001:10001\n' in PKI_INIT
    # flow-control and flow-api check the routes against the catalog only.
    for name in ("flow-control", "flow-api"):
        assert "FLOW_LLM_GATEWAY_KEY_FILE" not in SERVICES[name].get("environment", {}), name


def test_flow_declares_the_model_aliases_it_uses() -> None:
    """M-01, M-03: aliases only, with the features Flow sends."""
    needs = [e["models"]["needs"] for e in MANIFEST["exposes"] if "models" in e]
    assert needs == [
        [
            {
                "alias": "papaia-chat",
                "features": ["chat"],
                "min_context": 8192,
                "max_class": "confidential",
            },
            {
                "alias": "papaia-structured",
                "features": ["chat", "json_schema"],
                "min_context": 8192,
                "max_class": "confidential",
            },
        ]
    ]


def test_workers_have_no_database_network() -> None:
    for name in ("flow-worker", "flow-poller", "provider-files", "provider-schedule"):
        assert "flow-data" not in _networks(name), name


def test_internal_networks_stay_internal() -> None:
    for name, net in COMPOSE["networks"].items():
        if name == "app":
            continue
        assert net.get("internal") is True, name


def test_role_networks_match_the_dev_stack() -> None:
    """The add-on keeps the separation tested in the dev stack (ADR 0036)."""
    dev = yaml.safe_load((DEV / "docker-compose.yml").read_text())["services"]
    for name in ("flow-control", "flow-ingress", "flow-worker", "flow-poller", "provider-schedule"):
        # Providers the add-on does not ship yet (the sql stand-in, M4
        # providers in their dev profiles) are not compared.
        want = {
            n
            for n in dev[name]["networks"]
            if n != "default" and (not n.startswith("flow-p-") or n in COMPOSE["networks"])
        }
        # The dev stack answers llm steps with the stand-in; only the add-on
        # reaches the model gateway (FL-32), the core's prefs (FL-25) and its
        # audit store (ADR 0132). Only the add-on's mail, soap and sql
        # providers redeem the secrets of their connections at flow-ingress,
        # and only its docs provider fetches input artifacts there.
        extra = {"flow-model", "flow-prefs", "flow-audit"}
        if name == "flow-ingress":
            extra |= {"flow-p-mail", "flow-p-docs", "flow-p-soap", "flow-p-sql"}
        assert _networks(name) - extra == want, name


def test_compose_variables_are_documented() -> None:
    used = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", COMPOSE_TEXT))
    assert used - ENV_KEYS <= {"PAPAIA_PROJECT"}


def test_env_prompts_are_documented_and_secrets_generated() -> None:
    assert set(MANIFEST["env_prompts"]) <= ENV_KEYS
    text = (ADDON / ".env.example").read_text()
    for var, prompt in MANIFEST["env_prompts"].items():
        if prompt.get("secret") and prompt.get("optional"):
            # Issued elsewhere and not needed: empty, never generated.
            assert re.search(rf"^{var}=$", text, re.M), var
        elif prompt.get("secret"):
            assert re.search(rf"^{var}=GENERATE_", text, re.M), var


def test_public_url_is_the_address_the_core_gives_the_host_key_flow() -> None:
    # PAPAIA_FLOW_PUBLIC_URL names the same origin as FLOW_HOST (README,
    # "Delegations"); the core gives the host key of integration.nginx its
    # address, also to a non-interactive install.
    hosts = [e["host_key"] for e in MANIFEST["integration"]["nginx"]]
    assert hosts == ["flow", "hooks"]
    prompt = MANIFEST["env_prompts"]["PAPAIA_FLOW_PUBLIC_URL"]
    assert prompt["default_from_core"] == "FLOW_HOST"
    assert re.match(prompt["pattern"], "https://flow.itest.papaia.localhost:57143")


def test_bootstrap_admin_is_a_keycloak_user_id() -> None:
    """ADR 0069: person_id is the Keycloak user id."""
    pattern = MANIFEST["env_prompts"]["PAPAIA_FLOW_BOOTSTRAP_ADMIN"]["pattern"]
    assert re.match(pattern, "b30c1c4e-6af9-5c2f-87af-7672ef1f47b9")
    assert not re.match(pattern, "adam.admin")


# Run by papaia-ctl restore and rollback only (generation 14, ADR 0160);
# deploy/tests/test_ops_stack_static.py checks them.
RESERVED_ACTIONS = ("erasure-replay", "post-restore")
# Runs in the journal service, which holds the local copy; checked by
# deploy/tests/test_erasure_journal_contract_static.py.
JOURNAL_ACTIONS = ("journal-set-aside",)


def test_actions_name_services_of_the_actions_profile() -> None:
    for name, action in MANIFEST["actions"].items():
        if name in RESERVED_ACTIONS + JOURNAL_ACTIONS:
            continue
        svc = SERVICES[action["service"]]
        assert svc["profiles"] == ["actions"]
        assert action["args"] == []
        # The identity provider only, or no network at all (ADR 0099); the
        # smoke test also reaches flow-api and the database on flow-data
        # (FLOW-088, test_addon_smoke_static.py).
        if svc.get("network_mode") == "none":
            assert "networks" not in svc
        elif name == "smoke":
            assert _networks(action["service"]) == {"flow-idp", "flow-data"}
        else:
            assert _networks(action["service"]) == {"flow-idp"}


def test_integration_files_exist() -> None:
    # integration.nginx is the ingress list of generation 12, no file.
    files = {k: v for k, v in MANIFEST["integration"].items() if k != "nginx"}
    assert files
    for path in files.values():
        assert (ADDON / path).is_file(), path


def test_knowledge_entry_delegates_and_names_no_workflow() -> None:
    (source,) = MANIFEST["knowledge"]["sources"]
    (access,) = source["access"]
    assert access["key_tools"] == ["find_workflows"]
    # The catalog id of the entry flow.use names it whatever its audience
    # (ADR 0183); the relay keeps the audience flow.
    assert access["target"] == "flow.use"
    assert access["freshness"] == "live"
    assert source["governance_proposal"]["personal_data"] == "none"


def test_environment_files_carry_their_name() -> None:
    for env in ("dev", "test", "prod"):
        data = json.loads((OWN / f"environment-{env}.json").read_text())
        assert data["name"] == env


def test_codetermination_example_keeps_the_floor() -> None:
    data = tomllib.loads((OWN / "codetermination.example.toml").read_text())
    assert set(data["codetermination"]["forbidden"]) >= FLOOR


def test_idp_setup_needs_no_resources_of_the_dev_stack() -> None:
    data = tomllib.loads((OWN / "idp-setup.toml").read_text())
    assert data["realm"] == "papaia"
    assert "provider-sql" not in data["resources"]


def test_reverse_proxy_exposes_api_and_mcp_only() -> None:
    # The core's proxy forwards the whole host; the way in of flow-api passes
    # only these paths (papaia_flow_services.edge), everything else is 404;
    # /healthz is the liveness of the kit form for the core's doctor (ADR 0203).
    assert edge.PREFIXES == ("/api/", "/mcp/")
    assert frozenset({"/.well-known/security.txt", "/healthz"}) == edge.EXACT
    route = next(e for e in MANIFEST["integration"]["nginx"] if e["host_key"] == "flow")
    assert route["service"] == "flow-api"
    assert str(route["port"]) == SERVICES["flow-api"]["environment"][edge.PORT_ENV]
    # The second host is for webhooks, through their relay only (ADR 0207).
    hooks = next(e for e in MANIFEST["integration"]["nginx"] if e["host_key"] == "hooks")
    assert hooks["service"] == "flow-hook-relay"


def test_librechat_offers_the_use_surface_only() -> None:
    data = yaml.safe_load((ADDON / "integration" / "librechat" / "librechat.yaml").read_text())
    (server,) = data["mcpServers"].values()
    assert server["url"].endswith("/mcp/use")
    assert server["requiresOAuth"] is True


def test_control_and_ingress_report_readiness_on_a_loopback_probe_port() -> None:
    # ADR 0110: /readyz on FLOW_PROBE_PORT (loopback); a standby control is ready.
    for name in ("flow-control", "flow-ingress"):
        svc = SERVICES[name]
        port = svc["environment"]["FLOW_PROBE_PORT"]
        assert "FLOW_PROBE_HOST" not in svc["environment"], name
        test = " ".join(svc["healthcheck"]["test"])
        assert f"http://127.0.0.1:{port}/readyz" in test, name
        assert svc["healthcheck"]["start_period"], name


def test_routed_services_have_time_to_drain() -> None:
    # ADR 0110: not ready for FLOW_DRAIN_DELAY_S (default 5 s), then in-flight work.
    for name in ("flow-api", "flow-ingress", "flow-control"):
        grace = str(SERVICES[name].get("stop_grace_period", "10s"))
        assert grace.endswith("s") and int(grace.removesuffix("s")) >= 30, name  # noqa: PLR2004


PROCESSES = (
    "flow-control",
    "flow-api",
    "flow-ingress",
    "flow-worker",
    "flow-poller",
    "flow-egress",
    "provider-files",
    "provider-schedule",
)


def test_every_flow_process_takes_the_platform_security_profile() -> None:
    # ADR 0110: one platform-wide switch, standard unless the core says otherwise.
    assert "PAPAIA_SECURITY_PROFILE" in ENV_KEYS
    for name in PROCESSES:
        env = SERVICES[name]["environment"]
        assert env["FLOW_SECURITY_PROFILE"] == "${PAPAIA_SECURITY_PROFILE:-standard}", name


def test_other_modules_reach_flow_api_only_through_the_relay() -> None:
    # ADR 0127, FLOW-P01: one relay on the module network, alias papaia-flow-api;
    # on the app network as well, under the same alias, for the core's own
    # services (me-web, doctor's probe; ADR 0203).
    relay = SERVICES["flow-module-relay"]
    assert "profiles" not in relay  # runs whenever Flow runs (ADR 0173)
    assert relay["command"] == ["flow-module-relay"]
    assert _networks("flow-module-relay") == {"app", "flow-relay", "flow-modules"}
    assert relay["networks"]["flow-modules"]["aliases"] == ["papaia-flow-api"]
    assert relay["networks"]["app"]["aliases"] == ["papaia-flow-api"]
    members = {n for n in SERVICES if "flow-modules" in _networks(n)}
    # flow-link-in relays signed events of add-ons (ADR 0204), in every installation.
    assert members == {"flow-module-relay", "flow-link-in"}
    assert {n for n in SERVICES if "flow-relay" in _networks(n)} == {
        "flow-api",
        "flow-module-relay",
    }
    modules = COMPOSE["networks"]["flow-modules"]
    assert modules["internal"] is True
    assert modules["name"] == "${PAPAIA_PROJECT:-papaia}-papaia-flow-modules"
    env = relay["environment"]
    assert env["FLOW_RELAY_UPSTREAM"] == "https://flow-api:8444"
    (mount,) = [v for v in relay["volumes"] if isinstance(v, dict)]
    assert mount["read_only"] is True and mount["volume"]["subpath"] == "relay"
    assert "relay/api-ca.pem" in (OWN / "pki-init.sh").read_text()
    # The catalog entry for other modules names the relay, never flow-api
    # (ADR 0130); only the personal area, attached as me-web, reaches
    # flow-api itself (ADR 0124, ADR 0142).
    (offer,) = [e for e in MANIFEST["exposes"] if e["id"] == "flow.runs"]
    assert offer["kind"] == "rest"
    assert offer["address"] == {"service": "flow-module-relay", "port": 8080}
    assert offer["audience"] == "flow"


def test_the_deputy_period_is_the_suite_setting() -> None:
    # ADR 0126: flow-api reads the suite variable; the manifest declares the
    # widest bound, the runtime bound narrows it.
    env = SERVICES["flow-api"]["environment"]
    assert env["PAPAIA_DEPUTY_MAX_DAYS"] == "${PAPAIA_DEPUTY_MAX_DAYS:-90}"
    assert "PAPAIA_DEPUTY_MAX_DAYS" in ENV_KEYS
    group = next(g for g in MANIFEST["personal_settings"]["groups"] if g["id"] == "deputies")
    until = next(f for f in group["item"]["fields"] if f["key"] == "until")
    assert until["max_days"] == 1095  # noqa: PLR2004


def test_internal_tls_comes_from_the_suite_pki_only() -> None:
    # ADR 0128: every switch is ${PAPAIA_PKI_DIR:+...}; each service mounts its
    # own directory read-only; the manifest requests exactly these services.
    requested = {s["name"]: s for s in MANIFEST["pki"]["services"]}
    assert set(requested) == {
        "flow-db",
        "flow-control",
        "flow-api",
        "flow-ingress",
        "flow-module-relay",
        "flow-hook-relay",
        "flow-link-in",
    }
    assert requested["flow-db"]["uid"] == 999  # noqa: PLR2004 - postgres of the image
    assert requested["flow-db"]["server"]["dns"] == ["flow-db"]
    assert requested["flow-module-relay"]["server"]["dns"] == ["papaia-flow-api"]
    # The core writes a directory only for a server or a client certificate
    # and refuses an entry with neither (core 1.10.0, docs/pki.md).
    for name, entry in requested.items():
        assert entry.get("server") or entry.get("client") is True, name
    # flow-control and flow-ingress serve nothing with the suite PKI and need
    # only ca.crt; each takes a client certificate for the directory. The
    # platform audit takes the core's audit certificate instead (ADR 0132).
    for name in ("flow-control", "flow-ingress"):
        assert requested[name]["client"] is True, name
        assert "server" not in requested[name], name
    # The relay flow-link-in passes bytes and holds no key (ADR 0204): its
    # directory goes to flow-ingress, which serves the listener behind it.
    link_tls = "${PAPAIA_PKI_DIR:-./pki}/papaia-flow/flow-link-in:/etc/papaia-flow/link-tls:ro"
    assert requested["flow-link-in"]["server"]["dns"] == ["flow-link-in"]
    # The core names a service by its container name, else its service name,
    # or an alias; under kritis one of them must be a name of the certificate.
    assert SERVICES["flow-link-in"].get("container_name", "flow-link-in") == "flow-link-in"
    assert "volumes" not in SERVICES["flow-link-in"]
    for name in set(requested) - {"flow-link-in"}:
        mounts = [
            v for v in SERVICES[name]["volumes"] if isinstance(v, str) and "PAPAIA_PKI_DIR" in v
        ]
        expected = [f"${{PAPAIA_PKI_DIR:-./pki}}/papaia-flow/{name}:/etc/papaia-flow/tls:ro"]
        assert mounts == expected + ([link_tls] if name == "flow-ingress" else []), name
    assert [n for n, s in SERVICES.items() if link_tls in (s.get("volumes") or [])] == [
        "flow-ingress"
    ]
    ingress = SERVICES["flow-ingress"]["environment"]
    assert ingress["FLOW_LINK_CERT"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/link-tls/tls.crt}"
    assert ingress["FLOW_LINK_KEY"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/link-tls/tls.key}"
    assert ingress["FLOW_LINK_TLS_DIR"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/link-tls}"
    for name in ("flow-control", "flow-api", "flow-ingress"):
        env = SERVICES[name]["environment"]
        assert env["FLOW_DSN"].endswith(
            "/flow${PAPAIA_PKI_DIR:+?sslmode=verify-full&sslrootcert=/etc/papaia-flow/tls/ca.crt}"
        ), name
        assert env["FLOW_SUITE_TLS_DIR"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/tls}"
    db = SERVICES["flow-db"]
    assert db["environment"]["FLOW_DB_TLS"] == "${PAPAIA_PKI_DIR:+on}"
    start = (OWN / "postgres" / "flow-db-start.sh").read_text()
    assert "exec docker-entrypoint.sh postgres\n" in start  # unchanged without the PKI
    assert "ssl_min_protocol_version=TLSv1.3" in start
    hba = (OWN / "postgres" / "pg_hba-tls.conf").read_text()
    assert re.search(r"^hostnossl\s+all\s+all\s+all\s+reject$", hba, re.M)
    relay = SERVICES["flow-module-relay"]["environment"]
    assert relay["FLOW_RELAY_CERT"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/tls/tls.crt}"
    # The whole PKI directory is never mounted, and no Flow CA key comes from it.
    assert "${PAPAIA_PKI_DIR}:" not in COMPOSE_TEXT
    assert "PAPAIA_PKI_DIR" in ENV_KEYS


def test_the_link_bridge_trusts_the_bundle_of_the_suite_pki_inside() -> None:
    """ADR 0198: the link bridge checks https addresses inside the
    installation (the TLS bridge of the search server) against the CA bundle
    of the suite PKI, mounted read-only on its own; no other file of the PKI
    and nothing of the core's folder personal-settings/ (ADR 0184)."""
    bundle = "${PAPAIA_PKI_DIR:-./pki}/ca-bundle.crt:/etc/papaia-flow/ca-bundle.crt:ro"
    bridge = SERVICES["provider-link"]
    pki = [v for v in bridge["volumes"] if isinstance(v, str) and "PAPAIA_PKI_DIR" in v]
    assert pki == [bundle]
    env = bridge["environment"]
    assert env["FLOW_LINK_PLATFORM_CA"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/ca-bundle.crt}"
    # Only the bridge and the smoke test read the bundle.
    readers = {n for n, s in SERVICES.items() if bundle in (s.get("volumes") or [])}
    assert readers == {"provider-link", "flow-smoke"}
    assert "SSL_CERT_FILE" not in env


# -- the exit of the platform and its protected hosts (FLO-56-A2, ADR 0131) ----------

EGRESS_NET = "${PAPAIA_PROJECT:-papaia}-papaia-flow-egress"
SECURITY_DIR = "/etc/papaia/security"


def test_flow_egress_leaves_only_through_the_exit_of_the_platform() -> None:
    """The former outside leg of flow-egress is an internal network the
    platform joins its exit to. Only the network shared with the reverse
    proxy of the platform is not internal; no provider, worker or
    flow-egress is on it."""
    outside = COMPOSE["networks"]["flow-outside"]
    assert outside == {"name": EGRESS_NET, "internal": True}
    assert {n for n in SERVICES if "flow-outside" in _networks(n)} == {"flow-egress"}
    not_internal = {n for n, net in COMPOSE["networks"].items() if net.get("internal") is not True}
    assert not_internal == {"app"}
    on_app = {n for n in SERVICES if "app" in _networks(n)}
    assert "flow-egress" not in on_app
    assert not {n for n in on_app if n.startswith(("provider-", "flow-worker", "flow-poller"))}
    assert SERVICES["flow-egress"]["environment"]["FLOW_EGRESS_UPSTREAM"] == (
        "egress-papaia-flow:3128"
    )


def test_the_manifest_declares_the_egress_network_without_a_target() -> None:
    """The reference stack reaches nothing outside; targets are added by the
    operator in the declaration, never by a workflow."""
    assert MANIFEST["networks"]["egress"] == {"network": EGRESS_NET, "allow": []}
    assert MANIFEST["networks"]["egress"]["network"] != MANIFEST["networks"]["app_network"]
    assert min(MANIFEST["requires"]["addon_api"]) >= 7  # noqa: PLR2004 - networks.egress


def test_control_and_egress_read_the_protected_hosts_of_the_platform() -> None:
    for name in ("flow-control", "flow-egress"):
        svc = SERVICES[name]
        assert svc["environment"]["FLOW_PROTECTED_HOSTS"] == f"{SECURITY_DIR}/protected-hosts.yaml"
        mounts = [v for v in svc["volumes"] if isinstance(v, dict) and v["target"] == SECURITY_DIR]
        # The directory, not the file: the platform replaces the file on every change.
        assert mounts == [
            {
                "type": "bind",
                "source": "${PAPAIA_CONFIG_DIR:?set in .env}/security",
                "target": SECURITY_DIR,
                "read_only": True,
            }
        ], name
    readers = {
        n
        for n, svc in SERVICES.items()
        if any(
            isinstance(v, dict) and v.get("target") == SECURITY_DIR for v in svc.get("volumes", [])
        )
    }
    assert readers == {"flow-control", "flow-egress"}


def test_only_the_acting_services_mount_the_halt_folder_read_only() -> None:
    # ADR 0134: flow-control and the worker read the halt of the platform. The
    # folder is mounted, never the file (it is replaced by a rename), read-only,
    # and Compose does not create it: the core does.
    mounted = set()
    for name, service in SERVICES.items():
        mounts = [
            v
            for v in service.get("volumes", [])
            if isinstance(v, dict) and str(v.get("source", "")).endswith("/state")
        ]
        env = service.get("environment") or {}
        if not mounts:
            assert "FLOW_HALT_DIR" not in env, name
            continue
        (mount,) = mounts
        assert mount == {
            "type": "bind",
            "source": "${PAPAIA_CONFIG_DIR:?set in .env}/state",
            "target": "/run/papaia-halt",
            "read_only": True,
            "bind": {"create_host_path": False},
        }, name
        if name == "flow-doctor":
            # The diagnosis reads it at its default --halt-dir (FLO-44-A2).
            assert "--halt-dir" not in service["command"]
        else:
            assert env["FLOW_HALT_DIR"] == "/run/papaia-halt", name
        mounted.add(name)
    assert mounted == {"flow-control", "flow-worker", "flow-doctor"}
    assert "halt.json:" not in COMPOSE_TEXT


def test_every_gallery_template_finds_its_values_on_the_platform() -> None:
    """A template that names `env.<value>` can be taken in the add-on only when
    the environment files of the bundle set it; the default model is an alias
    every model gateway of the core has."""
    package = ADDON.parents[1] / "packages"
    shipped = [
        *(package / "flow-services/src/papaia_flow_services/templates").glob("*.yaml"),
        *(package / "flow-definition/src/papaia_flow_definition/templates").glob("*/workflow.yaml"),
    ]
    used = {v for p in shipped for v in re.findall(r"\benv\.([a-z_]+)", p.read_text("utf-8"))}
    assert "default_model" in used
    needs = {n["alias"] for e in MANIFEST["exposes"] if "models" in e for n in e["models"]["needs"]}
    for name in ("dev", "test", "prod"):
        path = ADDON / "integration/papaia-flow" / f"environment-{name}.json"
        values = json.loads(path.read_text("utf-8"))["values"]
        assert used <= set(values), name
        assert values["default_model"] in needs
