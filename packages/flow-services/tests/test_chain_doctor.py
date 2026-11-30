"""``flow-doctor --chain``: the governance chain verifies (FLO-20-A1 "Prüfkette"; SE-60, P-25).

The smoke test of the standalone delivery runs it in flow-control. The
report is pure (entries, anchors, key in; lines and exit code out) and
needs no database; ``main`` reads the chain with the database role and the
anchor key of the service it runs in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_services import chain_doctor, doctor
from papaia_flow_services import governance as gov

AT = "2026-11-24T10:00:00.000000Z"


def _chain(n: int) -> list[gov.Entry]:
    entries, prev = [], gov.GENESIS
    for seq in range(1, n + 1):
        body = json.dumps({"seq": seq, "action": "binding.created"})
        digest = gov.entry_hash(prev, body)
        entries.append(gov.Entry(seq, body, prev, digest))
        prev = digest
    return entries


def _anchor(key: Ed25519PrivateKey, entry: gov.Entry) -> gov.Anchor:
    signature = key.sign(gov.anchor_message(entry.seq, entry.hash, AT))
    return gov.Anchor(entry.seq, entry.hash, AT, gov.key_id(key.public_key()), signature)


def test_an_intact_chain_with_its_anchors_is_reported_intact() -> None:
    key = Ed25519PrivateKey.generate()
    entries = _chain(5)
    lines, code = chain_doctor.report(entries, [_anchor(key, entries[2])], key.public_key())
    assert code == 0
    assert lines == ["OK    chain: 5 entries, 1 anchor, intact"]


def test_an_empty_chain_is_intact() -> None:
    key = Ed25519PrivateKey.generate()
    assert chain_doctor.report([], [], key.public_key()) == (
        ["OK    chain: 0 entries, 0 anchors, intact"],
        0,
    )


def test_a_changed_entry_breaks_the_chain_and_names_where() -> None:
    key = Ed25519PrivateKey.generate()
    entries = _chain(4)
    changed = entries[1]
    entries[1] = gov.Entry(
        changed.seq, changed.body.replace("binding", "secret"), changed.prev_hash, changed.hash
    )
    lines, code = chain_doctor.report(entries, [], key.public_key())
    assert code == 1
    assert lines[0] == "ERROR chain: 1 finding(s) in 4 entries"
    assert "seq 2: hash" in lines


def test_a_deleted_entry_and_a_forged_anchor_are_findings() -> None:
    key, other = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    entries = _chain(4)
    forged = _anchor(other, entries[3])
    # Signed with another key but claiming the installation's key id.
    forged = gov.Anchor(
        forged.seq, forged.hash, forged.at, gov.key_id(key.public_key()), forged.signature
    )
    lines, code = chain_doctor.report([entries[0], *entries[2:]], [forged], key.public_key())
    assert code == 1
    assert {"seq 2: gap", "seq 3: link", "seq 4: anchor_signature"} <= set(lines)


def test_anchors_of_an_earlier_key_are_not_checked_against_the_current_one() -> None:
    old, current = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    entries = _chain(3)
    lines, code = chain_doctor.report(entries, [_anchor(old, entries[1])], current.public_key())
    assert code == 0
    assert lines == ["OK    chain: 3 entries, 1 anchor (1 of an earlier key), intact"]


def test_the_report_is_bounded_and_names_no_body() -> None:
    key = Ed25519PrivateKey.generate()
    entries = [gov.Entry(e.seq, e.body, e.prev_hash, bytes(32)) for e in _chain(60)]
    lines, code = chain_doctor.report(entries, [], key.public_key())
    assert code == 1
    assert len(lines) <= chain_doctor.MAX_LINES + 2
    assert all("binding" not in line for line in lines)


def _key_file(tmp_path: Path, key: Ed25519PrivateKey) -> Path:
    path = tmp_path / "governance.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


def test_main_reads_the_chain_with_the_settings_of_its_service(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = Ed25519PrivateKey.generate()
    entries = _chain(2)
    seen: dict[str, Any] = {}

    async def load(dsn: str) -> tuple[list[gov.Entry], list[gov.Anchor]]:
        seen["dsn"] = dsn
        return entries, [_anchor(key, entries[1])]

    password = tmp_path / "db.password"
    password.write_text("pw-of-the-test\n")
    env = {
        "FLOW_DSN": "postgresql://flow_owner@flow-db:5432/flow",
        "FLOW_DSN_PASSWORD_FILE": str(password),
        "FLOW_GOVERNANCE_KEY": str(_key_file(tmp_path, key)),
    }
    assert chain_doctor.main(env, load=load) == 0
    assert seen["dsn"].startswith("postgresql://flow_owner:")
    out = capsys.readouterr().out
    assert out == "OK    chain: 2 entries, 1 anchor, intact\n"
    assert "pw-of-the-test" not in out


def test_main_without_its_settings_or_database_cannot_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    key = Ed25519PrivateKey.generate()

    async def unreachable(dsn: str) -> tuple[list[gov.Entry], list[gov.Anchor]]:
        raise OSError("connection refused by pw-of-the-test")

    assert chain_doctor.main({}, load=unreachable) == chain_doctor.EX_UNCHECKED
    env = {"FLOW_DSN": "postgresql://flow_owner@flow-db:5432/flow"}
    env["FLOW_GOVERNANCE_KEY"] = str(_key_file(tmp_path, key))
    assert chain_doctor.main(env, load=unreachable) == chain_doctor.EX_UNCHECKED
    out = capsys.readouterr().out.splitlines()
    assert out == ["ERROR chain: not checked (settings)", "ERROR chain: not checked (OSError)"]


def test_flow_doctor_dispatches_the_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[bool] = []

    def chain(env: Any) -> int:
        called.append(True)
        return 7

    monkeypatch.setattr(chain_doctor, "main", chain)
    assert doctor.main(["--chain"]) == 7  # noqa: PLR2004
    assert called == [True]


def test_the_smoke_action_verifies_with_the_public_key_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The smoke action of the bundle (FLOW-088) holds the public half of the
    anchor key, never the private one; a changed entry is still found, and
    both keys or a private key in place of the public one are no check."""
    key = Ed25519PrivateKey.generate()
    entries = _chain(2)

    async def load(dsn: str) -> tuple[list[gov.Entry], list[gov.Anchor]]:
        return entries, [_anchor(key, entries[1])]

    public = tmp_path / "governance.pub"
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    env = {
        "FLOW_DSN": "postgresql://flow_owner@flow-db:5432/flow",
        "FLOW_GOVERNANCE_PUBLIC_KEY": str(public),
    }
    assert chain_doctor.main(env, load=load) == 0
    entries[0] = gov.Entry(1, '{"seq": 1}', entries[0].prev_hash, entries[0].hash)
    assert chain_doctor.main(env, load=load) == 1
    both = env | {"FLOW_GOVERNANCE_KEY": str(_key_file(tmp_path, key))}
    assert chain_doctor.main(both, load=load) == chain_doctor.EX_UNCHECKED
    not_public = env | {"FLOW_GOVERNANCE_PUBLIC_KEY": str(_key_file(tmp_path, key))}
    assert chain_doctor.main(not_public, load=load) == chain_doctor.EX_UNCHECKED
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "OK    chain: 2 entries, 1 anchor, intact"
    assert lines[1].startswith("ERROR chain: 1 finding(s)")
    assert lines[-2:] == ["ERROR chain: not checked (settings)"] * 2
