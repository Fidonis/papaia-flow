"""No secret as an environment value in the add-on (FLO-53-A1, PLT-65-A1).

``docker inspect`` shows the environment, the command and the labels of a
container. The add-on therefore hands every secret over as a file:
flow-pki-init alone reads the secrets of the installation (the add-on's
``.env``) and writes each into the directory of the one service that needs
it, which mounts that directory read-only and names the file in a
``*_FILE`` setting.

The core is tested without ``editions/`` (ADR 0109, ``make core-isolated``),
so the same checks of the standalone delivery are the edition's own:
``editions/standalone/tests/test_secrets_as_files_static.py``. The live
counterpart against a running delivery is ``test_secrets_inspect_live.py``.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
COMPOSE = ADDON / "docker-compose.yml"
PKI_INIT = ADDON / "integration" / "papaia-flow" / "pki-init.sh"

_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)")
_DSN = re.compile(r"^postgres(?:ql)?://(?P<role>[a-z_]+)@flow-db:5432/flow")
# Settings whose name says "secret" hold a path, never the value.
_SECRET_SETTING = re.compile(r"(PASSWORD|SECRET|SECRETS|TOKEN|_KEY|_KEYS)$")
_PUT = re.compile(r'^\s*put_secret (?P<name>[A-Z_]+) "\$PKI/(?P<dir>[a-z-]+)/', re.MULTILINE)


def _addon_secrets() -> set[str]:
    manifest = yaml.safe_load((ADDON / "papaia-app.yaml").read_text(encoding="utf-8"))
    names = {
        name
        for name, prompt in (manifest.get("env_prompts") or {}).items()
        if isinstance(prompt, dict) and prompt.get("secret") is True
    }
    # Written by the core (model key, signing secrets of add-on events, ADR
    # 0185) or asked as text (registry client).
    return names | {"PAPAIA_MODEL_KEY", "FLOW_EVENT_SECRETS", "PAPAIA_FLOW_CONNECT_CLIENT_SECRET"}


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
    secrets = _addon_secrets()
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
    "control": {"flow-control"},
    "api": {"flow-api"},
    "ingress": {"flow-ingress"},
    "worker": {"flow-worker"},
    "db": {"flow-db"},
    "lifecycle": {"flow-lifecycle"},
    "restore": {"flow-post-restore"},
    # The action smoke (FLOW-088): the database password for its read-only
    # check of the chain, beside the trust of flow-api and the public anchor key.
    "smoke": {"flow-smoke"},
    # The secret at the OTLP collector (ADR 0237): who sends spans.
    **{
        f"provider-{name}": {f"provider-{name}"}
        for name in ("files", "http", "mail", "docs", "soap", "sql", "link")
    },
}


def test_each_secret_file_is_mounted_by_the_services_that_need_it_only() -> None:
    written = {(m["name"], m["dir"]) for m in _PUT.finditer(PKI_INIT.read_text(encoding="utf-8"))}
    assert {name for name, _ in written} <= _addon_secrets()
    assert {directory for _, directory in written} == set(OWNERS)
    mounted: dict[str, set[str]] = {}
    for name, service in _services().items():
        for subpath, read_only in _pki_mounts(service).values():
            if subpath in OWNERS:
                assert read_only, f"{name}: {subpath} is mounted read-only"
                mounted.setdefault(subpath, set()).add(name)
    assert mounted == OWNERS
