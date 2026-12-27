"""The console ships in the image and in the add-on bundle (FLO-01, FLO-47, ADR 0147).

Static checks, no container needed: the image builds the console from its
lock file in a stage of its own and sets ``FLOW_CONSOLE_DIR``; the bundle
gives flow-api, and only flow-api, the client key of ``flow-console`` and the
settings of its sign-in; flow-pki-init makes the key once and hands the
public half to the core's realm sync (manifest ``client_keys``).
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import yaml

from papaia_flow_services import console, pki_cli

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
DOCKERFILE = (ROOT / "deploy" / "images" / "flow" / "Dockerfile").read_text()
DOCKERIGNORE = (ROOT / ".dockerignore").read_text().splitlines()
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text())
SERVICES = yaml.safe_load((ADDON / "docker-compose.yml").read_text())["services"]
PKI_INIT = ADDON / "integration" / "papaia-flow" / "pki-init.sh"
CONSOLE_DIR = "/opt/flow-console"
CLIENT_KEY = "/run/flow/flow-console.pem"
JWKS_FILE = "keys/flow-console.jwks.json"
# name:version@sha256:digest, as make check-images wants every base.
PINNED = re.compile(r"^[a-z0-9./-]+:[0-9][A-Za-z0-9._-]*@sha256:[0-9a-f]{64}$")


def _stages() -> dict[str, str]:
    """Text of each build stage by its name."""
    parts = re.split(r"^FROM ", DOCKERFILE, flags=re.M)[1:]
    stages = {}
    for part in parts:
        head = part.splitlines()[0].split()
        stages[head[-1]] = part
    return stages


# --- image ----------------------------------------------------------------------------


def test_the_image_builds_the_console_in_a_pinned_stage_from_the_lock_file() -> None:
    stage = _stages()["console"]
    base = stage.splitlines()[0].split()[0]
    assert base.startswith("node:22."), base
    assert PINNED.match(base), base
    assert "COPY apps/console/package.json apps/console/package-lock.json" in stage
    assert "COPY vendor/papaia-kit/js/" in stage
    assert re.search(r"npm ci --no-audit --no-fund --ignore-scripts", stage)
    assert "npm install" not in stage
    assert "vite build" in stage


def test_the_services_image_carries_the_built_console_and_names_its_directory() -> None:
    stages = _stages()
    services = stages["services"]
    assert f"COPY --from=console /src/apps/console/dist {CONSOLE_DIR}" in services
    assert re.search(rf"^ENV .*FLOW_CONSOLE_DIR={CONSOLE_DIR}\b", services, re.M)
    # The conformance tool gets nothing of it, nor does node reach a runtime stage.
    assert "console" not in stages["conformance"]
    assert "node" not in services.lower().replace("nodes", "")


def test_the_build_context_admits_the_console_sources_only() -> None:
    admitted = {line for line in DOCKERIGNORE if line.startswith("!apps/")}
    assert admitted == {
        "!apps/console/package.json",
        "!apps/console/package-lock.json",
        "!apps/console/index.html",
        "!apps/console/vite.config.ts",
        "!apps/console/tsconfig.json",
        "!apps/console/src/",
    }


# --- add-on bundle ---------------------------------------------------------------------


def test_flow_api_gets_the_client_key_and_the_console_directory() -> None:
    env = SERVICES["flow-api"]["environment"]
    assert env["FLOW_CONSOLE_CLIENT_KEY"] == CLIENT_KEY
    assert env["FLOW_CONSOLE_DIR"] == CONSOLE_DIR
    # The key lies in flow-api's own directory of the volume, read-only.
    (pki,) = [
        v
        for v in SERVICES["flow-api"]["volumes"]
        if isinstance(v, dict) and v.get("source") == "flow-pki"
    ]
    assert pki["target"] == "/run/flow" and pki["read_only"] is True
    assert pki["volume"] == {"subpath": "api"}


def test_no_other_service_gets_the_client_key() -> None:
    holders = {
        name
        for name, svc in SERVICES.items()
        if "FLOW_CONSOLE_CLIENT_KEY" in (svc.get("environment") or {})
    }
    assert holders == {"flow-api"}


def test_the_sign_in_reaches_the_identity_provider_of_the_core() -> None:
    env = SERVICES["flow-api"]["environment"]
    # The console's origin is the host the core's proxy serves for Flow.
    assert env["FLOW_CONSOLE_URL"] == "${FLOW_HOST:?set in .env}"
    # The browser goes to the public issuer; flow-api speaks to Keycloak inside.
    assert env["FLOW_CONSOLE_AUTHORIZE_URL"] == (
        "${OIDC_ISSUER:?set in .env}/protocol/openid-connect/auth"
    )
    realm = "${PAPAIA_FLOW_REALM:-papaia}"
    inside = f"https://keycloak:8443/realms/{realm}/protocol/openid-connect"
    assert env["FLOW_IDP_TOKEN_URL"] == f"{inside}/token"
    assert env["FLOW_CONSOLE_LOGOUT_URL"] == f"{inside}/logout"
    assert env["FLOW_OIDC_JWKS_URL"] == f"{inside}/certs"


def test_the_manifest_declares_the_public_key_of_flow_console() -> None:
    # flow-engine, the other client, is checked in test_client_keys_static.py.
    assert {"client": "flow-console", "jwks_file": JWKS_FILE} in MANIFEST["client_keys"]
    # flow-pki-init writes it into the add-on's configuration folder of the core.
    init = SERVICES["flow-pki-init"]
    (mount,) = [
        v for v in init["volumes"] if isinstance(v, dict) and v.get("target") == "/client-keys"
    ]
    assert mount["type"] == "bind"
    assert mount["source"] == "${PAPAIA_CONFIG_DIR:?set in .env}/addons/papaia-flow/keys"
    assert mount["bind"]["create_host_path"] is True


def test_the_manifest_declares_exactly_the_sign_in_addresses_of_console_and_engine() -> None:
    """FLO-44-A1 (ADR 0179): the core's realm sync sets the addresses from
    ``client_addresses`` (add-on contract generation 18); nobody enters them."""
    # Generations are additive: 20 includes client_addresses (18).
    assert min(MANIFEST["requires"]["addon_api"]) >= 18  # noqa: PLR2004 - client_addresses
    (host_key,) = [
        entry["host_key"]
        for entry in MANIFEST["integration"]["nginx"]
        if entry["service"] == "flow-api"
    ]
    assert MANIFEST["client_addresses"] == [
        {
            "client": "flow-console",
            "host_key": host_key,
            "redirects": ["/auth/callback"],
            "post_logout": ["/"],
            "backchannel_logout": "/auth/backchannel-logout",
            "web_origin": True,
        },
        {
            "client": "flow-engine",
            "host_key": host_key,
            "redirects": ["/auth/delegation/callback", "/auth/test-run/callback"],
        },
    ]
    # The same paths flow-api serves (console) and passes on (grant page).
    from papaia_flow_services import delegation_page, trial_sign_in  # noqa: PLC0415

    assert trial_sign_in.CALLBACK_PATH in MANIFEST["client_addresses"][1]["redirects"]
    assert delegation_page.CALLBACK_PATH in MANIFEST["client_addresses"][1]["redirects"]


def test_the_bundle_readme_names_no_address_to_enter_by_hand() -> None:
    readme = (ADDON / "README.md").read_text()
    assert "enters them once" not in readme
    assert "enters it once" not in readme
    assert "client_addresses" in readme


def test_pki_init_makes_the_console_key_once_in_the_directory_of_flow_api() -> None:
    script = PKI_INIT.read_text()
    assert 'flow-pki idp-identity flow-console --out "$PKI/api"' in script
    assert 'chmod 0600 "$PKI/api/flow-console.pem"' in script
    lines = [ln.strip() for ln in script.splitlines() if "/client-keys" in ln]
    assert [ln for ln in lines if not ln.startswith("#") and "flow-engine" not in ln] == [
        "if [ -d /client-keys ]; then",
        'write_client_jwks "$PKI/api/flow-console-jwks.json" /client-keys/flow-console.jwks.json'
        ' || echo "pki-init: the public key of flow-console is not handed over" >&2',
    ]


def _write_client_jwks(source: Path, target: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed arguments of the test
        [
            "/bin/sh",
            "-c",
            f'. "{PKI_INIT}" && write_client_jwks "$1" "$2"',
            "sh",
            str(source),
            str(target),
        ],
        env={"PATH": "/usr/bin:/bin", "PKI_INIT_LIB": "1"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_public_key_is_written_whole_readable_and_never_through_a_link(
    tmp_path: Path,
) -> None:
    keys = tmp_path / "api"
    pki_cli.idp_identity(keys, "flow-console")
    folder = tmp_path / "client-keys"
    folder.mkdir(mode=0o755)
    target = folder / "flow-console.jwks.json"
    done = _write_client_jwks(keys / "flow-console-jwks.json", target)
    assert done.returncode == 0, done.stderr
    written = json.loads(target.read_text())
    assert written == json.loads((keys / "flow-console-jwks.json").read_text())
    assert all("d" not in k for k in written["keys"])
    # Readable for the core, writable by no one else (its realm sync refuses that).
    assert oct(target.stat().st_mode & 0o777) == "0o644"
    assert sorted(p.name for p in folder.iterdir()) == ["flow-console.jwks.json"]
    victim = tmp_path / "victim"
    victim.write_text("keep")
    target.unlink()
    target.symlink_to(victim)
    refused = _write_client_jwks(keys / "flow-console-jwks.json", target)
    assert refused.returncode != 0
    assert "link" in refused.stderr
    assert victim.read_text() == "keep"


def test_a_private_key_is_never_handed_over(tmp_path: Path) -> None:
    keys = tmp_path / "api"
    pki_cli.idp_identity(keys, "flow-console")
    folder = tmp_path / "client-keys"
    folder.mkdir()
    refused = _write_client_jwks(keys / "flow-console.pem", folder / "flow-console.jwks.json")
    assert refused.returncode != 0
    assert list(folder.iterdir()) == []


def test_the_catalog_entry_of_the_console_is_served() -> None:
    # The platform links the tile to "/" of the host key flow: the way in
    # passes it once flow-api has the client key (papaia_flow_services.edge).
    (ui,) = [e for e in MANIFEST["exposes"] if e["id"] == "flow.console"][0]["ui"]
    assert ui["host_key"] == "flow" and ui["path"] == "/"
    route = next(e for e in MANIFEST["integration"]["nginx"] if e["host_key"] == "flow")
    assert route["service"] == "flow-api"


_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?:(:?[-?])([^}]*))?\}")
# What the core and the operator set; the patterns of the prompts ask https.
GIVEN = {
    "OIDC_ISSUER": "https://id.example.test/realms/papaia",
    "FLOW_HOST": "https://flow.example.test",
}


def _resolved(value: str) -> str:
    def one(match: re.Match[str]) -> str:
        name, op, arg = match.group(1), match.group(2), match.group(3)
        if name in GIVEN:
            return GIVEN[name]
        return arg or "" if op in {":-", "-"} else ""

    return _VAR.sub(one, value)


def test_flow_api_starts_the_console_with_the_settings_of_the_bundle(tmp_path: Path) -> None:
    """The settings as compose hands them over, with the key flow-pki-init
    writes and a built console in place of the image's files."""
    pki_cli.idp_identity(tmp_path / "api", "flow-console")
    dist = tmp_path / "dist"
    (dist / ".vite").mkdir(parents=True)
    (dist / ".vite" / "manifest.json").write_text("{}")
    env = {k: _resolved(str(v)) for k, v in SERVICES["flow-api"]["environment"].items()}
    env |= {
        "FLOW_CONSOLE_CLIENT_KEY": str(tmp_path / "api" / "flow-console.pem"),
        "FLOW_CONSOLE_DIR": str(dist),
    }
    config = console.config_from_env(env)
    assert config is not None
    assert config.redirect_uri == "https://flow.example.test/auth/callback"
    assert config.authorize_url == GIVEN["OIDC_ISSUER"] + "/protocol/openid-connect/auth"
    assert config.token_url.startswith("https://keycloak:8443/realms/papaia/")
    assert config.logout_url.startswith("https://keycloak:8443/realms/papaia/")
    assert config.client_id == "flow-console"
