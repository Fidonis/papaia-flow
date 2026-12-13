"""The declaration of personal settings in the add-on manifest agrees with
what flow-api serves (contract v2 of the personal area, D-08; ADR 0124,
ADR 0142)."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from papaia_kit._resources import schemas_dir
from papaia_kit.conformance.me_v2 import DECLARATION_SCHEMA

from papaia_flow_services import edge, me_settings
from papaia_flow_services.api import OPERATIONS, PREFIX

ADDON = Path(__file__).resolve().parents[1] / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
SECTION = MANIFEST["personal_settings"]
SCHEMA = json.loads((schemas_dir() / DECLARATION_SCHEMA).read_text(encoding="utf-8"))
(ENTRY,) = [e for e in MANIFEST["exposes"] if e["kind"] == "me"]


def _texts(node: object) -> list[tuple[str, str]]:
    """Every (key, text) of a title, description or hint below ``node``."""
    found: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in ("title", "description", "hint") and isinstance(value, dict):
                found += [(key, str(v)) for v in value.values()]
            else:
                found += _texts(value)
    elif isinstance(node, list):
        for value in node:
            found += _texts(value)
    return found


def test_the_declaration_is_valid_in_version_2_of_the_contract() -> None:
    errors = [e.message for e in Draft202012Validator(SCHEMA).iter_errors(SECTION)]
    assert errors == []
    assert (SECTION["api"], SECTION["module"]) == (me_settings.CONTRACT, me_settings.MODULE)
    assert SECTION["exposes"] == ENTRY["id"] == me_settings.EXPOSES


def test_the_declared_paths_are_served() -> None:
    served = {(op.method, PREFIX + op.path) for op in OPERATIONS}
    base = ENTRY["address"]["path"]
    assert base == me_settings.BASE_PATH
    assert ("GET", base) in served
    assert ("PUT", base + "/{group}") in served
    assert ("GET", base + "/{group}/items") in served
    assert ("POST", base + "/{group}/items") in served
    assert ("POST", base + "/{group}/items/{item}/{operation}") in served
    assert ("GET", base + "/{group}/persons") in served
    assert ("GET", SECTION["data"]["summary"]) in served
    assert ("GET", SECTION["data"]["export"]) in served
    for category in SECTION["data"]["categories"]:
        if category["erasure"] != "none":
            assert ("POST", category["erasure_endpoint"]) in served, category["id"]
    assert SECTION["data"]["erasure"] == me_settings.ERASURE


def test_the_declared_categories_are_the_summarised_ones() -> None:
    declared = {c["id"]: c["erasure"] for c in SECTION["data"]["categories"]}
    assert declared == {k: v.erasure for k, v in me_settings.CATEGORIES.items()}
    # Every category of the own export is summarised under a declared one.
    assert set(me_settings.CATEGORY_OF.values()) <= set(declared)


def test_the_declared_groups_are_the_served_ones() -> None:
    groups = {g["id"]: g for g in SECTION["groups"]}
    assert tuple(groups) == me_settings.GROUPS
    keys = tuple(s["key"] for s in groups["notifications"]["settings"])
    assert sorted(keys) == sorted(me_settings.NOTIFICATION_KEYS)
    fields = tuple(f["key"] for f in groups["deputies"]["item"]["fields"])
    assert fields == me_settings.DEPUTY_FIELDS
    assert groups["deputies"]["sensitive"] is True
    assert groups["deputies"]["role"] == "delegation"
    assert groups["deputies"]["operations"] == ["create", "end", "renew"]


def test_texts_are_short_plain_and_in_both_languages() -> None:
    for key, text in _texts(SECTION):
        assert len(text) <= (80 if key == "title" else 300), text
        assert not any(c in text for c in "<>`"), text
    for group in SECTION["groups"]:
        assert set(group["title"]) == {"de", "en"}


def test_the_declaration_is_the_one_the_core_renders() -> None:
    """The core takes it only under the add-on's own name; address and
    audience come from the entry of kind me: flow-api's way in on 8080, for
    persons only and the audience of Flow (D-08: no audience of the area)."""
    assert SECTION["module"] == MANIFEST["name"] == "papaia-flow"
    assert "endpoint" not in SECTION
    # No scheme (ADR 0184): http in standard, https under kritis, where the
    # core writes the address itself and checks the certificate of the suite
    # PKI that the way in then presents.
    assert ENTRY["address"] == {"service": "flow-api", "port": 8080, "path": "/api/v1/me/settings"}
    # An audience of its own: flow belongs to the relay (PLT-54, ADR 0183).
    assert (ENTRY["audience"], ENTRY["identity"]) == ("papaia-flow-me", ["person"])
    compose = yaml.safe_load((ADDON / "docker-compose.yml").read_text())
    env = compose["services"]["flow-api"]["environment"]
    assert env["FLOW_API_EDGE_PORT"] == str(ENTRY["address"]["port"])
    # Never the main listener with Flow's own CA, which the area does not trust.
    assert env["FLOW_API_PORT"] != env["FLOW_API_EDGE_PORT"]
    # The way in presents flow-api's certificate of the suite PKI, for its name.
    (request,) = [s for s in MANIFEST["pki"]["services"] if s["name"] == "flow-api"]
    assert ENTRY["address"]["service"] in request["server"]["dns"]
    assert env["FLOW_API_EDGE_CERT"] == "${PAPAIA_PKI_DIR:+/etc/papaia-flow/tls/tls.crt}"


def test_the_routes_of_the_area_pass_the_way_in() -> None:
    """Every path the declaration names passes the filter of the way in."""
    paths = [ENTRY["address"]["path"], SECTION["data"]["summary"], SECTION["data"]["export"]]
    paths += [
        c["erasure_endpoint"] for c in SECTION["data"]["categories"] if "erasure_endpoint" in c
    ]
    for path in paths:
        assert edge.served(path), path


def test_the_settings_area_can_reach_flow_api() -> None:
    """me-web of the core is attachable from add-on API generation 8: Flow's
    app network joins it, so the area calls flow-api's way in (ADR 0124,
    ADR 0184)."""
    assert min(MANIFEST["requires"]["addon_api"]) >= 8  # noqa: PLR2004
    assert "me-web" in MANIFEST["networks"]["attach"]
    compose = yaml.safe_load((ADDON / "docker-compose.yml").read_text())
    assert "app" in compose["services"]["flow-api"]["networks"]


def test_the_bundle_writes_nothing_into_the_folder_of_the_area() -> None:
    """personal-settings/ belongs to the core, which writes module-ca/ from
    the suite PKI and removes every other file there (ADR 0184): no service
    of the bundle mounts it, and pki-init writes no trust bundle for it."""
    text = (ADDON / "docker-compose.yml").read_text()
    assert "personal-settings" not in text
    assert "module-ca" not in (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text()
