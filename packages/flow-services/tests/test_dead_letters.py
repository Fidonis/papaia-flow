"""``GET /dead-letters``: one read-only view over what the parts keep
apart (ADR 0119).

Needs ``FLOW_TEST_DSN`` (``make test-db``). The entries are made the way
their parts make them or, where that needs a provider, by their rows.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_contract.metrics import Registry
from papaia_flow_engine.retry import Outcome
from papaia_flow_services.api import OPERATIONS, PREFIX
from papaia_flow_services.ops_metrics import ControlMetrics

FAILING = (
    HELLO.replace("name: hello", "name: broken")
    .replace("    - id: pause\n      type: wait@1\n      duration: 1h\n", "")
    .replace("outcome: succeeded", "outcome: failed")
)
ASKING = HELLO.replace("name: hello", "name: asking").replace(
    "    - id: pause\n      type: wait@1\n      duration: 1h\n",
    "    - {id: tell, type: notify@1, to: {groups: [ops]}, text: hi}\n",
)
OLD = dt.datetime(2026, 11, 1, 8, 0, tzinfo=dt.UTC)


async def _start(r: ApiRig, workflow: str) -> int:
    return await r.start(workflow)


async def _fill(r: ApiRig) -> dict[str, Any]:
    """One entry of every kind."""
    pool = r.env.pool
    await r.apply(FAILING)
    await r.apply(ASKING)
    dep = await r.apply(HELLO)
    failed = await _start(r, "broken")
    assert await r.env.layer.claim("w1", 5) == []
    assert (await r.env.layer.run(failed)).state == "failed"
    # A step whose outcome nobody knows sends its run to review.
    review = await _start(r, "asking")
    (claim,) = await r.env.layer.claim("w1", 5)
    await r.env.layer.mark(claim)
    await r.env.layer.report(claim, Outcome.UNKNOWN_OUTCOME, {"class": "unknown_outcome"})
    assert (await r.env.layer.run(review)).state == "needs_review"
    # An event the overflow rule dropped.
    seq = await r.event(dep["deployment_digest"])
    await pool.execute(
        "UPDATE flow_providers.events SET consumed = true, dropped = true WHERE seq = $1", seq
    )
    # A delivery of a notification that failed for good.
    notification = await pool.fetchval(
        "INSERT INTO flow_api.notifications (dedup_key, kind, run_id, step, workflow, folder,"
        " data_class, urgency, recipients, created_at)"
        " VALUES ('k', 'step', $1, 'tell', 'asking', 'demo', 'internal', 'info', 1, $2)"
        " RETURNING id",
        review,
        OLD,
    )
    delivery = await pool.fetchval(
        "INSERT INTO flow_api.notification_deliveries (notification_id, person_id, channel, mode,"
        " state, not_before, error, created_at, updated_at)"
        " VALUES ($1, 'P-anna', 'mail', 'full', 'failed', $2, 'permanent', $2, $2) RETURNING id",
        notification,
        OLD,
    )
    # An event of an add-on link that reached no subscription.
    link_event = await pool.fetchval(
        "INSERT INTO flow_api.link_events (addon, event, reason, body, received_at)"
        " VALUES ('archive', 'document_added', 'no_subscription', '{}', $1) RETURNING id",
        OLD,
    )
    return {
        "run": str(failed),
        "review": str(review),
        "event": str(seq),
        "notification": str(delivery),
        "link_event": f"archive/{link_event}",
    }


def test_one_list_names_every_kind_with_reason_age_and_its_operation(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            made = await _fill(r)
            answer = await r.http.get(
                PREFIX + "/dead-letters", headers=auth("flow-admin", "flow-operator", sub="adm")
            )
            assert answer.status_code == 200, answer.text
            listed = answer.json()
            by_kind = {e["kind"]: e for e in listed["dead_letters"]}
            assert {k: e["id"] for k, e in by_kind.items()} == made
            assert listed["counts"] == dict.fromkeys(made, 1)
            reasons = {k: e["reason"] for k, e in by_kind.items()}
            assert reasons == {
                "run": "ended_failed",
                "review": "unknown_outcome",
                "event": "dropped_overflow",
                "notification": "permanent",
                "link_event": "no_subscription",
            }
            assert by_kind["notification"]["age_s"] > 86400
            assert by_kind["notification"]["since"] == OLD.isoformat()
            # Every entry names an operation the API has, with its path.
            known = {(op.name, op.method, op.path) for op in OPERATIONS}
            for kind, item in by_kind.items():
                redrive = item["redrive"]
                template = next(p for n, _, p in known if n == redrive["operation"])
                parts, shape = redrive["path"].split("/"), template.split("/")
                assert len(parts) == len(shape), kind
                assert all(a == b or b.startswith("{") for a, b in zip(parts, shape, strict=True))
                assert (redrive["operation"], "POST", template) in known
            # Nothing of a message, of a person or of foreign content is listed.
            assert "P-anna" not in answer.text
            assert "body" not in by_kind["link_event"]
            only = await r.http.get(
                PREFIX + "/dead-letters?kind=run&limit=1",
                headers=auth("flow-admin", "flow-operator", sub="adm"),
            )
            assert [e["kind"] for e in only.json()["dead_letters"]] == ["run"]
            bad = await r.http.get(
                PREFIX + "/dead-letters?kind=letters",
                headers=auth("flow-admin", "flow-operator", sub="adm"),
            )
            assert (bad.status_code, bad.json()["code"]) == (400, "FLOW-API-INVALID-REQUEST")
            # The view writes nothing: the entries are what they were.
            again = await r.http.get(
                PREFIX + "/dead-letters", headers=auth("flow-admin", "flow-operator", sub="adm")
            )
            assert {e["id"] for e in again.json()["dead_letters"]} == set(made.values())

    run(body())


def test_only_who_may_drive_an_entry_again_sees_it_and_the_metric_counts_all(
    dsn: str,  # noqa: F811
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _fill(r)
            # A user may retry own runs only; none of these is hers.
            plain = await r.http.get(PREFIX + "/dead-letters", headers=auth("flow-user", sub="zoe"))
            assert (plain.status_code, plain.json()["dead_letters"]) == (200, [])
            # An operator without the right to register providers sees no link event.
            operator = await r.http.get(
                PREFIX + "/dead-letters", headers=auth("flow-operator", sub="op")
            )
            assert operator.status_code == 200, operator.text
            kinds = {e["kind"] for e in operator.json()["dead_letters"]}
            assert "link_event" not in kinds
            assert "run" in kinds
            registry = Registry()
            ControlMetrics(r.env.pool, registry)
            exposed = await registry.render()
            for kind in ("run", "review", "event", "notification", "link_event"):
                assert f'flow_dead_letters{{kind="{kind}"}} 1' in exposed

    run(body())
