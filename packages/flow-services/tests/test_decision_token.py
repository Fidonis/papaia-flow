"""A token with the decision scope decides and does nothing else (SE-48 b, FLO-09).

The console asks the identity provider for ``flow:approval.decide`` for one
decision only (ADR 0147, decisions); the API accepts such a token on the
deciding operations alone, before any store is asked, so these tests need no
database: a store that is touched fails the test.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any, cast

import httpx
import pytest
from api_support import auth, verifier
from starlette.applications import Starlette

from papaia_flow_services.api import DECISION_OPS, OPERATIONS, PREFIX, FlowApi, Op

DECIDE = "openid aud-flow flow:approval.decide"
OTHER_OPS = [op for op in OPERATIONS if op.name not in DECISION_OPS]


class Untouched:
    """A store the request must not reach."""

    pool = None

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"the store was asked for {name}")


def api() -> FlowApi:
    untouched = cast(Any, Untouched())
    return FlowApi(
        layer=untouched,
        interpreter=untouched,
        catalog=untouched,
        deployments=untouched,
        idempotency=untouched,
        verifier=verifier(),
        access=untouched,
        control=untouched,
        stack=False,
    )


def _path(op: Op) -> str:
    return PREFIX + re.sub(r"\{[^}]+\}", "x1", op.path)


async def _call(op: Op, headers: dict[str, str]) -> httpx.Response:
    app = Starlette(routes=api().routes())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://flow.example.test"
    ) as http:
        body: dict[str, Any] | None = (
            {} if op.method in ("POST", "PUT", "PATCH", "DELETE") else None
        )
        return await http.request(op.method, _path(op), json=body, headers=headers)


def test_the_deciding_operations_are_the_three_decisions() -> None:
    assert frozenset({"decide_approval", "decide_task", "submit_task_form"}) == DECISION_OPS
    assert {op.name for op in OPERATIONS} >= DECISION_OPS


@pytest.mark.parametrize("op", OTHER_OPS, ids=[op.name for op in OTHER_OPS])
def test_a_decision_token_is_refused_on_every_other_route(op: Op) -> None:
    headers = auth("flow-admin", "flow-user", key="k-1", scope=DECIDE, azp="flow-console")
    answer = asyncio.run(_call(op, headers))
    assert answer.status_code == 403, answer.text  # noqa: PLR2004
    body = answer.json()
    # The routes of the personal area carry Flow's code as module_code (contract v2).
    assert body.get("module_code", body["code"]) == "FLOW-APPROVAL-SCOPE-DECISION-ONLY"


def test_the_refusal_names_the_way_in_plain_words() -> None:
    op = next(op for op in OPERATIONS if op.name == "my_tasks")
    headers = auth("flow-user", scope=DECIDE) | {"accept-language": "de"}
    body = asyncio.run(_call(op, headers)).json()
    assert body["title"] == "Dieses Token gilt nur für eine Entscheidung."
    assert "flow:approval.decide" in body["cause"]
