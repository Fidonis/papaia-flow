"""Bundle of a workflow, format 2: canonical form, digests, strict reading (ADR 0114)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import validate_text
from papaia_flow_release import bundle
from release_cases import fixture

R3 = fixture("r3-schedule-digest.yaml")
PERSONAL = ("author", "person", "mail", "address", "created_by", "submitter", "secret", "token")


def content(text: str = R3) -> dict[str, Any]:
    data = load(text).data
    name = data["metadata"]["name"]
    return {
        "workflow": name,
        "version": "1.1",
        "environment": "dev",
        "origin": {"installation": "0b0e6d1c-52a5-4f0b-9d3f-0a4b8b5a8a11"},
        "data_class": data["spec"]["data_class"],
        "capabilities": ["tool:schedule/cron:read"],
        "authors": 2,
        "changelog": [
            {"version": "1.0", "bump": "first", "reasons": [], "change_note": "", "changes": []},
            {
                "version": "1.1",
                "bump": "minor",
                "reasons": [],
                "change_note": "later in the morning",
                "changes": ["trigger 'weekly' changed"],
            },
        ],
        "definitions": [
            {
                "workflow": name,
                "role": "root",
                "version": "1.1",
                "definition": text,
                "definition_digest": validate_text(text).definition_digest,
            }
        ],
        "requires": bundle.requirements([data], {"helpdesk-db": "sql@1"}),
    }


def test_requirements_name_types_and_connections_never_values() -> None:
    needs = bundle.requirements([load(R3).data], {"helpdesk-db": "sql@1"})
    assert needs["triggers"] == ["schedule/cron@1"]
    assert "sql/query@1" in needs["actions"]
    assert {"name": "helpdesk-db", "contract": "sql@1"} in needs["connections"]
    assert all(set(c) == {"name", "contract"} for c in needs["connections"])
    assert needs["roles"] == []
    assert needs["groups"] == ["operations-lead"]


def test_the_same_content_gives_the_same_bytes() -> None:
    first = bundle.text_of(bundle.build(content()))
    second = bundle.text_of(bundle.build(json.loads(json.dumps(content()))))
    assert first == second
    assert first.startswith('{"content":{')
    again = json.dumps(json.loads(first), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert again == first
    document = bundle.parse(first)
    assert bundle.verify_digests(document) == document["content"]
    assert bundle.digest_of(document["manifest"]).startswith("sha256:")
    assert bundle.signed_message(document["manifest"]).startswith(b"papaia-flow-bundle-v2\n")


def test_the_format_has_no_place_for_persons_secrets_or_connection_values() -> None:
    names: set[str] = set()

    def walk(schema: Any) -> None:
        if isinstance(schema, dict):
            names.update(schema.get("properties", {}))
            # Closed everywhere; the one open map holds digests by workflow name.
            closed = (False, {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"})
            assert schema.get("type") != "object" or schema.get("additionalProperties") in closed
            for value in schema.values():
                walk(value)
        elif isinstance(schema, list):
            for value in schema:
                walk(value)

    walk(bundle.SCHEMA)
    # ``authors`` is a count. ``persons`` is the mark of a bundle whose
    # definitions name persons themselves: the places, never an identifier.
    hits = {n for n in names for word in PERSONAL if word in n} - {"authors", "persons"}
    assert hits == set()
    assert bundle.SCHEMA["properties"]["content"]["properties"]["persons"]["items"] == {
        "type": "string",
        "pattern": bundle.PERSONS_PLACE,
    }
    assert "persons" not in bundle.SCHEMA["properties"]["content"]["required"]
    assert bundle.SCHEMA["properties"]["content"]["properties"]["authors"] == {
        "type": "integer",
        "minimum": 0,
    }
    connection = bundle.SCHEMA["properties"]["content"]["properties"]["requires"]["properties"][
        "connections"
    ]["items"]
    assert set(connection["properties"]) == {"name", "contract"}
    with_person = content()
    with_person["authors"] = ["P-anna"]
    with pytest.raises(bundle.BundleError) as refused:
        bundle.build(with_person)
    assert refused.value.reason == "shape"


def test_one_changed_character_is_noticed() -> None:
    text = bundle.text_of(bundle.build(content()))
    place = text.index("helpdesk-db")
    altered = text[:place] + "x" + text[place + 1 :]
    with pytest.raises(bundle.BundleError) as refused:
        bundle.verify_digests(bundle.parse(altered))
    assert refused.value.reason == "tampered"
    document = bundle.parse(text)
    document["manifest"]["content"] = "sha256:" + "0" * 64
    with pytest.raises(bundle.BundleError) as refused:
        bundle.verify_digests(document)
    assert refused.value.reason == "tampered"
    swapped = bundle.build(content())
    swapped["content"]["definitions"][0]["definition"] = R3.replace("helpdesk-db", "other-db")
    swapped["manifest"]["content"] = bundle.build(swapped["content"] | {})["manifest"]["content"]
    with pytest.raises(bundle.BundleError) as refused:
        bundle.verify_digests(swapped)
    assert refused.value.reason == "tampered"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("{", "syntax"),
        ("[]", "shape"),
        ('{"a":1,"a":2}', "duplicate"),
        ('{"a":1.5}', "number"),
        ('{"a":NaN}', "number"),
        ('{"a": 1}', "canonical"),
        ('{"b":1,"a":2}', "canonical"),
        ("[" * 40 + "]" * 40, "depth"),
        # Half a surrogate pair is no text that has canonical bytes.
        ('{"a":"\ud800"}', "syntax"),
        ('{"a":"\\ud800"}', "syntax"),
        ('{"a":"' + "x" * bundle.MAX_BYTES + '"}', "size"),
    ],
)
def test_reading_is_strict(text: str, reason: str) -> None:
    with pytest.raises(bundle.BundleError) as refused:
        bundle.parse(text)
    assert refused.value.reason == reason


def test_a_document_of_another_kind_or_format_is_refused() -> None:
    document = bundle.build(content())
    for change in ({"kind": "Other"}, {"format": 3}, {"extra": 1}):
        text = bundle.text_of({**document, **change})
        with pytest.raises(bundle.BundleError) as refused:
            bundle.parse(text)
        assert refused.value.reason == "shape"


def test_rename_changes_the_name_and_nothing_else() -> None:
    renamed = bundle.rename(R3, "weekly-copy", None)
    data, old = load(renamed).data, load(R3).data
    assert data["metadata"]["name"] == "weekly-copy"
    data["metadata"]["name"] = old["metadata"]["name"]
    assert data == old
    moved = load(bundle.rename(R3, "weekly-copy", "other/place")).data
    assert moved["metadata"]["folder"] == "other/place"
    assert moved["spec"] == old["spec"]
    with pytest.raises(bundle.BundleError):
        bundle.rename(R3, "Not A Name", None)


def test_literal_persons_of_a_definition_are_found_by_place() -> None:
    data = {
        "spec": {
            "settings": {
                "owner": {"type": "person", "default": "P-carl"},
                "team": {"type": "role", "default": "ops"},
            },
            "steps": [
                {"id": "tell", "type": "notify@1", "to": {"persons": ["P-b", "P-a", "${x}"]}},
                {"id": "ops", "type": "notify@1", "to": {"roles": ["ops"]}},
                {
                    "id": "each",
                    "type": "for@1",
                    "steps": [
                        {
                            "id": "ask",
                            "type": "approval@1",
                            "assignees": {"persons": ["P-a"]},
                            "escalation": [{"after": "1d", "to": {"persons": ["P-boss"]}}],
                        }
                    ],
                },
            ],
        }
    }
    assert bundle.literal_persons(data) == {
        "setting 'owner'": ["P-carl"],
        "step 'tell'": ["P-a", "P-b"],
        "step 'ask'": ["P-a", "P-boss"],
    }
    assert bundle.literal_persons({"spec": {"steps": []}}) == {}
