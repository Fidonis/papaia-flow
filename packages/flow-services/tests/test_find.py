"""``find_workflows`` v2: the shared find contract with Studio's ``find_apps``
(roadmap item 13, ADR 0070, KM-11)."""

from __future__ import annotations

import json

import pytest

from papaia_flow_services.find import FIND_MAX, FORMAT, FindError, describe, rank

PURCHASE = {
    "metadata": {
        "name": "purchase-approval",
        "folder": "purchasing",
        "title": "Purchase approval",
        "description": "Approve purchase requests above the limit",
        "labels": {"area": "procurement"},
    },
    "spec": {
        "data_class": "internal",
        "run_as": {"mode": "caller"},
        "triggers": [
            {"id": "form", "type": "form@1", "input_schema": {"type": "object"}},
            {"id": "chat", "type": "mcp@1", "input_schema": {"type": "object", "x": 1}},
        ],
        "steps": [
            {
                "id": "outer",
                "type": "try@1",
                "steps": [{"id": "ok", "type": "approval@1"}],
            }
        ],
    },
}
REPORT = {
    "metadata": {"name": "weekly-report", "folder": "sales"},
    "spec": {
        "data_class": "internal",
        "run_as": {"mode": "service", "identity": "svc-flow-sa"},
        "triggers": [{"id": "tick", "type": "schedule@1"}],
        "steps": [{"id": "done", "type": "end@1"}],
    },
}


def test_describe_carries_the_km11_labels() -> None:
    item = describe(PURCHASE, may_start=True)
    assert item == {
        "name": "purchase-approval",
        "title": "Purchase approval",
        "purpose": "Approve purchase requests above the limit",
        "team": "purchasing",
        "labels": {"area": "procurement"},
        "link": None,
        "invocation": ["form", "mcp"],
        "asynchronous": True,
        "approval_step": True,
        "input_schema": {"type": "object", "x": 1},
        "may_start": True,
    }
    plain = describe(REPORT, may_start=False)
    assert plain["approval_step"] is False
    assert plain["invocation"] == ["schedule"]
    assert plain["input_schema"] is None
    assert plain["purpose"] is None
    assert plain["title"] is None


def test_rank_orders_by_score_and_drops_misses() -> None:
    items = [describe(PURCHASE, may_start=True), describe(REPORT, may_start=True)]
    found = rank(items, "approve purchases", 10)
    assert [i["name"] for i in found] == ["purchase-approval"]
    assert found[0]["score"] == 1.0
    half = rank(items, "purchase holidays", 10)
    assert half[0]["score"] == 0.5
    weekly = rank(items, "Weekly   REPORT", 10)
    assert [i["name"] for i in weekly] == ["weekly-report"]
    assert rank(items, "nothing matches here", 10) == []


def test_rank_matches_labels_and_cuts_to_the_limit() -> None:
    items = [describe(PURCHASE, may_start=True), describe(REPORT, may_start=True)]
    assert [i["name"] for i in rank(items, "procurement", 10)] == ["purchase-approval"]
    both = [describe(PURCHASE, may_start=True)] * 3
    assert len(rank(both, "purchase", 2)) == 2  # noqa: PLR2004


@pytest.mark.parametrize(
    ("purpose", "limit"), [("ab", 10), ("x" * 501, 10), ("valid purpose", 0), ("valid", 26)]
)
def test_bounds_are_those_of_find_apps(purpose: str, limit: int) -> None:
    with pytest.raises(FindError):
        rank([], purpose, limit)


def test_shape_has_no_internal_fields() -> None:
    found = rank([describe(PURCHASE, may_start=False)], "purchase", FIND_MAX)
    text = json.dumps(found)
    for internal in ("digest", "created_by", "identity", "deployment"):
        assert internal not in text
    assert FORMAT == "papaia.find/1"
