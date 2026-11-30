"""No secret as an environment value in the standalone delivery (FLO-53-A1, PLT-65-A1).

``docker inspect`` shows the environment, the command and the labels of a
container. The delivery therefore hands every secret over as a file:
flow-pki-init alone reads the secrets of the installation (``secrets.env``)
and writes each into the directory of the one service that needs it, which
mounts that directory read-only and names the file in a ``*_FILE`` setting.

The same checks of the add-on belong to the core
(``deploy/tests/test_secrets_as_files_static.py``); the live counterpart
against a running delivery is ``deploy/tests/test_secrets_inspect_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

EDITION = Path(__file__).resolve().parent.parent
COMPOSE = EDITION / "docker-compose.yml"
PKI_INIT = EDITION / "pki" / "pki-init.sh"
FLOWCTL = EDITION / "flowctl"

_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")
_DSN = re.compile(r"^postgres(?:ql)?://(?P<role>[a-z_]+)@flow-db:5432/flow")
# Settings whose name says "secret" hold a path, never the value.
_SECRET_SETTING = re.compile(r"(PASSWORD|SECRET|SECRETS|TOKEN|_KEY|_KEYS)$")
_PUT = re.compile(r'^\s*put_secret (?P<name>[A-Z_]+) "\$PKI/(?P<dir>[a-z-]+)/', re.MULTILINE)


def _edition_secrets() -> set[str]:
    text = FLOWCTL.read_text(encoding="utf-8")
    match = re.search(r'^readonly SECRET_NAMES="([A-Z_ ]+)"$', text, re.MULTILINE)
    assert match is not None
    return set(match.group(1).split())


def _services() -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))[
        "services"
    ]
    return services


def _environment(service: dict[str, Any]) -> dict[str, str]:
    env = service.get("environment") or {}
    assert isinstance(env, dict), "environment as a mapping"
    return {str(k): "" if v is None else str(v) for k, v in env.items()}


def _pki_mounts(service: dict[str, Any]) -> dict[str, tuple[str, bool]]:
    """target -> (subpath of flow-pki, read-only) of every flow-pki mount."""
    out = {}
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict) and volume.get("source") == "flow-pki":
            subpath = (volume.get("volume") or {}).get("subpath", "")
            out[str(volume["target"])] = (str(subpath), volume.get("read_only") is True)
    return out


def test_no_secret_reaches_a_container_as_a_value() -> None:
    secrets = _edition_secrets()
    assert secrets, "the secrets of the delivery are known"
    text = COMPOSE.read_text(encoding="utf-8")
    used = set(_REFERENCE.findall(text))
    assert used & secrets == set(), "a secret is interpolated into the compose file"
    assert "secrets" not in yaml.safe_load(text), "Compose refuses them in read-only services"
    for name, service in _services().items():
        env = _environment(service)
        for key, value in env.items():
            # A path, or a path setting of the operator (no secret, see above).
            if _SECRET_SETTING.search(key) and value:
                assert value.startswith(("/", "${")), f"{name}: {key} must name a file"
        for key in ("POSTGRES_PASSWORD", "PGPASSWORD", "KC_DB_PASSWORD"):
            assert key not in env, f"{name}: {key}"
        assert "KC_BOOTSTRAP_ADMIN_PASSWORD" not in env, name


def test_every_database_password_is_a_file_of_the_service() -> None:
    seen = 0
    for name, service in _services().items():
        env = _environment(service)
        if "FLOW_DSN" not in env:
            continue
        seen += 1
        assert _DSN.match(env["FLOW_DSN"]), f"{name}: FLOW_DSN names a role without password"
        path = env.get("FLOW_DSN_PASSWORD_FILE", "")
        mounts = _pki_mounts(service)
        directory = str(Path(path).parent)
        assert directory in mounts, f"{name}: {path} lies in no mount of flow-pki"
        assert mounts[directory][1], f"{name}: the password directory is mounted read-only"
    assert seen >= 3


def test_only_flow_pki_init_reads_the_secrets_of_the_installation() -> None:
    readers = []
    for name, service in _services().items():
        for volume in service.get("volumes") or []:
            if isinstance(volume, dict) and str(volume.get("target", "")).endswith("secrets.env"):
                assert volume.get("read_only") is True
                assert service.get("network_mode") == "none"
                readers.append(name)
    assert readers == ["flow-pki-init"]
    assert _environment(_services()["flow-pki-init"])["FLOW_SECRETS_FILE"].endswith("secrets.env")


# Directory of flow-pki -> the services that may mount it (least privilege).
OWNERS = {
    # The realm setup reads public keys of flow-control's directory.
    "control": {"flow-control", "flow-idp-setup"},
    "api": {"flow-api"},
    "ingress": {"flow-ingress"},
    "db": {"flow-db"},
    "db-init": {"flow-db-init"},
    "idp-secrets": {"flow-idp"},
    "setup": {"flow-idp-setup"},
    "lifecycle": {"flow-lifecycle"},
}


def test_each_secret_file_is_mounted_by_the_services_that_need_it_only() -> None:
    written = {(m["name"], m["dir"]) for m in _PUT.finditer(PKI_INIT.read_text(encoding="utf-8"))}
    assert {name for name, _ in written} <= _edition_secrets()
    assert {directory for _, directory in written} == set(OWNERS)
    mounted: dict[str, set[str]] = {}
    for name, service in _services().items():
        for subpath, read_only in _pki_mounts(service).values():
            if subpath in OWNERS:
                assert read_only, f"{name}: {subpath} is mounted read-only"
                mounted.setdefault(subpath, set()).add(name)
    assert mounted == OWNERS


def test_the_identity_provider_reads_its_passwords_from_files() -> None:
    services = _services()
    idp = " ".join(services["flow-idp"]["entrypoint"])
    assert 'KC_DB_PASSWORD="$$(< /run/flow-idp/db.password)"' in idp
    assert 'KC_BOOTSTRAP_ADMIN_PASSWORD="$$(< /run/flow-idp/admin.password)"' in idp
    assert "exec /home/flow-idp/server/bin/kc.sh" in idp
    init = services["flow-db-init"]
    assert init["environment"]["PGPASSFILE"] == "/run/flow-db-init/pgpass"
    assert "/run/flow-db-init/idp-db.password" in " ".join(init["entrypoint"])
    setup = _environment(services["flow-idp-setup"])
    # The settings name files; no password is compared here.
    assert setup["FLOW_IDP_ADMIN_PASSWORD_FILE"] == (
        "/run/flow-setup/idp-admin.password"  # noqa: S105 - a path
    )
    assert setup["FLOW_ADMIN_INITIAL_PASSWORD_FILE"] == (
        "/run/flow-setup/admin-initial.password"  # noqa: S105 - a path
    )


def test_flowctl_hands_compose_the_path_of_the_secrets_not_their_values() -> None:
    text = FLOWCTL.read_text(encoding="utf-8")
    call = text[text.index("compose() {") :]
    call = call[: call.index("\n}\n")]
    assert 'FLOW_SECRETS_FILE="$SECRETS_ENV" runtime compose' in call
    assert '--env-file "$SECRETS_ENV"' not in call
