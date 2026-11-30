"""Federated governance events: format, signature and offline verification
(docs/federation/governance-events-v1.md; ADR 0085, ADR 0086)."""

from __future__ import annotations

import asyncio
import json
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from papaia_flow_services import federation as fed
from papaia_flow_services import governance as gov

KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
OTHER = Ed25519PrivateKey.from_private_bytes(bytes(range(1, 33)))
PSEUDONYMS = gov.Pseudonyms(b"k" * 32)
SOURCE = fed.Source("flow", "inst-a")
SIGNER = fed.Signer(SOURCE, KEY, PSEUDONYMS)
KEYS = {gov.key_id(KEY.public_key()): KEY.public_key()}


def _schema() -> dict[str, Any]:
    text = (
        resources.files("papaia_flow_services")
        .joinpath("documents/governance-event.v1.schema.json")
        .read_text("utf-8")
    )
    schema: dict[str, Any] = json.loads(text)
    return schema


def _body(seq: int, action: str, detail: dict[str, Any], **kw: str) -> str:
    entry = {
        "seq": seq,
        "at": f"2026-11-18T10:00:{seq:02d}.000000Z",
        "action": action,
        "object_kind": kw.get("object_kind", "folder"),
        "object": kw.get("object", f"/f{seq}"),
        "actor": kw.get("actor", "anna.author"),
        "detail": detail,
    }
    return json.dumps(entry, sort_keys=True)


def _chain(*bodies: str) -> list[gov.Entry]:
    out: list[gov.Entry] = []
    prev = gov.GENESIS
    for i, body in enumerate(bodies, start=1):
        h = gov.entry_hash(prev, body)
        out.append(gov.Entry(i, body, prev, h))
        prev = h
    return out


def _anchor(entry: gov.Entry, key: Ed25519PrivateKey = KEY) -> gov.Anchor:
    at = "2026-11-18T11:00:00.000000Z"
    return gov.Anchor(
        entry.seq,
        entry.hash,
        at,
        gov.key_id(key.public_key()),
        key.sign(gov.anchor_message(entry.seq, entry.hash, at)),
    )


def _plain(n: int) -> list[gov.Entry]:
    return _chain(*(_body(i, "binding.created", {"role": "author"}) for i in range(1, n + 1)))


def _lines(entries: list[gov.Entry], anchors: list[gov.Anchor] | None = None) -> list[str]:
    return [fed.line(SIGNER.entry(e)) for e in entries] + [
        fed.line(SIGNER.anchor(a)) for a in anchors or []
    ]


def _kinds(findings: list[fed.EventFinding]) -> list[str]:
    return [f.kind for f in findings]


# -- canonical JSON -------------------------------------------------------------------


def test_canonical_json_sorts_members_and_has_no_white_space() -> None:
    assert (
        fed.canonical({"b": 1, "a": [True, None, "ü\n"]})
        == ('{"a":[true,null,"ü\\n"],"b":1}').encode()
    )


def test_canonical_json_refuses_floats() -> None:
    with pytest.raises(ValueError, match="float"):
        fed.canonical({"a": 1.5})


def test_source_names_are_checked() -> None:
    with pytest.raises(ValueError, match="installation"):
        fed.Source("flow", "Inst A")


# -- events ---------------------------------------------------------------------------


def test_entry_event_matches_the_schema_and_pseudonymises_persons() -> None:
    entries = _chain(
        _body(1, "binding.created", {"subject": "bob", "role": "author"}, actor="anna.author")
    )
    delivered = SIGNER.entry(entries[0])
    jsonschema.validate(delivered, _schema())
    event = delivered["event"]
    assert event["id"] == "flow:inst-a:entry:1"
    assert event["source"] == {
        "product": "flow",
        "installation": "inst-a",
        "key_id": gov.key_id(KEY.public_key()),
    }
    assert event["entry"]["actor"] == PSEUDONYMS.of("anna.author")
    assert event["entry"]["detail"]["subject"] == PSEUDONYMS.of("bob")
    assert event["entry"]["hash"] == entries[0].hash.hex()
    assert event["entry"]["prev_hash"] == "00" * 32
    text = fed.line(delivered)
    assert "anna.author" not in text
    assert "bob" not in text


def test_anchor_event_matches_the_schema() -> None:
    entries = _plain(2)
    delivered = SIGNER.anchor(_anchor(entries[1]))
    jsonschema.validate(delivered, _schema())
    assert delivered["event"]["id"] == "flow:inst-a:anchor:2"
    assert delivered["event"]["anchor"]["format"] == "flow-governance-anchor-v1"


def test_building_an_event_twice_gives_the_same_bytes() -> None:
    entry = _plain(1)[0]
    assert fed.line(SIGNER.entry(entry)) == fed.line(SIGNER.entry(entry))


