"""Flow's offer to the platform catalog and its contract generations (ADR 0130).

The manifest declares the Flow API for other modules once, as an entry of
kind ``rest`` under ``exposes:``, and the module API of the personal area as
the entry of kind ``me`` (ADR 0142, checked in
``test_personal_settings_static.py``). These checks hold the declaration against
the routes flow-api serves, so the catalog never describes a route, a body
or an effect that Flow does not have. The schema of the section is checked
by ``make check-manifest`` (manifest conformance of papaia-kit).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from papaia_flow_services.api import OPERATIONS, PREFIX, Op
from papaia_flow_services.relay_routes import ROUTES

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST_TEXT = (ADDON / "papaia-app.yaml").read_text(encoding="utf-8")
MANIFEST = yaml.safe_load(MANIFEST_TEXT)
COMPOSE = yaml.safe_load((ADDON / "docker-compose.yml").read_text(encoding="utf-8"))

# Contract generations 7 to 12 of the platform core as its file ADDON_API
# states them (binding from core 1.10.0), without the references to the core's
# own decision records: a generation named in the manifest carries exactly
# this wording. Of the generations before 7 the manifest names only the part
# it uses; the core's full wording of generation 4 holds a word this
# repository's wording check refuses.
GENERATIONS = {
    2: "`networks.app_network` may be the `${PAPAIA_PROJECT:-papaia}-<name>-net` template",
    4: "`actions`",
    6: "`knowledge:`",
    7: (
        "`exposes:` (also `exposes.yaml` of core profiles), rendering of `services.json` and "
        "`groups.json`, declared roles, exchange scopes `aud-<addon>`, service accounts, "
        "`models.needs`; `keycloak`, `litellm`, `papaia-audit`, `papaia-egress` attachable"
    ),
    8: "`personal_settings:`; `me-web` and `prefs` attachable",
    9: "`connect` attachable, registry client",
    10: "install-time approval hook: approval at install up to the highest declared class",
    11: "`pki:`, internal TLS under the `kritis` security profile",
    12: "add-on ingress `integration.nginx`",
    13: "`volumes[]` with `backup: include|exclude` and a reason, read by `backup`",
    14: (
        "reserved `actions` `erasure-replay` and `post-restore`, run by `restore` before the "
        "add-on starts"
    ),
    18: (
        "`client_addresses`: the realm sync sets the sign-in addresses of a client the add-on "
        "owns as exact paths on its own interface"
    ),
    20: (
        "azp allow lists, module audit certificates and suite mode: the core writes the allow "
        "list of every audience an add-on declares in `exposes` "
        "(`security/addon-azp/<audience>/`), issues the audit client certificate of a module "
        "add-on (`infra/audit/clients/<add-on>/`) before it starts, sets `PAPAIA_MODE=suite` "
        "for add-ons and creates the clients of the names the papaia-kit register adds "
        "(`papaia-flow-use`, `papaia-flow-me`)"
    ),
    22: (
        "optional docking: a `networks.join_addons` entry with `optional: true` joins the "
        "network of another add-on only when it is installed"
    ),
    23: (
        "event signing secrets: `events.send` and `events.receive`; the core keeps one secret "
        "per provider entry and receiver (`security/events/<entry>/<consumer>/`) and renders "
        "it with the receiver's address into both bundles"
    ),
    32: (
        "`model-gateway`, the neutral name of the model gateway: `networks.attach` and "
        "`networks.isolated` may name it, `http://model-gateway:4000` answers on every network "
        "the gateway joins, and `PAPAIA_MODEL_GATEWAY_URL` carries its address"
    ),
}
CURRENT = 32
# Manifest keys that exist from a generation on.
KEY_GENERATION = {
    "actions": 4,
    "knowledge": 6,
    "exposes": 7,
    "personal_settings": 8,
    "pki": 11,
    "volumes": 13,
    "client_addresses": 18,
    "events": 23,
}

# Catalog operation -> operation of flow-api.
SERVED_BY = {"start_run": "start_run", "send_signal": "signal_workflow", "list_tasks": "my_tasks"}
LEGACY_FIELDS = {"url", "auth", "token_exchange", "max_class", "data_owner_group", "consumable"}
DATA_CLASSES = (
    "public",
    "internal",
    "partner_contact",
    "personal",
    "employee",
    "confidential",
    "special",
    "professional_secret",
)


def _entry() -> dict[str, Any]:
    (entry,) = [e for e in MANIFEST["exposes"] if e["kind"] == "rest"]
    assert isinstance(entry, dict)
    return entry


def test_besides_the_rest_entry_the_console_the_chat_and_the_personal_area_are_offered() -> None:
    assert [(e["id"], e["kind"]) for e in MANIFEST["exposes"]] == [
        ("flow.console", "ui"),
        ("flow.runs", "rest"),
        ("flow.use", "mcp"),
        ("flow.me", "me"),
    ]


# -- the MCP surface use (ADR 0039, ADR 0070) ------------------------------------------------


def _use() -> dict[str, Any]:
    (entry,) = [e for e in MANIFEST["exposes"] if e["kind"] == "mcp"]
    assert isinstance(entry, dict)
    return entry


def test_the_mcp_entry_is_the_surface_use_as_the_chat_reaches_it() -> None:
    entry = _use()
    # The relay, as for flow.runs: the only name of Flow that callers on the
    # app network and on the module network both resolve (ADR 0221).
    assert entry["address"] == {
        "service": "flow-module-relay",
        "port": 8080,
        "path": "/mcp/use",
    }
    # The core allows one server per audience (PLT-54): flow belongs to the
    # relay of flow.runs, flow-api's MCP surface has its own (ADR 0183).
    assert entry["audience"] == "papaia-flow-use"
    assert entry["identity"] == ["person"]


def test_the_mcp_entry_declares_every_fixed_tool_of_the_surface_use_as_served() -> None:
    from papaia_flow_services.mcp import USE_TOOLS  # noqa: PLC0415 - the served tools

    declared = {op["name"]: op for op in _use()["operations"]}
    assert set(declared) == {tool.name for tool in USE_TOOLS}
    for tool in USE_TOOLS:
        op = declared[tool.name]
        assert op["via"] == "tools", tool.name
        # The arguments are exactly those the tool takes.
        assert op["input_schema"] == tool.schema, tool.name
        if tool.roles:
            assert op["effect"] == "write", tool.name


def test_the_mcp_entry_offers_the_standard_operations_for_persons() -> None:
    entry = _use()
    declared = {op["name"]: op for op in entry["operations"]}
    assert entry["standard_operations"] == ["describe_access", "check_access"]
    assert (declared["describe_access"]["effect"], declared["check_access"]["effect"]) == (
        "read",
        "check",
    )
    assert declared["check_access"]["resource"] == {"type": "workflow", "id_field": "resources"}
    resources = declared["check_access"]["input_schema"]["properties"]["resources"]
    assert resources["maxItems"] == 100  # noqa: PLR2004
    # The answers and the rights of the kit's conformance contract (V-05).
    assert set(resources["items"]["required"]) == {"type", "id"}
    assert declared["check_access"]["input_schema"]["properties"]["right"] == {
        "enum": ["read", "write", "delete"]
    }
    assert declared["describe_access"]["output_schema"]["required"] == ["scopes", "as_of"]
    scope = declared["describe_access"]["output_schema"]["properties"]["scopes"]["items"]
    assert set(scope["required"]) == {"resource_type", "ids_or_pattern", "rights"}
    assert scope["additionalProperties"] is False
    assert declared["check_access"]["output_schema"]["required"] == ["results"]
    result = declared["check_access"]["output_schema"]["properties"]["results"]["items"]
    assert set(result["required"]) == {"type", "id", "allowed"}
    assert result["additionalProperties"] is False


def test_the_knowledge_source_names_operations_of_the_mcp_entry() -> None:
    """Core 1.10.0 refuses key_tools that are no operation of the module's
    exposes; the target is the catalog id of the MCP entry, which names it
    whatever its audience (ADR 0183)."""
    names = {op["name"] for e in MANIFEST["exposes"] for op in e.get("operations") or ()}
    for source in MANIFEST["knowledge"]["sources"]:
        for access in source["access"]:
            assert set(access["key_tools"]) <= names
            assert access["target"] == _use()["id"]


def _operations() -> dict[str, dict[str, Any]]:
    return {op["name"]: op for op in _entry()["operations"]}


def _served(name: str) -> Op:
    (op,) = [o for o in OPERATIONS if o.name == SERVED_BY[name]]
    return op


def _generation_comments() -> dict[int, str]:
    """The table under ``requires:``: ``# <n>  <meaning>``, continued on
    comment lines indented deeper than the number. The introduction ends at
    the first numbered line."""
    block = MANIFEST_TEXT.split("requires:", 1)[1].split("addon_api:", 1)[0]
    found: dict[int, str] = {}
    last: int | None = None
    for raw in block.splitlines():
        line = raw.strip()
        entry = re.fullmatch(r"#\s{1,3}(\d{1,2})\s{2}(\S.*)", line)
        more = re.fullmatch(r"#\s{6,}(\S.*)", line)
        if entry:
            last = int(entry[1])
            assert last not in found, f"generation {last} is described twice"
            found[last] = entry[2]
        elif more and last is not None:
            found[last] += " " + more[1]
        else:
            last = None
    return found


def test_the_manifest_requires_the_current_generation() -> None:
    assert MANIFEST["requires"] == {"addon_api": [CURRENT]}
    # Cores that do not read `requires` yet: 1.16.0 is the first serving 32.
    assert MANIFEST["papaia_compat"] == ">=1.16.0"


def test_flow_receives_the_events_of_add_ons_at_its_relay() -> None:
    receive = MANIFEST["events"]["receive"]
    assert receive["address"] == {"service": "flow-link-in", "port": 8446, "scheme": "http"}
    assert "entry" not in receive
    # The receiver's route is /links/{addon}/events/{event}; the sender appends the event.
    assert receive["path"] == "/links/{entry_slug}/events"
    assert receive["secrets_env"] == "FLOW_EVENT_SECRETS"
    relay = COMPOSE["services"]["flow-link-in"]
    assert "flow-modules" in relay["networks"]
    # The core hands this address to senders, and nothing in an installation
    # enables a compose profile: the receiver it names always runs.
    assert "profiles" not in COMPOSE["services"][receive["address"]["service"]]
    # Never an environment value (FLO-53-A1): flow-pki-init writes the file.
    control = COMPOSE["services"]["flow-control"]["environment"]
    assert control["FLOW_EVENT_SECRETS_FILE"] == "/run/flow/event-secrets"
    assert "${FLOW_EVENT_SECRETS" not in (ADDON / "docker-compose.yml").read_text()
    pki_init = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text()
    assert (
        'put_secret FLOW_EVENT_SECRETS "$PKI/control/event-secrets" 10001:10001 optional\n'
        in pki_init
    )
    # Readable by flow-control only: put_secret writes 0400 for the owner it names, and
    # flow-control runs as that user (the image's USER).
    assert 'chmod 0400 "$2.new"' in pki_init
    assert "USER 10001:10001" in (ADDON.parent / "images" / "flow" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "user" not in COMPOSE["services"]["flow-control"]


def test_no_generation_is_left_undecided() -> None:
    for path in (ADDON / "papaia-app.yaml", ADDON / "README.md"):
        assert "UNDECIDED" not in path.read_text(encoding="utf-8"), path.name


def test_generations_carry_the_meaning_of_the_core_table() -> None:
    comments = _generation_comments()
    assert comments, "the manifest names its generations under requires"
    for generation, meaning in comments.items():
        assert meaning == GENERATIONS[generation], generation
    # Every key that exists from a generation on is explained there.
    for key, generation in KEY_GENERATION.items():
        assert key in MANIFEST, key
        assert generation in comments, key
    assert CURRENT in comments
    assert max(comments) == CURRENT


def test_generations_named_elsewhere_are_explained() -> None:
    comments = _generation_comments()
    named = {int(n) for n in re.findall(r"#[^\n]*\bgeneration (\d{1,2})\b", MANIFEST_TEXT)}
    assert named, "comments of generation-bound keys name their generation"
    assert named <= set(comments)
    assert "later add-on generation" not in MANIFEST_TEXT
    assert "cores without it ignore" not in MANIFEST_TEXT


def test_flow_offers_one_rest_entry_for_persons() -> None:
    entry = _entry()
    assert entry["id"] == "flow.runs"
    assert entry["kind"] == "rest"
    assert entry["audience"] == "flow"
    assert entry["identity"] == ["person"]
    assert not LEGACY_FIELDS & set(entry)
    assert "flow_provider" not in MANIFEST_TEXT


def test_the_address_is_the_relay_for_other_modules() -> None:
    # ADR 0127: other modules reach flow-api only through flow-module-relay.
    address = _entry()["address"]
    relay = COMPOSE["services"][address["service"]]
    assert address["service"] == "flow-module-relay"
    assert relay["command"] == ["flow-module-relay"]
    assert str(address["port"]) == relay["environment"]["FLOW_RELAY_PORT"]
    assert address.get("path", "/") == "/"
    assert address.get("scheme", "http") == "http"


def test_the_entry_declares_exactly_the_three_operations() -> None:
    assert [op["name"] for op in _entry()["operations"]] == [
        "start_run",
        "send_signal",
        "list_tasks",
    ]


@pytest.mark.parametrize("name", sorted(SERVED_BY))
def test_an_operation_is_a_route_of_flow_api(name: str) -> None:
    declared = _operations()[name]
    served = _served(name)
    assert declared["via"] == "rest"
    assert declared["method"] == served.method
    assert declared["path"] == PREFIX + served.path
    assert declared["version"] == 1
    assert declared["rights_check"] == "server"
    assert declared["data_class_max"] in DATA_CLASSES
    # A route that writes is never offered as a read, and the other way round.
    assert (declared["effect"] == "read") is (not served.writes)
    assert declared["effect"] in {"read", "write"}
    if served.writes:
        assert declared["retry"] == "at_most_once"
        assert declared["resource"]["type"] == "workflow"
        assert declared["resource"]["id_field"] in declared["input_schema"]["properties"]
    else:
        assert declared["retry"] == "safe"
        assert "resource" not in declared


@pytest.mark.parametrize("name", sorted(SERVED_BY))
def test_an_input_schema_is_the_body_and_the_path_of_the_route(name: str) -> None:
    schema = _operations()[name]["input_schema"]
    served = _served(name)
    body = served.body or {}
    in_path = set(re.findall(r"\{([a-z_]+)\}", served.path))
    assert schema["type"] == "object"
    # Unknown fields are refused at the boundary of the consumer.
    assert schema["additionalProperties"] is False
    properties = schema.get("properties", {})
    assert set(properties) == set(body.get("properties", {})) | in_path
    assert set(schema.get("required", [])) == set(body.get("required", [])) | in_path
    for field, spec in properties.items():
        if spec["type"] == "string":
            assert spec.get("maxLength") or spec.get("pattern"), field
        elif spec["type"] == "integer":
            assert {"minimum", "maximum"} <= set(spec), field
        else:
            assert spec["type"] == "object", field


def test_a_declared_signal_is_no_wider_than_the_route_accepts() -> None:
    declared = _operations()["send_signal"]["input_schema"]["properties"]
    served = (_served("send_signal").body or {})["properties"]
    assert declared["signal"]["pattern"] == served["signal"]["pattern"]
    assert declared["correlation"]["minLength"] == served["correlation"]["minLength"]
    assert declared["correlation"]["maxLength"] == served["correlation"]["maxLength"]
    assert declared["run_id"]["type"] == served["run_id"]["type"]
    assert declared["run_id"]["minimum"] == served["run_id"]["minimum"]
    assert declared["run_id"]["maximum"] <= served["run_id"]["maximum"]


def _integers(value: Any, place: str = "") -> list[tuple[str, int]]:
    if isinstance(value, dict):
        return [found for key, part in value.items() for found in _integers(part, f"{place}/{key}")]
    if isinstance(value, list):
        return [found for i, part in enumerate(value) for found in _integers(part, f"{place}/{i}")]
    return [(place, value)] if isinstance(value, int) and not isinstance(value, bool) else []


def test_every_integer_of_the_manifest_is_exact_in_json() -> None:
    """The core writes its catalog in the canonical form of RFC 8785 and refuses an integer
    a double does not hold exactly. One such number stops every add-on command."""
    integers = _integers(MANIFEST)
    assert integers
    assert [place for place, value in integers if abs(value) > 2**53 - 1] == []


def test_tasks_are_declared_in_the_shared_task_format() -> None:
    output = _operations()["list_tasks"]["output_schema"]
    assert output["required"] == ["format", "tasks"]
    assert output["properties"]["format"] == {"const": "papaia.task-item/1"}
    assert output["properties"]["tasks"]["type"] == "array"


# -- every offered address resolves for its callers and is served there (ADR 0221) -----------


def _names_on(network: str) -> dict[str, str]:
    """Name -> service of everything other containers reach on ``network``."""
    found: dict[str, str] = {}
    for name, service in COMPOSE["services"].items():
        joined = service.get("networks") or {}
        if network not in joined:
            continue
        options = joined[network] if isinstance(joined, dict) else None
        for alias in (name, service.get("container_name"), *((options or {}).get("aliases") or ())):
            if alias:
                found[alias] = name
    return found


@pytest.mark.parametrize(
    "entry_id", [e["id"] for e in MANIFEST["exposes"] if e["kind"] in ("rest", "mcp")]
)
@pytest.mark.parametrize("network", ["app", "flow-modules"])
def test_an_entry_for_other_modules_resolves_on_both_networks_they_sit_on(
    entry_id: str, network: str
) -> None:
    """The core puts LibreChat, me-web and the services of a pairing on the app
    network; another add-on joins the module network only."""
    (entry,) = [e for e in MANIFEST["exposes"] if e["id"] == entry_id]
    assert _names_on(network).get(entry["address"]["service"]) == "flow-module-relay"


def test_the_relay_serves_the_path_of_every_mcp_entry() -> None:
    relayed = {(r.method, r.full_path): r for r in ROUTES}
    for entry in (e for e in MANIFEST["exposes"] if e["kind"] == "mcp"):
        route = relayed["POST", entry["address"]["path"]]
        assert route.audience == entry["audience"], entry["id"]
