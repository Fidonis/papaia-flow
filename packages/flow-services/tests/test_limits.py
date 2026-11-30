"""Rate limits of the API and quotas of run starts (ADR 0117)."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract_core.metrics import Registry
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.api_service import _refusals
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.limits import ApiLimits, Rate, limits_from, quota_refusals
from papaia_flow_services.observability import Telemetry


def test_limits_come_from_the_settings_of_the_installation() -> None:
    assert limits_from({}, None) is None
    limits = limits_from(
        {
            "FLOW_API_RATE_PER_S": "5",
            "FLOW_API_RATE_BURST": "20",
            "FLOW_API_RATE_ROLES": "flow-admin=50:200, flow-operator=10:40",
        },
        None,
    )
    assert limits is not None
    assert limits.default == Rate(5.0, 20)
    assert limits.roles == {"flow-admin": Rate(50.0, 200), "flow-operator": Rate(10.0, 40)}
    # The most generous rate among the roles of the caller applies.
    assert limits.rate_for(frozenset({"flow-user", "flow-admin"})) == Rate(50.0, 200)
    assert limits.rate_for(frozenset({"flow-user"})) == Rate(5.0, 20)
    for bad in ("0", "x"):
        with pytest.raises(ValueError, match="FLOW_API_RATE"):
            limits_from({"FLOW_API_RATE_PER_S": bad}, None)
    with pytest.raises(ValueError, match="FLOW_API_RATE_ROLES"):
        limits_from({"FLOW_API_RATE_PER_S": "1", "FLOW_API_RATE_ROLES": "flow-admin"}, None)


def test_the_refusal_counter_of_flow_api_counts_every_operation() -> None:
    # The process entry registers the counter at start; a refused label stops it.
    telemetry = Telemetry("flow-api", Registry())
    count = _refusals(telemetry)
    names = sorted({op.name for op in OPERATIONS})
    for name in names:
        count(name)
    text = asyncio.run(telemetry.registry.render())
    for name in names:
        assert f'flow_api_rate_limited_total{{operation="{name}"}} 1' in text


def test_the_call_after_the_burst_gets_429_with_retry_after(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            refused: list[str] = []
            r.api.limits = ApiLimits(
                r.env.pool,
                Rate(per_s=0.01, burst=3),
                {"flow-admin": Rate(100.0, 100)},
                on_refusal=refused.append,
            )
            user = auth("flow-user")
            for _ in range(3):
                assert (await r.http.get(PREFIX + "/workflows", headers=user)).status_code == 200
            over = await r.http.get(PREFIX + "/workflows", headers=user)
            assert (over.status_code, over.json()["code"]) == (429, "FLOW-API-RATE-LIMITED")
            assert int(over.headers["retry-after"]) >= 1
            assert over.json()["retry_after"] == int(over.headers["retry-after"])
            assert refused == ["list_workflows"]
            # The limit is per person and per service identity.
            other = await r.http.get(PREFIX + "/workflows", headers=auth("flow-user", sub="u-2"))
            service = await r.http.get(
                PREFIX + "/workflows", headers=auth("flow-user", sub="svc", person="")
            )
            assert (other.status_code, service.status_code) == (200, 200)
            buckets = await r.env.rows("SELECT subject FROM flow_api.rate_buckets ORDER BY 1")
            assert [b["subject"] for b in buckets] == [
                "person:P-u-1",
                "person:P-u-2",
                "service:svc",
            ]
            # The tool endpoint goes through the same gate.
            tool = await r.http.post(
                "/mcp/use",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "list_tasks", "arguments": {}},
                },
                headers=user,
            )
            result = tool.json()["result"]
            assert result["isError"] is True
            assert result["structuredContent"]["code"] == "FLOW-API-RATE-LIMITED"
            # Decisions on approvals and kill switches are never limited.
            decision = await r.http.post(
                PREFIX + "/approvals/1/decision",
                json={"outcome": "approve", "parameter_hash": "x"},
                headers=auth(
                    "flow-user", key="d-1", scope="flow:approval.decide", azp="flow-console"
                ),
            )
            assert decision.status_code != 429
            await r.api.access.pool.execute("DELETE FROM flow_api.rate_buckets")
            r.api.limits = ApiLimits(r.env.pool, Rate(per_s=0.01, burst=1))
            operator = auth("flow-operator", sub="op")
            assert (await r.http.get(PREFIX + "/workflows", headers=operator)).status_code == 200
            assert (await r.http.get(PREFIX + "/workflows", headers=operator)).status_code == 429
            switch = await r.http.post(
                PREFIX + "/switches",
                json={"scope": "workflow:hello", "on": True, "reason": "test"},
                headers=auth("flow-operator", sub="op", key="s-1"),
            )
            # Not limited: the answer is about the switch (no such workflow here).
            assert (switch.status_code, switch.json()["code"]) == (404, "FLOW-API-NOT-FOUND")

    run(body())


def test_a_role_may_have_a_wider_limit(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            r.api.limits = ApiLimits(
                r.env.pool, Rate(per_s=0.01, burst=1), {"flow-admin": Rate(100.0, 100)}
            )
            admin = auth("flow-admin", sub="adm")
            for _ in range(5):
                assert (await r.http.get(PREFIX + "/workflows", headers=admin)).status_code == 200

    run(body())


async def _start(r: ApiRig, workflow: str = "hello", **who: Any) -> Any:
    return await r.http.post(
        PREFIX + "/runs",
        json={"workflow": workflow},
        headers=auth("flow-user", key=str(uuid.uuid4()), **who),
    )


async def _quota(r: ApiRig, **body: Any) -> Any:
    return await r.http.post(
        PREFIX + "/quotas", json=body, headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4()))
    )


def test_a_quota_of_started_runs_refuses_the_next_start(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            set_ = await _quota(r, scope="workflow:hello", runs_per_hour=2)
            assert set_.status_code == 200, set_.text
            assert (await _start(r)).status_code == 201
            assert (await _start(r, sub="u-2")).status_code == 201
            over = await _start(r, sub="u-3")
            assert (over.status_code, over.json()["code"]) == (429, "FLOW-QUOTA-RUNS-EXCEEDED")
            assert 1 <= int(over.headers["retry-after"]) <= 3600
            assert len(await r.env.layer.runs()) == 2
            listed = await r.http.get(PREFIX + "/quotas", headers=auth("flow-admin", sub="adm"))
            (quota,) = listed.json()["quotas"]
            assert (quota["scope"], quota["runs_per_hour"]) == ("workflow:hello", 2)
            # Without limits the quota is removed.
            assert (await _quota(r, scope="workflow:hello")).status_code == 200
            assert (await _start(r, sub="u-3")).status_code == 201
            day = await _quota(r, scope="folder:/demo", runs_per_day=3)
            assert day.status_code == 200, day.text
            full = await _start(r, sub="u-4")
            assert (full.status_code, full.json()["code"]) == (429, "FLOW-QUOTA-RUNS-EXCEEDED")
            for bad in (
                {"scope": "hello", "runs_per_hour": 1},
                {"scope": "workflow:hello", "runs_per_hour": 0},
                {"scope": "workflow:hello", "runs_per_week": 1},
            ):
                assert (await _quota(r, **bad)).status_code == 400, bad
            assert (await _quota(r, scope="workflow:nope", runs_per_day=1)).status_code == 404
            user = await r.http.post(
                PREFIX + "/quotas",
                json={"scope": "workflow:hello", "runs_per_hour": 9},
                headers=auth("flow-user", key="q-u"),
            )
            assert user.status_code == 403
            chained = await r.env.val(
                "SELECT count(*) FROM flow_gov.chain WHERE body::jsonb ->> 'action' = 'quota.set'"
            )
            assert chained >= 3

    run(body())


def test_a_starter_has_a_limit_of_concurrent_runs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            registry = Registry()
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.quotas.on_refusal = quota_refusals(registry)
            await r.apply()
            await r.apply(HELLO.replace("name: hello", "name: other"))
            assert (await _quota(r, scope="folder:/", concurrent_per_starter=1)).status_code == 200
            first = await _start(r)
            assert first.status_code == 201
            second = await _start(r, "other")
            assert (second.status_code, second.json()["code"]) == (
                429,
                "FLOW-QUOTA-CONCURRENT-EXCEEDED",
            )
            assert "retry-after" in second.headers
            rendered = await registry.render()
            assert 'flow_quota_refused_total{code="FLOW-QUOTA-CONCURRENT-EXCEEDED"} 1' in rendered
            assert (await _start(r, sub="u-2")).status_code == 201
            cancelled = await r.http.post(
                f"{PREFIX}/runs/{first.json()['run_id']}/cancel",
                json={"reason": "make room"},
                headers=auth("flow-operator", key="c-1"),
            )
            assert cancelled.status_code == 200
            assert (await _start(r, "other")).status_code == 201

    run(body())
