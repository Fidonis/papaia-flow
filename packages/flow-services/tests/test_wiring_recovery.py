"""A retry is a start: bulk retry, bulk resume and the retry from the
failed step count against the quotas of ADR 0117 (ADR 0118). Needs
``FLOW_TEST_DSN``."""

from __future__ import annotations

import uuid
from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import PREFIX

QUOTA = "FLOW-QUOTA-RUNS-EXCEEDED"


async def _post(r: ApiRig, path: str, body: dict[str, Any]) -> Any:
    """Quotas are set by the administrator, runs handled by the operator."""
    role, sub = ("flow-admin", "adm") if path == "/quotas" else ("flow-operator", "op")
    return await r.http.post(
        PREFIX + path, json=body, headers=auth(role, sub=sub, key=str(uuid.uuid4()))
    )


def test_bulk_retry_and_resume_stop_at_the_quota_of_the_workflow(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO)
            runs = [await r.start("hello") for _ in range(3)]
            await r.env.layer.claim("w1", 10)
            same = {"filter": {"workflow": "hello", "state": "cancelled"}, "max": 10}
            cancelled = await _post(
                r,
                "/runs/bulk",
                {"action": "cancel", "filter": {"state": "waiting"}, "max": 10, "reason": "stop"},
            )
            assert cancelled.json()["count"] == 3, cancelled.text
            quota = await _post(r, "/quotas", {"scope": "workflow:hello", "runs_per_hour": 4})
            assert quota.status_code == 200, quota.text
            # Three runs were started this hour: one more fits, in bulk too.
            retried = await _post(r, "/runs/bulk", {**same, "action": "retry", "reason": "again"})
            answer = retried.json()
            assert retried.status_code == 200, retried.text
            assert (answer["count"], len(answer["skipped"])) == (1, 2), answer["skipped"]
            assert {s["reason"] for s in answer["skipped"]} == {QUOTA}
            # Continuing at the failed step starts a run as well.
            resumed = await _post(
                r, "/runs/bulk", {**same, "action": "retry_from_failed_step", "reason": "again"}
            )
            assert resumed.json()["count"] == 0, resumed.text
            assert {s["reason"] for s in resumed.json()["skipped"]} == {QUOTA}
            single = await _post(r, f"/runs/{runs[0]}/retry", {"from": "failed_step"})
            assert (single.status_code, single.json()["code"]) == (429, QUOTA), single.text
            assert int(single.headers["retry-after"]) >= 1
            # Cancelling is never a start.
            await r.env.layer.claim("w1", 10)
            stopped = await _post(
                r,
                "/runs/bulk",
                {"action": "cancel", "filter": {"state": "waiting"}, "max": 10, "reason": "stop"},
            )
            assert stopped.json()["count"] == 1, stopped.text
            # Without the quota every run is taken as before.
            assert (await _post(r, "/quotas", {"scope": "workflow:hello"})).status_code == 200
            free = await _post(
                r, "/runs/bulk", {**same, "action": "retry_from_failed_step", "reason": "again"}
            )
            assert free.json()["count"] == 4, free.text

    run(body())
