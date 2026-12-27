"""FL-36, GV-17: workflows in the platform inventory ``papaia.inventory/1`` (ADR 0164).

The first part needs no database: the document is valid against the schema
of the kit, carries no content and marks a leaving owner. The API part needs
``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

import pytest
from api_support import HELLO, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture
from papaia_kit import contract_dir

from papaia_flow_access.matrix import Action, capable
from papaia_flow_access.model import Principal, Share, ShareLevel, SubjectKind
from papaia_flow_services import inventory
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.inventory import InventoryError, WorkflowFacts

TODAY = dt.date(2026, 11, 23)
OWNER = "5b0e8f0a-2c51-4d7e-9a43-1f6c2d8e9b10"
APPROVER = "e1f2a3b4-c5d6-4e7f-8a9b-0c1d2e3f4a5b"
SECRET_WORDING = "Bitte nur an Frau Beispiel weiterleiten"

DEFINITION: dict[str, Any] = {
    "metadata": {
        "name": "invoice-intake",
        "title": "Eingangsrechnungen ablegen",
        "description": SECRET_WORDING,
    },
    "spec": {
        "data_class": "confidential",
        "run_as": {"mode": "service", "identity": "svc-flow-paperless"},
        "steps": [{"id": "file", "type": "paperless/update_document@1", "note": SECRET_WORDING}],
    },
}
CAPABILITIES = (
    "tool:paperless/get_document:read",
    "tool:paperless/update_document:write",
    "llm:default:data",
)


def _facts(**changes: Any) -> WorkflowFacts:
    base: dict[str, Any] = {
        "workflow": "invoice-intake",
        "status": "active",
        "owner": OWNER,
        "created_on": dt.date(2026, 3, 14),
        "data": DEFINITION,
        "capabilities": CAPABILITIES,
        "version": "4.0",
        "owner_active": True,
        "approver": APPROVER,
        "approved_on": dt.date(2026, 9, 30),
        "last_used_on": dt.date(2026, 11, 20),
        "groups": frozenset({"buchhaltung"}),
        "persons": 0,
    }
    return WorkflowFacts(**(base | changes))


def _doc(*facts: WorkflowFacts) -> dict[str, Any]:
    return inventory.document([inventory.item(f, today=TODAY) for f in facts], today=TODAY)


# -- without a database ----------------------------------------------------------------


def test_document_is_valid_against_the_schema_of_the_kit() -> None:
    doc = _doc(
        _facts(),
        _facts(workflow="a-draft", status="draft", version="", approver="", approved_on=None),
        _facts(workflow="z-old", status="archived", capabilities=(), data={}),
    )
    assert inventory.problems(doc) == []
    assert doc["format"] == "papaia.inventory/1"
    assert doc["generated_on"] == "2026-11-23"
    assert doc["sources"] == [{"module": "flow", "status": "erreichbar"}]
    assert [i["id"] for i in doc["items"]] == [
        "flow:workflow:a-draft",
        "flow:workflow:invoice-intake",
        "flow:workflow:z-old",
    ]
    assert doc["checksum"] == inventory.checksum(doc)
    canonical = json.dumps(
        {k: v for k, v in doc.items() if k != "checksum"},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert doc["checksum"] == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def test_item_matches_the_flow_entry_of_the_kit_example() -> None:
    example = json.loads((contract_dir() / "examples" / "inventory.v1.json").read_text())
    expected = next(i for i in example["items"] if i["module"] == "flow")
    facts = _facts(deputy=expected["deputy_sub"], deputy_active=True)
    got = inventory.item(facts, today=dt.date(2026, 11, 20))
    # The deputy of the workflow (ADR 0167): named and active, nothing is marked.
    assert got["flags"] == []
    # Flow names the audience by the provider id, and the newest approval is
    # the last confirmation (no separate confirmation step yet, ADR 0164).
    own = ("flags", "version", "service_accounts", "confirmed_at")
    same = {k: v for k, v in expected.items() if k not in own}
    assert {k: got[k] for k in same} == same
    assert got["confirmed_at"] == got["approved_at"]
    assert [a["name"] for a in got["service_accounts"]] == ["svc-flow-paperless"]


def test_the_inventory_carries_no_content() -> None:
    text = json.dumps(_doc(_facts()), ensure_ascii=False)
    assert SECRET_WORDING not in text
    assert "update_document@1" not in text
    assert "description" not in text


def test_owner_leaving_is_marked() -> None:
    """GV-19: a person the directory has as not active is no owner any more."""
    left = inventory.item(_facts(owner_active=False), today=TODAY)
    assert "owner_inactive" in left["flags"]
    assert left["owner_sub"] == OWNER
    for known in (True, None):
        assert (
            "owner_inactive" not in inventory.item(_facts(owner_active=known), today=TODAY)["flags"]
        )
    assert inventory.problems(_doc(_facts(owner_active=False))) == []


def test_catalog_entries_name_each_provider_once_with_the_widest_effect() -> None:
    caps = (
        "tool:mail/send_message:send",
        "tool:crm/find_customer:read",
        "tool:crm/add_note:write",
        "tool:crm/add_note:write",
        "connection:erp:write",
        "workflow:x:on_failure",
        "tool:BAD/x:read",
        "tool:crm/drop:archive",
    )
    assert inventory.catalog_entries(caps) == [
        {"catalog_id": "crm", "operations": ["add_note", "find_customer"], "effect": "write"},
        {"catalog_id": "mail", "operations": ["send_message"], "effect": "send"},
    ]


def test_writing_marks_the_missing_deputy_reading_does_not() -> None:
    reading = _facts(capabilities=("tool:paperless/get_document:read",))
    assert "deputy_missing" not in inventory.item(reading, today=TODAY)["flags"]
    by_connection = _facts(capabilities=("connection:erp:send",))
    assert "deputy_missing" in inventory.item(by_connection, today=TODAY)["flags"]


@pytest.mark.parametrize(
    ("changes", "flag", "expected"),
    [
        ({"last_used_on": TODAY - dt.timedelta(days=180)}, "unused_180d", False),
        ({"last_used_on": TODAY - dt.timedelta(days=181)}, "unused_180d", True),
        ({"last_used_on": None, "created_on": dt.date(2026, 1, 2)}, "unused_180d", True),
        (
            {"last_used_on": TODAY - dt.timedelta(days=400), "status": "draft"},
            "unused_180d",
            False,
        ),
        ({"approved_on": TODAY - dt.timedelta(days=365)}, "confirmation_due", False),
        ({"approved_on": TODAY - dt.timedelta(days=366)}, "confirmation_due", True),
        (
            {
                "approved_on": TODAY - dt.timedelta(days=366),
                "capabilities": ("tool:paperless/get_document:read",),
            },
            "confirmation_due",
            False,
        ),
    ],
)
def test_review_clock(changes: dict[str, Any], flag: str, expected: bool) -> None:
    """OPS-24-A4 (12 months) and A5 (180 days) for active workflows."""
    assert (flag in inventory.item(_facts(**changes), today=TODAY)["flags"]) is expected


def test_states_of_the_library_map_to_the_states_of_the_inventory() -> None:
    for status, state in {
        "draft": "entwurf",
        "in_review": "entwurf",
        "rejected": "entwurf",
        "approved": "freigegeben",
        "active": "aktiv",
        "archived": "stillgelegt",
    }.items():
        assert inventory.item(_facts(status=status), today=TODAY)["state"] == state
    with pytest.raises(InventoryError):
        inventory.item(_facts(status="deleted"), today=TODAY)


def test_values_that_the_schema_does_not_take_are_made_safe_or_refused() -> None:
    odd = _facts(
        data={"metadata": {"title": "  " + "x" * 300}, "spec": {"run_as": {"mode": "caller"}}},
        version="",
        approver="",
        approved_on=None,
    )
    got = inventory.item(odd, today=TODAY)
    assert len(got["title"]) == inventory.TITLE_MAX
    assert got["version"] == "draft"
    # A class that cannot be read is the highest one, never a low one.
    assert got["max_data_class"] == "professional_secret"
    assert got["service_accounts"] == []
    assert "approver_sub" not in got and "approved_at" not in got
    assert inventory.problems(_doc(odd)) == []
    with pytest.raises(InventoryError):
        inventory.item(_facts(owner="has space"), today=TODAY)
    with pytest.raises(InventoryError):
        inventory.item(_facts(workflow="a/b"), today=TODAY)


def test_service_account_is_listed_per_audience() -> None:
    got = inventory.item(_facts(), today=TODAY)
    assert got["service_accounts"] == [{"name": "svc-flow-paperless", "audience": "paperless"}]
    alone = inventory.item(_facts(capabilities=()), today=TODAY)
    assert alone["service_accounts"] == [{"name": "svc-flow-paperless", "audience": "papaia-flow"}]


@pytest.mark.parametrize(
    ("subject", "name"),
    [("/sales/team", "sales.team"), ("Buchhaltung", "buchhaltung"), ("/a b", "a-b"), ("/", None)],
)
def test_group_names(subject: str, name: str | None) -> None:
    assert inventory.group_name(subject) == name


def test_a_broken_document_is_not_served() -> None:
    bad: dict[str, Any] = inventory.item(_facts(), today=TODAY) | {"rows": []}
    with pytest.raises(InventoryError):
        inventory.document([bad], today=TODAY)


def test_operation_is_read_only_for_auditors_and_admins() -> None:
    op = next(op for op in OPERATIONS if op.name == "get_inventory")
    assert (op.method, op.path, op.action, op.writes) == ("GET", "/inventory", Action.AUDIT, False)
    now = dt.datetime(2026, 11, 23, tzinfo=dt.UTC)
    for role, allowed in (
        ("flow-auditor", True),
        ("flow-admin", True),
        ("flow-author", False),
        ("flow-reviewer", False),
        ("flow-operator", False),
        ("flow-user", False),
    ):
        who = Principal(subject="s", person_id="P-s", roles=frozenset({role}))
        assert capable(who, Action.AUDIT, now) is allowed, role


# -- over the API (FLOW_TEST_DSN) -----------------------------------------------------


def test_inventory_over_the_api(dsn: str) -> None:  # noqa: F811
    """GET /inventory: valid, the leaving owner marked, only for the auditor."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO, state="active")
            env = r.api.environment.name
            for kind, subject in ((SubjectKind.GROUP, "/sales/team"), (SubjectKind.PERSON, "P-x")):
                share = Share(kind, subject, ShareLevel.RUN, env, workflow="hello")
                await r.api.access.share(share, actor="rig")
            await r.env.pool.execute(
                "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active,"
                " source) VALUES ('P-adm', 'P-adm', 'adm', false, 'idp')"
            )
            answer = await r.http.get(PREFIX + "/inventory", headers=auth("flow-auditor"))
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            doc = answer.json()
            assert inventory.problems(doc) == []
            hello = next(i for i in doc["items"] if i["id"] == "flow:workflow:hello")
            assert hello["state"] == "aktiv"
            assert hello["owner_sub"] == "P-adm"
            assert "owner_inactive" in hello["flags"]
            assert hello["shared_with"] == {"groups": ["sales.team"], "persons": 1}
            assert hello["version"] == "1.0"
            assert hello["approver_sub"].startswith("P-")
            assert hello["confirmed_at"] == hello["approved_at"]
            assert hello["catalog_entries"] == []
            assert hello["max_data_class"] == "internal"
            assert "deputy_missing" not in hello["flags"]
            assert hello["service_accounts"] == [
                {"name": "svc-flow-demo", "audience": "papaia-flow"}
            ]
            admin = await r.http.get(PREFIX + "/inventory", headers=auth("flow-admin"))
            assert admin.status_code == 200  # noqa: PLR2004
            refused = await r.http.get(PREFIX + "/inventory", headers=auth("flow-author"))
            assert refused.status_code == 403  # noqa: PLR2004
            odd = await r.http.get(
                PREFIX + "/inventory?module=studio", headers=auth("flow-auditor")
            )
            assert odd.status_code == 400  # noqa: PLR2004

    run(body())