def test_signature_is_bound_to_the_event_and_the_prefix() -> None:
    delivered = SIGNER.entry(_plain(1)[0])
    raw = fed.unb64(delivered["signature"])
    KEY.public_key().verify(raw, fed.SIGNING_PREFIX + fed.canonical(delivered["event"]))


# -- the suite deputy record (ADR 0086) -------------------------------------------------


def _deputy_entries() -> list[gov.Entry]:
    named = {
        "delegation": 7,
        "delegator": "dora.owner",
        "subject": "dan.deputy",
        "environment": "prod",
        "until": "2027-01-10T00:00:00+00:00",
        "by_admin": False,
    }
    renewed = dict(named, delegation=8, renews=7, until="2027-03-01T08:00:00+00:00")
    ended = {
        "delegation": 8,
        "delegator": "dora.owner",
        "subject": "dan.deputy",
        "environment": "prod",
        "until": "2027-03-01T08:00:00+00:00",
    }
    return _chain(
        _body(1, "delegation.created", named, object="/finance", actor="dora.owner"),
        _body(2, "delegation.renewed", renewed, object="/finance", actor="dora.owner"),
        _body(3, "delegation.ended", ended, object="/finance", actor="dan.deputy"),
    )


def test_deputy_entries_carry_the_suite_deputy_record() -> None:
    records = [SIGNER.entry(e)["event"]["deputy"] for e in _deputy_entries()]
    for e in _deputy_entries():
        jsonschema.validate(SIGNER.entry(e), _schema())
    assert [r["state"] for r in records] == ["named", "renewed", "ended"]
    assert records[0] == {
        "schema": "papaia.deputy/v1",
        "record": "flow:inst-a:deputy:7",
        "state": "named",
        "principal": PSEUDONYMS.of("dora.owner"),
        "deputy": PSEUDONYMS.of("dan.deputy"),
        "scope": "flow:prod:/finance",
        "valid_until": "2027-01-10T00:00:00.000000Z",
        "renews": None,
    }
    assert records[1]["renews"] == "flow:inst-a:deputy:7"
    assert records[2]["record"] == "flow:inst-a:deputy:8"


def test_old_deputy_entries_without_the_facts_carry_no_record() -> None:
    # Entries written before the record existed lack the environment.
    old = _chain(_body(1, "delegation.ended", {"delegation": 3}, object="/finance"))
    assert "deputy" not in SIGNER.entry(old[0])["event"]


# -- verification ---------------------------------------------------------------------


def test_a_complete_delivery_verifies_and_moves_the_head() -> None:
    entries = _plain(3)
    findings, heads = fed.verify_events(_lines(entries, [_anchor(entries[2])]), KEYS)
    assert findings == []
    assert heads[("flow", "inst-a")] == fed.Head(3, entries[2].hash.hex(), 3)


def test_repeated_delivery_is_idempotent() -> None:
    lines = _lines(_plain(2))
    findings, heads = fed.verify_events(lines + lines + lines[:1], KEYS)
    assert findings == []
    assert heads[("flow", "inst-a")].seq == 2


def test_same_id_with_other_bytes_is_a_conflict() -> None:
    entries = _plain(2)
    forged = _chain(_body(1, "binding.created", {"role": "admin"}))
    lines = _lines(entries) + _lines(forged)
    findings, _ = fed.verify_events(lines, KEYS)
    assert _kinds(findings) == ["conflict"]
    assert findings[0].id == "flow:inst-a:entry:1"


def test_a_missing_entry_is_a_gap_and_stops_the_head() -> None:
    entries = _plain(4)
    findings, heads = fed.verify_events(_lines([entries[0], entries[2], entries[3]]), KEYS)
    assert _kinds(findings) == ["gap"]
    assert findings[0].seq == 3
    assert heads[("flow", "inst-a")].seq == 1


def test_a_broken_link_is_found() -> None:
    entries = _plain(2)
    other = _chain(_body(1, "binding.created", {"role": "x"}), _body(2, "binding.created", {}))
    findings, heads = fed.verify_events(_lines([entries[0], other[1]]), KEYS)
    assert _kinds(findings) == ["link"]
    assert heads[("flow", "inst-a")].seq == 1


def test_verification_continues_from_a_known_head() -> None:
    entries = _plain(3)
    _, heads = fed.verify_events(_lines(entries[:2]), KEYS)
    findings, heads = fed.verify_events(_lines(entries[2:]), KEYS, heads)
    assert findings == []
    assert heads[("flow", "inst-a")].seq == 3
    # Starting from nothing, entry 3 alone is a gap.
    findings, _ = fed.verify_events(_lines(entries[2:]), KEYS)
    assert _kinds(findings) == ["gap"]


