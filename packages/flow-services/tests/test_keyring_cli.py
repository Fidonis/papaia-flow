"""``flow-keyring``: the operator rewraps the keyring of the secret store
(FLO-53-A4, PLT-65-A3; ADR 0051).

A new master key becomes the active one; ``flow-keyring rewrap`` wraps every
data key with it. An old connection stays usable, a new secret is sealed
under the new key, and the old key opens nothing any more. Each rewrap is
one entry of the governance chain (in the stack one ``papaia.audit/1`` row)
with the host actor and the correlation id; no key material is printed.

The database tests need ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from api_support import reset_governance, reset_secrets
from engine_support import dsn, engine, run  # noqa: F401

from papaia_flow_services import keyring_cli
from papaia_flow_services.secret_store import BuiltinSecrets, Keyring, SecretError

K1, K2 = b"1" * 32, b"2" * 32
VALUE = "value-of-the-old-connection"  # noqa: S105 - test value


def _key_dir(tmp_path: Path, keys: dict[str, bytes]) -> Path:
    directory = tmp_path / "secret-keys"
    directory.mkdir()
    for kid, key in keys.items():
        path = directory / f"{kid}.key"
        path.write_bytes(key)
        os.chmod(path, 0o600)
    return directory


@pytest.mark.parametrize(
    ("actor", "reason"),
    [
        ("", "rotation"),
        ("host admin", "rotation"),
        ("a" * 65, "x"),
        ("ops", ""),
        ("ops", "x" * 501),
        ("ops", "two\nlines"),
    ],
)
def test_actor_and_reason_are_checked(actor: str, reason: str) -> None:
    with pytest.raises(ValueError, match="actor|reason"):
        keyring_cli.checked_actor(actor, reason)


def test_the_keyring_comes_from_the_settings_of_flow_control(tmp_path: Path) -> None:
    directory = _key_dir(tmp_path, {"k1": K1, "k2": K2})
    keyring = keyring_cli.keyring_from(
        {"FLOW_SECRET_KEYS": str(directory), "FLOW_SECRET_ACTIVE_KID": "k2"}
    )
    assert keyring.active == "k2"
    assert sorted(keyring.keys) == ["k1", "k2"]
    with pytest.raises(SecretError):
        keyring_cli.keyring_from({"FLOW_SECRET_KEYS": str(directory)})
    with pytest.raises(ValueError, match="FLOW_SECRET_KEYS"):
        keyring_cli.keyring_from({"FLOW_SECRET_ACTIVE_KID": "k2"})


def test_the_report_names_kids_never_keys(tmp_path: Path) -> None:
    keyring = Keyring({"k1": K1, "k2": K2}, "k2")
    report = keyring_cli.report(keyring, in_use={"k1", "k2"}, rewrapped=None)
    assert report == {
        "active_kid": "k2",
        "kids": ["k1", "k2"],
        "kids_in_use": ["k1", "k2"],
        "retirable": [],
    }
    text = json.dumps(keyring_cli.report(keyring, in_use={"k2"}, rewrapped=3))
    assert '"retirable": ["k1"]' in text
    assert K1.decode() not in text and K2.decode() not in text


def test_rewrap_keeps_the_old_connection_and_seals_new_secrets_under_the_new_key(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with engine(dsn) as env:
            await reset_secrets(dsn)
            await reset_governance(dsn)
            old = BuiltinSecrets(env.pool, Keyring({"k1": K1}, "k1"))
            await old.put("crm-old", "password", VALUE, actor="x")
            rotated = Keyring({"k1": K1, "k2": K2}, "k2")
            result = await keyring_cli.rewrap(
                env.pool, rotated, actor="ops", reason="yearly rotation", correlation_id=None
            )
            assert result == {
                "active_kid": "k2",
                "kids": ["k1", "k2"],
                "kids_in_use": ["k2"],
                "retirable": ["k1"],
                "rewrapped": 1,
            }
            # The old connection opens with the new key alone; the old key
            # opens nothing any more.
            retired = BuiltinSecrets(env.pool, Keyring({"k2": K2}, "k2"))
            assert (await retired.read("crm-old", "password")).value == VALUE
            only_old = BuiltinSecrets(env.pool, Keyring({"k1": K1}, "k1"))
            with pytest.raises(SecretError):
                await only_old.read("crm-old", "password")
            # A new secret is sealed under the new key.
            current = BuiltinSecrets(env.pool, rotated)
            await current.put("crm-new", "password", "new-value", actor="x")
            kids = await env.pool.fetch(
                "SELECT connection, kid FROM flow_secrets.data_keys ORDER BY connection"
            )
            assert [(r["connection"], r["kid"]) for r in kids] == [
                ("crm-new", "k2"),
                ("crm-old", "k2"),
            ]
            # One entry of the governance chain, without a value or key.
            rows = await env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            entries = [json.loads(r["body"]) for r in rows]
            assert [e["action"] for e in entries] == ["secrets.rewrapped"]
            assert entries[0]["actor"] == "host:ops"
            assert VALUE not in json.dumps(entries)
            # Again: nothing left to rewrap, still one entry per run.
            again = await keyring_cli.rewrap(
                env.pool, rotated, actor="ops", reason="check", correlation_id=None
            )
            assert again["rewrapped"] == 0

    run(body())
