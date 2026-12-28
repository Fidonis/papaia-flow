"""The platform catalog is the one source of the capabilities of other
add-ons in the stack (FLO-26, PLT-05-A2, PLT-46; ADR 0136) and of the model
routes (FLO-45-A8; ADR 0155): flow-control and flow-api read
``platform/services.json`` read-only, no directory of copied manifests
is mounted or shipped, and nothing of Flow names an entry of the catalog."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
COMPOSE: dict[str, Any] = yaml.safe_load((ADDON / "docker-compose.yml").read_text(encoding="utf-8"))
CONTROL = COMPOSE["services"]["flow-control"]
# Ids, providers and audiences of the two reference connections (K1, K2).
ENTRY_WORDS = re.compile(r"paperless|qdrant", re.IGNORECASE)
# Tests and templates may name them (FLO-26-A5).
ALLOWED = ("/tests/", "/templates/", "/demo/", "/reference/")
# The two fixed service names of the core the bundle names (ADR 0198,
# amendments): its TLS bridges of the search server and of the ingester, on the
# network of the link bridge and in its NO_PROXY. Names of the core, not
# entries the bundle picks from the catalog; every other mention still counts.
CORE_SERVICE = re.compile(r"(?<![\w-])qdrant-(?:mcp|ingest)-tls(?![\w-])")


# The one audience of the core the manifest names (ADR 0197, addendum): the
# search server's, for the service account that reads the knowledge base. The
# core takes the audiences of a declared account as names only, so the
# manifest cannot leave it to a setting. Spared in the manifest alone.
MANIFEST = "/deploy/papaia-addon/papaia-app.yaml"
ACCOUNT_AUDIENCE = re.compile(r"(?<![\w-])audiences: \[mcp-qdrant\](?![\w-])")


def _tracked(*roots: str) -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "--", *roots],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if (ROOT / line).is_file()]


def test_flow_control_reads_the_catalog_of_the_core_read_only() -> None:
    assert CONTROL["environment"]["FLOW_PLATFORM_CATALOG"] == "/etc/flow/platform/services.json"
    mounts = [v for v in CONTROL["volumes"] if isinstance(v, dict)]
    (mount,) = [v for v in mounts if v.get("target") == "/etc/flow/platform"]
    assert mount["type"] == "bind"
    assert mount["read_only"] is True
    # The directory, not the file: the core replaces the file on every render.
    assert mount["source"] == "${PAPAIA_CONFIG_DIR:?set in .env}/platform"


# Services whose program builds its environment with
# ``connected_services.environment_for``: in the stack the model routes are
# the aliases of the catalog (FLO-45-A8, ADR 0155), at the release check
# (flow-api) and at the claim (flow-control) alike.
ROUTE_READERS = {"flow-control", "flow-api"}


def _programs_reading_routes() -> set[str]:
    """The programs (entry points) whose module calls ``environment_for``."""
    project = (ROOT / "packages" / "flow-services" / "pyproject.toml").read_text("utf-8")
    scripts = dict(re.findall(r'^(flow-[a-z-]+) = "papaia_flow_services\.(\w+):', project, re.M))
    source = ROOT / "packages" / "flow-services" / "src" / "papaia_flow_services"
    return {
        program
        for program, module in scripts.items()
        if "connected_services.environment_for(" in (source / f"{module}.py").read_text("utf-8")
    }


def test_every_service_that_reads_model_routes_sees_the_catalog() -> None:
    """The check and the claim take their routes from one source: every
    service whose program builds the environment in the stack has the
    catalog setting and the same read-only mount."""
    assert _programs_reading_routes() == ROUTE_READERS
    for name in sorted(ROUTE_READERS):
        service = COMPOSE["services"][name]
        assert service["command"] == [name], name
        env = service["environment"]
        assert env["FLOW_PLATFORM_CATALOG"] == "/etc/flow/platform/services.json", name
        (mount,) = [
            v
            for v in service["volumes"]
            if isinstance(v, dict) and v.get("target") == "/etc/flow/platform"
        ]
        assert mount["type"] == "bind", name
        assert mount["read_only"] is True, name
        assert mount["source"] == "${PAPAIA_CONFIG_DIR:?set in .env}/platform", name
        assert mount["bind"] == {"create_host_path": False}, name


def test_only_the_route_readers_see_the_catalog() -> None:
    # The action doctor reads it too, read-only, to check Flow's entry (FLO-44-A2).
    for name, service in COMPOSE["services"].items():
        if name in ROUTE_READERS:
            continue
        assert "FLOW_PLATFORM_CATALOG" not in (service.get("environment") or {}), name
        mounts = [
            v
            for v in service.get("volumes", [])
            if isinstance(v, dict) and v.get("target") == "/etc/flow/platform"
        ]
        if name == "flow-doctor":
            (mount,) = mounts
            assert mount["read_only"] is True
            assert service["profiles"] == ["actions"]
        else:
            assert not mounts, name


def test_no_directory_of_copied_manifests_in_the_stack() -> None:
    """PLT-05-A2: no second source beside the catalog."""
    assert "FLOW_ADDON_DIR" not in CONTROL["environment"]
    assert "/etc/flow/addons" not in [
        v.get("target") for v in CONTROL["volumes"] if isinstance(v, dict)
    ]
    assert not (ADDON / "integration" / "papaia-flow" / "addons").exists()
    for path in _tracked("deploy/papaia-addon"):
        if path.name == "CHANGELOG.md":
            # The record of the removal names what was removed.
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        assert "addon-manifests" not in text, path
        assert "PAPAIA_FLOW_ADDON_DIR" not in text, path


def test_no_code_or_configuration_names_an_entry_of_the_catalog() -> None:
    """FLO-26-A5: source and bundle, tests and templates aside."""
    roots = ["deploy/papaia-addon", "deploy/images", "editions"]
    roots += [str(p.relative_to(ROOT)) for p in sorted((ROOT / "packages").glob("*/src"))]
    found = []
    for path in _tracked(*roots):
        relative = "/" + str(path.relative_to(ROOT))
        if any(part in relative for part in ALLOWED):
            continue
        text = CORE_SERVICE.sub("", path.read_text(encoding="utf-8", errors="replace"))
        if relative == MANIFEST:
            text = ACCOUNT_AUDIENCE.sub("", text)
        if ENTRY_WORDS.search(text):
            found.append(relative)
    assert found == []


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("NO_PROXY: qdrant-mcp-tls", False),
        ('LINK_CORE_PEER = "qdrant-mcp-tls"', False),
        ("NO_PROXY: qdrant", True),
        ("qdrant-mcp-tls-extra", True),
        ("my-qdrant-mcp-tls", True),
        ("qdrant-mcp-tls, qdrant-mcp", True),
        ("NO_PROXY: qdrant-mcp-tls,qdrant-ingest-tls", False),
        ('frozenset({"qdrant-ingest-tls"})', False),
        ("NO_PROXY: qdrant-ingest", True),
        ("qdrant-ingest-tls-extra", True),
        ("my-qdrant-ingest-tls", True),
        ("qdrant-ingest-tls, qdrant-ingest", True),
        ("qdrant-other-tls", True),
    ],
)
def test_only_the_service_names_of_the_core_are_spared(text: str, names: bool) -> None:
    assert bool(ENTRY_WORDS.search(CORE_SERVICE.sub("", text))) is names


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("        audiences: [mcp-qdrant]", False),
        ("        audiences: [mcp-qdrant, mcp-paperless]", True),
        ("        audiences: [mcp-qdrant-other]", True),
        ("        roles: [mcp-qdrant]", True),
        ("address: mcp-qdrant", True),
    ],
)
def test_only_the_audience_of_the_knowledge_account_is_spared(text: str, names: bool) -> None:
    assert bool(ENTRY_WORDS.search(ACCOUNT_AUDIENCE.sub("", text))) is names


def test_the_manifest_names_the_audience_of_the_search_server_once() -> None:
    text = (ROOT / MANIFEST.lstrip("/")).read_text(encoding="utf-8")
    assert len(ACCOUNT_AUDIENCE.findall(text)) == 1
