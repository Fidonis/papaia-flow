"""The standard operations ``describe_access`` and ``check_access`` answer in
the exact form of the kit's conformance contract (V-05), without a database:
the rights per workflow come from a stand-in for the access rules."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest

from papaia_flow_services import mcp_tools
from papaia_flow_services.problems import ApiError

ROWS = [
    {"id": "alpha", "rights": ["read", "start"]},
    {"id": "beta", "rights": ["read"]},
    {"id": "gamma", "rights": ["read", "start"]},
]


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    held = [dict(row) for row in ROWS]

    async def access(_api: Any, _who: Any) -> list[dict[str, Any]]:
        return held

    monkeypatch.setattr(mcp_tools, "_workflow_access", access)
    return held


def _describe() -> Any:
    return asyncio.run(mcp_tools.describe_access(None, None, {}))  # type: ignore[arg-type]


def _check(resources: Any, right: Any) -> Any:
    args = {"resources": resources, "right": right}
    return asyncio.run(mcp_tools.check_access(None, None, args))  # type: ignore[arg-type]


def test_describe_access_groups_workflows_by_their_rights(rows: list[dict[str, Any]]) -> None:
    answer = _describe()
    assert set(answer) == {"scopes", "as_of"}
    as_of = datetime.fromisoformat(answer["as_of"])
    assert as_of.utcoffset() == timedelta(0)
    assert answer["scopes"] == [
        {"resource_type": "workflow", "ids_or_pattern": ["beta"], "rights": ["read"]},
        {
            "resource_type": "workflow",
            "ids_or_pattern": ["alpha", "gamma"],
            "rights": ["read", "write"],
        },
    ]
    for scope in answer["scopes"]:
        assert set(scope) == {"resource_type", "ids_or_pattern", "rights"}
        assert len(set(scope["rights"])) == len(scope["rights"])
        assert set(scope["rights"]) <= {"read", "write", "delete"}


def test_describe_access_without_workflows_has_no_scope(rows: list[dict[str, Any]]) -> None:
    rows.clear()
    answer = _describe()
    assert set(answer) == {"scopes", "as_of"}
    assert answer["scopes"] == []


def test_describe_access_stays_bounded_and_in_contract(rows: list[dict[str, Any]]) -> None:
    rows[:] = [{"id": f"w{i:04}", "rights": ["read"]} for i in range(mcp_tools.ACCESS_MAX + 5)]
    answer = _describe()
    assert set(answer) == {"scopes", "as_of"}
    (scope,) = answer["scopes"]
    assert len(scope["ids_or_pattern"]) == mcp_tools.ACCESS_MAX


def test_check_access_answers_each_resource_in_the_asked_order(
    rows: list[dict[str, Any]],
) -> None:
    asked = [
        {"type": "workflow", "id": "beta"},
        {"type": "workflow", "id": "alpha"},
        {"type": "workflow", "id": "missing"},
        {"type": "note", "id": "alpha"},
        {"type": "workflow", "id": "beta"},
    ]
    answer = _check(asked, "write")
    assert answer == {
        "results": [
            {"type": "workflow", "id": "beta", "allowed": False},
            {"type": "workflow", "id": "alpha", "allowed": True},
            {"type": "workflow", "id": "missing", "allowed": False},
            {"type": "note", "id": "alpha", "allowed": False},
            {"type": "workflow", "id": "beta", "allowed": False},
        ]
    }
    for result in answer["results"]:
        assert set(result) == {"type", "id", "allowed"}
        assert isinstance(result["allowed"], bool)
    assert [r["allowed"] for r in _check(asked, "read")["results"]] == [
        True,
        True,
        False,
        False,
        True,
    ]
    assert not any(r["allowed"] for r in _check(asked, "delete")["results"])


def test_check_access_takes_up_to_one_hundred_resources(rows: list[dict[str, Any]]) -> None:
    hundred = [{"type": "workflow", "id": f"w{i}"} for i in range(mcp_tools.CHECK_MAX)]
    assert len(_check(hundred, "read")["results"]) == mcp_tools.CHECK_MAX
    with pytest.raises(ApiError):
        _check([*hundred, {"type": "workflow", "id": "one-more"}], "read")


@pytest.mark.parametrize(
    ("resources", "right"),
    [
        ([], "read"),
        (None, "read"),
        (["alpha"], "read"),
        ([{"type": "workflow"}], "read"),
        ([{"type": "workflow", "id": "alpha", "title": "x"}], "read"),
        ([{"type": "workflow", "id": ""}], "read"),
        ([{"type": "workflow", "id": 7}], "read"),
        ([{"type": "workflow", "id": "alpha"}], "start"),
        ([{"type": "workflow", "id": "alpha"}], None),
    ],
)
def test_check_access_refuses_arguments_outside_the_contract(
    rows: list[dict[str, Any]], resources: Any, right: Any
) -> None:
    with pytest.raises(ApiError):
        _check(resources, right)