def test_a_changed_event_fails_its_signature() -> None:
    delivered = SIGNER.entry(_plain(1)[0])
    delivered["event"]["entry"]["type"] = "binding.revoked"
    findings, heads = fed.verify_events([fed.line(delivered)], KEYS)
    assert _kinds(findings) == ["signature"]
    assert ("flow", "inst-a") not in heads


def test_an_unknown_key_is_reported() -> None:
    signer = fed.Signer(SOURCE, OTHER, PSEUDONYMS)
    findings, _ = fed.verify_events([fed.line(signer.entry(_plain(1)[0]))], KEYS)
    assert _kinds(findings) == ["key_unknown"]


def test_a_wrong_id_is_reported() -> None:
    delivered = SIGNER.entry(_plain(1)[0])
    delivered["event"]["id"] = "flow:inst-a:entry:9"
    delivered["signature"] = fed.b64(
        KEY.sign(fed.SIGNING_PREFIX + fed.canonical(delivered["event"]))
    )
    findings, _ = fed.verify_events([fed.line(delivered)], KEYS)
    assert _kinds(findings) == ["id"]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"event": {}, "signature": "x"}',
        '{"event": {"schema": "papaia.governance.event/v1"}, "signature": "x"}',
    ],
)
def test_malformed_lines_are_reported(text: str) -> None:
    findings, _ = fed.verify_events([text], KEYS)
    assert _kinds(findings) == ["malformed"]


def test_unknown_member_is_malformed() -> None:
    delivered = SIGNER.entry(_plain(1)[0])
    delivered["event"]["extra"] = 1
    findings, _ = fed.verify_events([fed.line(delivered)], KEYS)
    assert _kinds(findings) == ["malformed"]


def test_unknown_schema_version_is_reported() -> None:
    delivered = SIGNER.entry(_plain(1)[0])
    delivered["event"]["schema"] = "papaia.governance.event/v9"
    findings, _ = fed.verify_events([fed.line(delivered)], KEYS)
    assert _kinds(findings) == ["schema"]


def test_an_anchor_with_another_hash_is_reported() -> None:
    entries = _plain(2)
    other = _plain(3)
    wrong = _anchor(gov.Entry(2, "", b"", other[2].hash))
    findings, heads = fed.verify_events(_lines(entries, [wrong]), KEYS)
    assert _kinds(findings) == ["anchor_hash"]
    assert heads[("flow", "inst-a")].anchored_seq == 0


def test_an_anchor_with_a_bad_product_signature_is_reported() -> None:
    entries = _plain(1)
    good = _anchor(entries[0])
    bad = gov.Anchor(good.seq, good.hash, good.at, good.key_id, OTHER.sign(b"x"))
    findings, _ = fed.verify_events(_lines(entries, [bad]), KEYS)
    assert _kinds(findings) == ["anchor_signature"]


# -- directory transport ----------------------------------------------------------------


def test_directory_sink_writes_complete_files_only(tmp_path: Path) -> None:
    sink = fed.DirectorySink(tmp_path)
    lines = _lines(_plain(2))
    asyncio.run(sink.send(1, 2, lines))
    asyncio.run(sink.send(1, 2, lines))  # a repeated batch replaces the same file
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["000000000001-000000000002.jsonl"]
    assert (tmp_path / files[0]).read_text("utf-8").splitlines() == lines
    read = fed.read_directory(tmp_path)
    findings, heads = fed.verify_events(read, KEYS)
    assert findings == []
    assert heads[("flow", "inst-a")].seq == 2


def test_directory_reader_ignores_unfinished_files(tmp_path: Path) -> None:
    (tmp_path / ".000000000001-000000000001.jsonl.tmp").write_text("partial", "utf-8")
    assert fed.read_directory(tmp_path) == []


# -- offline command ----------------------------------------------------------------------


def test_command_verifies_a_directory_with_the_public_key(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    private = tmp_path / "governance.pem"
    private.write_bytes(
        KEY.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    assert fed.main(["public-key", str(private)]) == 0
    public = tmp_path / "flow-inst-a.pem"
    public.write_text(capsys.readouterr().out, "utf-8")
    events = tmp_path / "events"
    events.mkdir()
    entries = _plain(2)
    asyncio.run(fed.DirectorySink(events).send(1, 2, _lines(entries)))
    assert fed.main(["verify", str(events), "--key", str(public)]) == 0
    assert f"head flow:inst-a seq=2 hash={entries[1].hash.hex()}" in capsys.readouterr().out
    (events / "000000000003-000000000003.jsonl").write_text("x\n", "utf-8")
    assert fed.main(["verify", str(events), "--key", str(public)]) == 1
    assert "finding malformed" in capsys.readouterr().out
