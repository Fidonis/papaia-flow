"""The declaration of personal settings in the add-on manifest agrees with
what flow-api serves (contract v2 of the personal area, D-08; ADR 0124,
ADR 0142)."""

from __future__ import annotations

import json
import ssl
import subprocess
from pathlib import Path

import yaml
from cryptography import x509
from jsonschema import Draft202012Validator
from papaia_kit._resources import schemas_dir
from papaia_kit.conformance.me_v2 import DECLARATION_SCHEMA

from papaia_flow_services import me_settings, pki_cli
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
    audience come from the entry of kind me: flow-api over TLS on 8444, for
    persons only and the audience of Flow (D-08: no audience of the area)."""
    assert SECTION["module"] == MANIFEST["name"] == "papaia-flow"
    assert "endpoint" not in SECTION
    assert ENTRY["address"] == {
        "service": "flow-api",
        "scheme": "https",
        "port": 8444,
        "path": "/api/v1/me/settings",
    }
    # An audience of its own: flow belongs to the relay (PLT-54, ADR 0183).
    assert (ENTRY["audience"], ENTRY["identity"]) == ("papaia-flow-me", ["person"])
    compose = yaml.safe_load((ADDON / "docker-compose.yml").read_text())
    api = compose["services"]["flow-api"]
    assert api["environment"]["FLOW_API_PORT"] == str(ENTRY["address"]["port"])


def test_the_settings_area_can_reach_flow_api() -> None:
    """me-web of the core is attachable from add-on API generation 8: Flow's
    network joins it, so the area calls https://flow-api:8444 (ADR 0124)."""
    assert min(MANIFEST["requires"]["addon_api"]) >= 8  # noqa: PLR2004
    assert "me-web" in MANIFEST["networks"]["attach"]


def test_the_area_gets_the_public_ca_of_flow_api_and_nothing_else() -> None:
    """flow-pki-init writes the trust bundle of flow-api (certificates only)
    to the directory the core hands the area: personal-settings/module-ca."""
    compose = yaml.safe_load((ADDON / "docker-compose.yml").read_text())
    init = compose["services"]["flow-pki-init"]
    (mount,) = [
        v for v in init["volumes"] if isinstance(v, dict) and v.get("target") == "/module-ca"
    ]
    assert mount["type"] == "bind"
    assert mount["source"] == "${PAPAIA_CONFIG_DIR:?set in .env}/personal-settings/module-ca"
    assert mount.get("read_only") is not True
    assert mount["bind"]["create_host_path"] is True
    script = (ADDON / "integration" / "papaia-flow" / "pki-init.sh").read_text()
    lines = [line.strip() for line in script.splitlines() if "/module-ca" in line]
    # One call writes there, and nothing named key.
    assert [line for line in lines if not line.startswith("#")] == [
        "if [ -d /module-ca ]; then",
        'write_module_ca "$CA" /module-ca || echo "pki-init: no trust bundle for the'
        ' settings area" >&2',
    ]


def _write_module_ca(ca: Path, target: Path) -> subprocess.CompletedProcess[str]:
    """The function of pki-init.sh that writes the bundle, run on its own."""
    script = ADDON / "integration" / "papaia-flow" / "pki-init.sh"
    return subprocess.run(  # noqa: S603 - fixed arguments of the test
        ["/bin/sh", "-c", f'. "{script}" && write_module_ca "$1" "$2"', "sh", str(ca), str(target)],
        env={"PATH": "/usr/bin:/bin", "PKI_INIT_LIB": "1"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_bundle_is_the_chain_of_flow_api_written_whole_and_never_through_a_link(
    tmp_path: Path,
) -> None:
    ca = tmp_path / "ca"
    pki_cli.init(ca)
    target = tmp_path / "module-ca"
    target.mkdir()
    done = _write_module_ca(ca, target)
    assert done.returncode == 0, done.stderr
    written = target / "papaia-flow.pem"
    # The service CA that issues flow-api's certificate and its root, nothing else.
    expected = (ca / "service-ca.pem").read_bytes() + (ca / "root-ca.pem").read_bytes()
    assert written.read_bytes() == expected
    assert oct(written.stat().st_mode & 0o777) == "0o644"
    assert sorted(p.name for p in target.iterdir()) == ["papaia-flow.pem"]
    # A link planted at the target is never written through.
    victim = tmp_path / "victim"
    victim.write_text("keep")
    written.unlink()
    written.symlink_to(victim)
    refused = _write_module_ca(ca, target)
    assert refused.returncode != 0
    assert "link" in refused.stderr
    assert victim.read_text() == "keep"
    assert written.is_symlink()
    # Nor a linked directory.
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    (tmp_path / "elsewhere").mkdir()
    assert _write_module_ca(ca, linked).returncode != 0
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_the_certificate_of_flow_api_names_flow_api_and_chains_to_the_bundle(
    tmp_path: Path,
) -> None:
    """The area checks the name flow-api against the bundle it is handed."""
    ca = tmp_path / "ca"
    pki_cli.init(ca)
    pki_cli.issue(ca, "server", ["flow-api"], tmp_path / "api", 30)
    cert = x509.load_pem_x509_certificate((tmp_path / "api" / "server-flow-api.pem").read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "flow-api" in names.get_values_for_type(x509.DNSName)
    bundle = tmp_path / "papaia-flow.pem"
    bundle.write_bytes((ca / "service-ca.pem").read_bytes() + (ca / "root-ca.pem").read_bytes())
    assert b"PRIVATE KEY" not in bundle.read_bytes()
    context = ssl.create_default_context(cafile=str(bundle))
    assert len(context.get_ca_certs()) == 2  # noqa: PLR2004
