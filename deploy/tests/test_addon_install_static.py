"""Install in the stack without manual work, present in catalog and manager
(FLO-44, FLO-49, PLT-31; FL-31, FL-20, A-01, A-02).

Pairing P33 (core installer -> Flow): the installer of the core installs and
starts the bundle; nothing is edited by hand and no token lies as a file on
the host (T58). The core's realm sync creates the realm objects from the
manifest, the core's proxy serves the host of `integration.nginx`
(generation 12), and the catalog lists Flow with name, description, version
and state. No container is needed for these checks.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from papaia_flow_services import edge, names, relay_routes

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST_TEXT = (ADDON / "papaia-app.yaml").read_text(encoding="utf-8")
MANIFEST = yaml.safe_load(MANIFEST_TEXT)
COMPOSE_TEXT = (ADDON / "docker-compose.yml").read_text(encoding="utf-8")
COMPOSE = yaml.safe_load(COMPOSE_TEXT)
SERVICES: dict[str, Any] = COMPOSE["services"]
ENV_EXAMPLE = (ADDON / ".env.example").read_text(encoding="utf-8")
README = (ADDON / "README.md").read_text(encoding="utf-8")

# Fields and shapes of the generation-12 ingress list as the core checks them.
INGRESS_FIELDS = {"host_key", "service", "port", "websocket", "max_body"}
HOST_KEY = re.compile(r"[a-z][a-z0-9-]{0,62}")
MAX_BODY = re.compile(r"[1-9][0-9]{0,5}[kmg]?")
# Named targets of Flow (address scheme of the platform, oberflaeche 2.5).
TARGETS = {
    "task": {"pattern": "/tasks/{task_id}", "after_done": "/tasks"},
    "tasks": {"pattern": "/tasks"},
    "run": {"pattern": "/runs/{run_id}"},
    "workflow": {"pattern": "/workflows/{workflow_id}"},
    "form": {"pattern": "/forms/{form_id}"},
    "delegation": {"pattern": "/delegation"},
}


def _console() -> dict[str, Any]:
    (entry,) = [e for e in MANIFEST["exposes"] if e["kind"] == "ui"]
    assert isinstance(entry, dict)
    return entry


def _commands() -> list[str]:
    found = []
    for service in SERVICES.values():
        for key in ("command", "entrypoint"):
            value = service.get(key) or []
            found.extend(value if isinstance(value, list) else [value])
    return [str(part) for part in found]


def _networks(name: str) -> set[str]:
    nets = SERVICES[name].get("networks", [])
    return set(nets if isinstance(nets, list) else nets)


# -- T58: no token file on the host -------------------------------------------------


def test_no_service_reads_a_token_file_from_the_host() -> None:
    # P33 (T58): the bundle asks the operator for no token and mounts none.
    assert not [part for part in _commands() if "token-file" in part]
    for text in (COMPOSE_TEXT, MANIFEST_TEXT, ENV_EXAMPLE):
        assert "admin-token" not in text
        assert "admin token" not in text.lower()


def test_the_stack_leaves_the_realm_to_the_realm_sync_of_the_core() -> None:
    # FL-21: idp-setup never runs in the stack; the core creates clients, roles
    # and scopes from the manifest.
    assert "idp-setup" not in MANIFEST["actions"]
    assert "flow-idp-setup" not in SERVICES
    assert "flow-idp-setup" not in MANIFEST["local_ca_env"]


def test_install_notes_ask_for_no_manual_step() -> None:
    # FLO-44-A1: no file edited and no entry created by hand in an admin UI.
    notes = " ".join(MANIFEST["install_notes"])
    for manual in ("nginx-proxy-manager", "idp-setup", "admin-token", "administration token"):
        assert manual not in notes, manual


def test_the_pairing_of_the_task_list_is_documented() -> None:
    # FL-23: the personal area reads its task list over REST with a token for the
    # audience of the entry that declares list_tasks; only a pairing grants it.
    (audience,) = {
        entry["audience"]
        for entry in MANIFEST["exposes"]
        for operation in entry.get("operations", [])
        if operation["name"] == "list_tasks" and operation["via"] == "rest"
    }
    approve = f"papaia-ctl pairing approve --client=papaia-me --audience={audience} --effects=r"
    for text in (README, " ".join(MANIFEST["install_notes"])):
        assert re.search(rf"{re.escape(approve)}(?!\w)", text)
        assert "Meine Aufgaben" in text


def test_the_pairing_of_the_messenger_is_documented() -> None:
    # ADR 0232: the relay names the client, only the pairing the operator
    # confirms gives it a token for the audience of the entry with start_run.
    (audience,) = {
        entry["audience"]
        for entry in MANIFEST["exposes"]
        for operation in entry.get("operations", [])
        if operation["name"] == "start_run"
    }
    client = f"--client={relay_routes.MESSENGER}"
    # Its one route writes: the pairing asks for no reading.
    approve = f"papaia-ctl pairing approve {client} --audience={audience} --effects=w"
    for text in (README, " ".join(MANIFEST["install_notes"])):
        assert re.search(rf"{re.escape(approve)}(?!\w)", text)


def test_the_doctor_runs_without_a_token() -> None:
    # FLO-44-A2: the diagnosis of the bundle reads the catalog, the halt folder
    # and the public discovery of the realm; it holds no credential.
    action = MANIFEST["actions"]["doctor"]
    doctor = SERVICES[action["service"]]
    command = doctor["command"]
    assert command[:2] == ["flow-doctor", "--bundle"]
    assert "--admin-token-file" not in command
    sources = {str(v.get("source")): v for v in doctor["volumes"] if isinstance(v, dict)}
    platform = sources["${PAPAIA_CONFIG_DIR:?set in .env}/platform"]
    assert platform["read_only"] is True
    assert platform["target"] == "/etc/flow/platform"
    halt = sources["${PAPAIA_CONFIG_DIR:?set in .env}/state"]
    assert halt["read_only"] is True
    assert halt["target"] == "/run/papaia-halt"
    # Not the add-on's own config folder: nothing of the operator is read.
    assert "${PAPAIA_CONFIG_DIR:?set in .env}/addons/papaia-flow" not in sources
    assert _networks(action["service"]) == {"flow-idp"}
    # What flow-control reports of the directory of persons (ADR 0061): the
    # volume is read-only here, and only flow-control writes into it.
    status = sources["flow-status"]
    assert status["read_only"] is True
    assert status["target"] == "/run/flow-status"
    control = SERVICES["flow-control"]
    assert "flow-status:/var/lib/flow/status" in control["volumes"]
    assert control["environment"]["FLOW_DIRECTORY_REPORT"] == "/var/lib/flow/status/directory.json"
    holders = {n for n, s in SERVICES.items() if "flow-status" in str(s.get("volumes"))}
    assert holders == {"flow-control", "flow-doctor", "flow-pki-init"}


# -- ingress of the core (generation 12) --------------------------------------------


def test_the_core_serves_the_flow_host() -> None:
    # FLO-44-A1: the core's proxy creates the host; no fragment to copy.
    route = next(e for e in MANIFEST["integration"]["nginx"] if e["host_key"] == "flow")
    assert set(route) <= INGRESS_FIELDS
    assert HOST_KEY.fullmatch(route["host_key"])
    assert route["host_key"] == "flow"
    assert route["service"] == "flow-api"
    assert route["websocket"] is False
    assert MAX_BODY.fullmatch(route["max_body"])
    api = SERVICES["flow-api"]
    assert int(api["environment"][edge.PORT_ENV]) == route["port"]
    assert route["port"] != int(api["environment"]["FLOW_API_PORT"])
    # The proxy joins the app network of the add-on and reaches flow-api there.
    assert "app" in _networks("flow-api")
    assert not (ADDON / "integration" / "infra" / "nginx").exists()


_INTERPOLATION = re.compile(r"\$\{([A-Z0-9_]+)(?::([-+?])([^}]*))?\}")


def _interpolate(value: str, dotenv: dict[str, str]) -> str:
    """Compose interpolation of the forms the bundle uses (``:-``, ``:+``,
    ``:?``), enough to read the environment flow-api gets from a core .env."""

    def one(match: re.Match[str]) -> str:
        name, op, word = match.group(1), match.group(2), match.group(3) or ""
        current = dotenv.get(name, "")
        if op == "+":
            return word if current else ""
        if op == "-":
            return current or word
        return current

    return _INTERPOLATION.sub(one, value)


def _flow_api_env(dotenv: dict[str, str]) -> dict[str, str]:
    raw = SERVICES["flow-api"]["environment"]
    return {key: _interpolate(str(value), dotenv) for key, value in raw.items() if key != "<<"}


def test_the_way_in_from_the_proxy_takes_tls_from_the_suite_pki_under_kritis() -> None:
    # FLO-44-A4, betrieb K-03: the certificate of the suite PKI is handed over
    # when it is set, and the way in uses it under kritis only; kritis refuses
    # the way in without TLS.
    env = SERVICES["flow-api"]["environment"]
    assert env[edge.CERT_ENV] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/tls/tls.crt}"
    assert env[edge.KEY_ENV] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/tls/tls.key}"
    (api,) = [s for s in MANIFEST["pki"]["services"] if s["name"] == "flow-api"]
    assert api["server"] == {"dns": ["flow-api"]}
    kritis = _flow_api_env({"PAPAIA_PKI_DIR": "/pki", "PAPAIA_SECURITY_PROFILE": "kritis"})
    listener = edge.listener_from(kritis)
    assert listener is not None
    assert listener.cert == "/etc/papaia-flow/tls/tls.crt"


def test_standard_with_the_suite_pki_gives_a_plain_http_way_in() -> None:
    # The core writes PAPAIA_PKI_DIR into the .env of every stack and forwards
    # add-on ingress with plain HTTP: in standard the way in must speak HTTP.
    for dotenv in (
        {"PAPAIA_PKI_DIR": "/pki"},
        {"PAPAIA_PKI_DIR": "/pki", "PAPAIA_SECURITY_PROFILE": "standard"},
        {},
    ):
        listener = edge.listener_from(_flow_api_env(dotenv))
        assert listener == edge.EdgeListener(port=8080, cert=None, key=None), dotenv


def test_no_flow_service_publishes_a_port() -> None:
    # FLO-44-A6, A-02: only the edge of the core publishes ports.
    assert not [name for name, service in SERVICES.items() if "ports" in service]
    modes = {service.get("network_mode") for service in SERVICES.values()}
    assert modes <= {None, "none"}, modes
    assert "expose:" not in COMPOSE_TEXT


# -- presence in catalog and manager -------------------------------------------------


def test_flow_is_a_module_of_the_catalog() -> None:
    # FLO-49-A1/A2, PLT-31-A1: name, description and version from the manifest;
    # the state comes from the core (addon start|stop), never from Flow.
    entry = _console()
    assert entry["id"] == "flow.console"
    assert entry["title"] == {"de": "Flow", "en": "Flow"}
    assert entry["description"]["de"]
    assert entry["identity"] == ["person"]
    assert "state" not in entry
    (ui,) = entry["ui"]
    assert ui["id"] == "flow"
    assert ui["title"] == {"de": "Flow", "en": "Flow"}
    assert ui["summary"]["de"] == "Wiederkehrende Arbeit nach festen Regeln"
    assert ui["host_key"] == MANIFEST["integration"]["nginx"][0]["host_key"]
    assert ui["path"] == "/"
    assert ui["admin_url"] == "/admin"
    assert ui["opens_in"] == "same_tab"
    assert ui["visible_for_roles"] == list(names.CATALOG_ROLES)
    assert ui["targets"] == TARGETS
    assert MANIFEST["version"] == next(
        c["version"] for c in MANIFEST["components"] if c["role"] == "primary"
    )


def test_the_declared_roles_are_the_registered_roles_of_flow() -> None:
    # FL-21: the realm sync creates exactly these roles; make check-names
    # holds them against the naming register of the kit.
    declared = [role["name"] for role in _console()["roles"]]
    assert declared == list(names.CATALOG_ROLES)
    for role in _console()["roles"]:
        assert role["title"]["de"]
        assert role["title"]["en"]


def test_the_catalog_finds_the_public_address_of_the_flow_host() -> None:
    # The core renders ui[].public_url from <HOST_KEY>_HOST of the add-on's .env.
    prompt = MANIFEST["env_prompts"]["FLOW_HOST"]
    assert prompt["type"] == "url"
    assert re.fullmatch(prompt["pattern"], "https://flow.example.com")
    assert not re.fullmatch(prompt["pattern"], "http://flow.example.com")
    assert not re.fullmatch(prompt["pattern"], "https://flow.example.com/x")
    assert re.search(r"^FLOW_HOST=", ENV_EXAMPLE, re.M)
