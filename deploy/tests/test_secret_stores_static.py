"""Every place that keeps secrets is declared in the manifest (PLT-65-A2, FLO-53).

``secret_stores`` of ``papaia-app.yaml`` names kind, place, where the key
lies and how the store is backed up. The declaration is compared with what
exists: the schemas of the migrations that keep sealed values and the
directories of secret files the compose project hands to the services. A new
store without a declaration fails here. No containers needed.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
ADDON = ROOT / "deploy" / "papaia-addon"
MANIFEST = yaml.safe_load((ADDON / "papaia-app.yaml").read_text(encoding="utf-8"))
SERVICES = yaml.safe_load((ADDON / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
STORES: list[dict[str, Any]] = MANIFEST.get("secret_stores", [])
FIELDS = {"id", "kind", "storage", "key_location", "backup"}
KINDS = {"envelope", "derived-key", "file"}
# Columns that hold a value sealed with a key.
_SEALED = re.compile(r"^\s+(sealed|wrapped)\s+bytea\b", re.MULTILINE)
_SCHEMA = re.compile(r"\b(flow_[a-z_]+)\.[a-z_]+\s*\(")
# Environment names of directories with secrets or keys of a store.
_DIRECTORY = re.compile(r"^FLOW_[A-Z_]*(SECRETS|SECRET_KEYS)$")


def _sealing_schemas() -> set[str]:
    found: set[str] = set()
    for path in (ROOT / "packages").glob("*/src/**/*.sql"):
        text = path.read_text(encoding="utf-8")
        if _SEALED.search(text):
            found |= set(_SCHEMA.findall(text))
    return found


def _secret_directories() -> dict[str, str]:
    found: dict[str, str] = {}
    for service in SERVICES.values():
        environment = service.get("environment") or {}
        for name, value in environment.items():
            if _DIRECTORY.match(name):
                found[name] = str(value)
    return found


def test_every_store_is_declared_with_kind_key_location_and_backup() -> None:
    assert STORES, "papaia-app.yaml declares no secret_stores"
    ids = [store.get("id") for store in STORES]
    assert len(ids) == len(set(ids))
    for store in STORES:
        assert set(store) - {"schemas", "directory_env", "key_env"} == FIELDS, store.get("id")
        assert store["kind"] in KINDS, store["id"]
        for name in FIELDS:
            assert isinstance(store[name], str), (store["id"], name)
            assert store[name].strip(), (store["id"], name)
        assert bool(store.get("schemas")) != bool(store.get("directory_env")), store["id"]


def test_no_schema_keeps_sealed_values_without_a_declaration() -> None:
    declared = {schema for store in STORES for schema in store.get("schemas", [])}
    assert _sealing_schemas() == {"flow_secrets", "flow_broker", "flow_api"}
    assert declared == _sealing_schemas()


def test_no_directory_of_secret_files_is_handed_over_without_a_declaration() -> None:
    declared = {
        store[key] for store in STORES for key in ("directory_env", "key_env") if key in store
    }
    assert set(_secret_directories()) == {"FLOW_SECRET_KEYS", "FLOW_SIGNING_SECRETS"}
    assert declared == set(_secret_directories())


def test_keys_lie_outside_the_database_in_files_of_the_service() -> None:
    directories = _secret_directories()
    for store in STORES:
        for key in ("directory_env", "key_env"):
            if key in store:
                # A path of the service's own read-only volume, never a value.
                assert directories[store[key]].startswith("/run/flow/"), store["id"]
        if store.get("schemas"):
            # A key from the browser's cookie (ADR 0178) has no directory;
            # every other key of a schema lies in one.
            from_cookie = store["kind"] == "derived-key" and "cookie" in store["key_location"]
            assert "key_env" in store or from_cookie, store["id"]
            assert "outside the database" in store["key_location"], store["id"]


def test_the_database_service_never_sees_a_key_directory() -> None:
    database = SERVICES["flow-db"]
    assert not any(_DIRECTORY.match(name) for name in database.get("environment") or {})
    # Its own password file only (FLO-53-A1): the subpath "db", read only.
    pki = [v for v in database.get("volumes") or [] if "flow-pki" in str(v)]
    assert pki == [
        {
            "type": "volume",
            "source": "flow-pki",
            "target": "/run/flow-db",
            "read_only": True,
            "volume": {"subpath": "db"},
        }
    ], pki
