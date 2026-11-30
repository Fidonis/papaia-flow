"""Recovery over the API and in flow-control (AR-30, ADR 0116).

Retry from the failed step, the failure handler round, bulk operations on
runs, the run search and the watchdog round. Steps are executed by hand
through the execution layer (claim, mark, report): checked against a
stand-in of the worker, not against live providers.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import uuid
from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from contract_support import KEY
from engine_support import dsn, overdue_waits, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract.admin import Catalog
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding
from papaia_flow_engine.retry import Outcome
from papaia_flow_services import recovery
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import trigger_filter, trigger_signal
from papaia_flow_services.failure_handler import FAILURE_SOURCE, FailureHandlers
from papaia_flow_services.watchdog import Watchdog

HEAD = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: NAME, folder: demo}
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
"""
ORDER = (
    HEAD.replace("NAME", "order")
    + """\
  on_failure: {workflow: tell-ops, channel: ops-mail}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: reserve, type: notify@1, to: {groups: [ops]}, text: "reserve ${trigger.data.item}"}
    - {id: charge, type: notify@1, to: {groups: [ops]}, text: "charge"}
    - {id: ship, type: notify@1, to: {groups: [ops]}, text: "ship"}
"""
)
PLAIN = ORDER.replace("name: order", "name: plain").replace(
    "  on_failure: {workflow: tell-ops, channel: ops-mail}\n", ""
)
TELL_OPS = (
    HEAD.replace("NAME", "tell-ops")
    + """\
  triggers:
    - {id: failed, type: workflow@1}
  steps:
    - id: tell
      type: notify@1
      to: {groups: [ops]}
      text: "run ${trigger.data.run_id} of ${trigger.data.workflow}: ${trigger.data.error_class}"
"""
)
SECRET = "IBAN-DE00-4711"  # noqa: S105 - marker of payload data, not a credential


def operator(key: str | None = None, **kw: Any) -> dict[str, str]:
    return auth("flow-operator", sub="op", key=key or str(uuid.uuid4()), **kw)


async def start(r: ApiRig, workflow: str, item: str = SECRET) -> int:
    answer = await r.http.post(
        PREFIX + "/runs",
        json={"workflow": workflow, "input": {"item": item}},
        headers=auth("flow-user", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 201, answer.text  # noqa: PLR2004
    run_id: int = answer.json()["run_id"]
    return run_id


async def step(r: ApiRig, outcome: Outcome = Outcome.OK, output: Any = None) -> Any:
    (claim,) = await r.env.layer.claim("w1", 1)
    await r.env.layer.mark(claim)
    await r.env.layer.report(claim, outcome, output)
    return claim


async def fail_at_ship(r: ApiRig, workflow: str = "order") -> int:
    run_id = await start(r, workflow)
    await step(r, output={"ref": "R-1"})
    await step(r, output={"id": "C-1"})
    await step(r, Outcome.PERMANENT, {"code": "E-STOCK", "message": f"no stock for {SECRET}"})
    assert (await r.env.layer.run(run_id)).state == "failed"
    return run_id


def handlers(r: ApiRig, default: str | None = None) -> FailureHandlers:
    return FailureHandlers(
        r.env.pool,
        r.env.layer,
        r.api.deployments,
        r.api.interpreter,
        default=default,
        public_url="https://flow.example",
    )


async def chain(r: ApiRig, action: str) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch(
        "SELECT body FROM flow_gov.chain WHERE body::jsonb->>'action' = $1 ORDER BY seq", action
    )
    return [json.loads(row["body"]) for row in rows]


def test_retry_from_the_failed_step_over_the_api(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(PLAIN)
            first = await fail_at_ship(r, "plain")
            url = f"{PREFIX}/runs/{first}/retry"
            bad = await r.http.post(url, json={"from": "middle"}, headers=operator())
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            answer = await r.http.post(url, json={"from": "failed_step"}, headers=operator("k-1"))
            assert answer.status_code == 201, answer.text  # noqa: PLR2004
            second = answer.json()["run_id"]
            assert answer.json() == {"run_id": second, "retry_of": first, "from": "failed_step"}
            # The same request again, and a second identical one with a new key.
            again = await r.http.post(url, json={"from": "failed_step"}, headers=operator("k-1"))
            assert again.json()["run_id"] == second
            other = await r.http.post(url, json={"from": "failed_step"}, headers=operator("k-2"))
            assert (other.status_code, other.json()["run_id"]) == (201, second)
            claim = await step(r, output={"sent": True})
            assert (claim.run_id, claim.step_id) == (second, "ship")
            assert claim.idempotency_key == f"{first}:ship:0"
            shown = (await r.http.get(f"{PREFIX}/runs/{second}", headers=operator())).json()
            assert (shown["state"], shown["retry_of"], shown["origin_run"]) == (
                "succeeded",
                first,
                first,
            )
            assert [(s["id"], s["attempts"]) for s in shown["steps"]] == [
                ("reserve", 0),
                ("charge", 0),
                ("ship", 1),
            ]
            kept = (await r.env.layer.run(second)).steps[:2]
            assert [s.output for s in kept] == [{"ref": "R-1"}, {"id": "C-1"}]
            # Without "from" the retry is the full restart it was before.
            full = await r.http.post(url, json={}, headers=operator())
            assert full.status_code == 201 and full.json()["run_id"] not in (first, second)  # noqa: PLR2004
            assert full.json() == {"run_id": full.json()["run_id"], "retry_of": first}

    run(body())


def test_retry_from_the_failed_step_is_refused_with_a_named_error(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(PLAIN)
            payload = {"from": "failed_step"}
            # The retention purge erased the recorded outputs.
            erased = await fail_at_ship(r, "plain")
            await r.env.layer.erase_run(erased, actor="retention", reason="GW-30")
            answer = await r.http.post(
                f"{PREFIX}/runs/{erased}/retry", json=payload, headers=operator()
            )
            assert (answer.status_code, answer.json()["code"]) == (409, "FLOW-RUN-ERASED")
            # A call that may have had its effect.
            unclear = await start(r, "plain")
            await step(r, Outcome.UNKNOWN_OUTCOME)
            await r.env.layer.resolve_review(unclear, _cancel(), "op", "stop")
            answer = await r.http.post(
                f"{PREFIX}/runs/{unclear}/retry", json=payload, headers=operator()
            )
            assert (answer.status_code, answer.json()["code"]) == (409, "FLOW-RUN-RESUME-UNSOUND")
            assert answer.json()["reason"] == "unclear_call"
            # The definition itself ends the run failed: nothing would run.
            await r.apply(
                PLAIN.replace("name: plain", "name: ends").replace(
                    '    - {id: ship, type: notify@1, to: {groups: [ops]}, text: "ship"}\n',
                    "    - {id: stop, type: end@1, outcome: failed}\n",
                )
            )
            ends = await start(r, "ends")
            await step(r)
            await step(r)
            assert (await r.env.layer.run(ends)).state == "failed"
            answer = await r.http.post(
                f"{PREFIX}/runs/{ends}/retry", json=payload, headers=operator()
            )
            assert (answer.status_code, answer.json()["code"]) == (409, "FLOW-RUN-RESUME-NOTHING")
            # A run that has not ended.
            running = await start(r, "plain")
            answer = await r.http.post(
                f"{PREFIX}/runs/{running}/retry", json=payload, headers=operator()
            )
            assert (answer.status_code, answer.json()["code"]) == (409, "FLOW-API-CONFLICT")

    run(body())


def _cancel() -> Any:
    from papaia_flow_engine.interface import ReviewDecision  # noqa: PLC0415

    return ReviewDecision.CANCEL


def test_a_failed_run_starts_its_handler_once_with_metadata_only(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(TELL_OPS)
            await r.apply(ORDER)
            failed = await fail_at_ship(r)
            rounds = handlers(r)
            assert await rounds.round() == 1
            assert await rounds.round() == 0
            (handler,) = await r.env.layer.runs(workflow="tell-ops")
            view = await r.env.layer.run(handler.run_id)
            failed_view = await r.env.layer.run(failed)
            assert view.input["source"] == FAILURE_SOURCE
            assert view.input["data"] == {
                "workflow": "order",
                "folder": "demo",
                "deployment_digest": failed_view.deployment_digest,
                "run_id": failed,
                "state": "failed",
                "failed_step": "ship",
                "error_class": "permanent",
                # "E-STOCK" is no code of the catalogue: the fixed value.
                "error_code": "other",
                "started_by": "P-u-1",
                "link": f"https://flow.example/api/v1/runs/{failed}",
                "channel": "ops-mail",
            }
            assert SECRET not in json.dumps(view.input)
            (claim,) = await r.env.layer.claim("w1", 1)
            assert claim.plan is not None
            assert claim.plan.config["text"] == f"run {failed} of order: permanent"
            assert await r.env.layer.failure_notice(failed) == {
                "outcome": "started",
                "handler": "tell-ops",
                "handler_run": handler.run_id,
            }
            (entry,) = await chain(r, "run.failure_handler")
            assert entry["object"] == str(failed)
            assert entry["detail"]["handler_run"] == handler.run_id
            # A failing handler starts no handler.
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.PERMANENT, None)
            assert (await r.env.layer.run(handler.run_id)).state == "failed"
            assert await handlers(r, default="tell-ops").round() == 0
            assert len(await r.env.layer.runs(workflow="tell-ops")) == 1
            notice = await r.env.layer.failure_notice(handler.run_id)
            assert notice is not None and notice["outcome"] == "handler_run"

    run(body())


def test_a_cancelled_run_starts_no_handler_and_a_timed_out_run_does(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(TELL_OPS)
            await r.apply(ORDER)
            cancelled = await start(r, "order")
            answer = await r.http.post(
                f"{PREFIX}/runs/{cancelled}/cancel", json={"reason": "wrong"}, headers=operator()
            )
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            assert await handlers(r).round() == 0
            assert await r.env.layer.runs(workflow="tell-ops") == []
            late = await start(r, "order")
            await r.env.layer.claim("w1", 1)
            await r.env.layer.time_out(late)
            assert await handlers(r).round() == 1
            (handler,) = await r.env.layer.runs(workflow="tell-ops")
            data = (await r.env.layer.run(handler.run_id)).input["data"]
            assert (data["run_id"], data["state"], data["error_class"]) == (
                late,
                "timed_out",
                "run_timeout",
            )

    run(body())


def test_the_installation_names_a_default_handler(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(PLAIN)
            first = await fail_at_ship(r, "plain")
            # No handler declared and none set: recorded, nothing starts.
            assert await handlers(r).round() == 0
            notice = await r.env.layer.failure_notice(first)
            assert notice is not None and notice["outcome"] == "no_handler"
            # The default is set, but its workflow is not deployed.
            second = await fail_at_ship(r, "plain")
            assert await handlers(r, default="tell-ops").round() == 0
            notice = await r.env.layer.failure_notice(second)
            assert notice == {
                "outcome": "handler_not_active",
                "handler": "tell-ops",
                "handler_run": None,
            }
            # A handler without a workflow trigger is not startable.
            await r.apply(TELL_OPS.replace("type: workflow@1", "type: manual@1"))
            third = await fail_at_ship(r, "plain")
            assert await handlers(r, default="tell-ops").round() == 0
            notice = await r.env.layer.failure_notice(third)
            assert notice is not None and notice["outcome"] == "handler_no_trigger"
            await r.apply(TELL_OPS)
            fourth = await fail_at_ship(r, "plain")
            assert await handlers(r, default="tell-ops").round() == 1
            (handler,) = await r.env.layer.runs(workflow="tell-ops")
            data = (await r.env.layer.run(handler.run_id)).input["data"]
            assert data["run_id"] == fourth and "channel" not in data

    run(body())


def test_bulk_operations_need_a_ceiling_and_decide_per_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO)
            await r.apply(
                HELLO.replace("name: hello", "name: elsewhere").replace(
                    "folder: demo", "folder: other"
                )
            )
            mine = [await r.start("hello") for _ in range(3)]
            theirs = [await r.start("elsewhere") for _ in range(2)]
            await r.env.layer.claim("w1", 10)  # every run enters its wait
            access, env = r.api.access, r.api.environment.name
            for folder in ("/demo", "/other"):
                if folder not in await access.folders():
                    await access.create_folder(folder, actor="rig")
                for owner in ("P-adm", "P-adm2"):
                    await access.bind(
                        SubjectKind.PERSON, owner, folder, FolderRole.OWNER, env, "rig"
                    )
            await access.bind(SubjectKind.PERSON, "P-op", "/demo", FolderRole.RUNNER, env, "rig")
            await access.bind(SubjectKind.PERSON, "P-op", "/other", FolderRole.VIEWER, env, "rig")

            def op(key: str | None = None) -> dict[str, str]:
                return operator(key, groups=())

            url = PREFIX + "/runs/bulk"
            cancel = {"action": "cancel", "filter": {"state": "waiting"}, "reason": "incident 7"}
            for broken in (
                cancel,  # no ceiling
                {**cancel, "max": 0},
                {**cancel, "max": 10, "filter": {}},
                {**cancel, "max": 10, "filter": {"colour": "red"}},
                {**cancel, "max": 10, "action": "erase"},
                {**cancel, "max": 10, "reason": ""},
            ):
                refused = await r.http.post(url, json=broken, headers=op())
                assert refused.json()["code"] == "FLOW-API-INVALID-REQUEST", broken
            counted = await r.http.post(
                url, json={**cancel, "max": 2, "dry_run": True}, headers=op()
            )
            assert counted.status_code == 200, counted.text  # noqa: PLR2004
            assert counted.json() == {
                "action": "cancel",
                "dry_run": True,
                "matched": 5,
                "allowed": 3,
                "max": 2,
            }
            over = await r.http.post(url, json={**cancel, "max": 2}, headers=op())
            assert (over.status_code, over.json()["code"]) == (409, "FLOW-RUN-BULK-OVER-MAX")
            assert (over.json()["matched"], over.json()["max"]) == (5, 2)
            assert len(await r.env.layer.runs(state="waiting")) == 5  # noqa: PLR2004
            done = await r.http.post(url, json={**cancel, "max": 10}, headers=op("k-1"))
            assert done.status_code == 200, done.text  # noqa: PLR2004
            answer = done.json()
            assert (answer["matched"], answer["count"]) == (5, 3)
            assert sorted(d["run_id"] for d in answer["done"]) == mine
            assert {d["state"] for d in answer["done"]} == {"cancelled"}
            assert sorted(s["run_id"] for s in answer["skipped"]) == theirs
            assert {s["reason"] for s in answer["skipped"]} == {"FLOW-ACCESS-NO-BINDING"}
            assert [v.state for v in await r.env.layer.runs(workflow="elsewhere")] == [
                "waiting",
                "waiting",
            ]
            (entry,) = await chain(r, "run.bulk")
            assert (entry["object"], entry["actor"]) == ("cancel", "P-op")
            assert entry["detail"] == {
                "count": 3,
                "skipped": 2,
                "matched": 5,
                "filters": ["state"],
            }
            audit = await r.env.layer.audit(mine[0])
            assert [(a.action, a.actor, a.reason) for a in audit] == [
                ("run.started", "P-u-1", "manual"),
                ("cancel", "P-op", "incident 7"),
            ]
            # Retry in bulk, from the start and from the failed step.
            again = {"filter": {"state": "cancelled", "workflow": "hello"}, "max": 5, "reason": "x"}
            retried = await r.http.post(url, json={**again, "action": "retry"}, headers=op())
            assert retried.json()["count"] == 3, retried.text  # noqa: PLR2004
            resumed = await r.http.post(
                url, json={**again, "action": "retry_from_failed_step"}, headers=op()
            )
            assert resumed.json()["count"] == 3, resumed.text  # noqa: PLR2004
            new = {d["new_run"] for d in retried.json()["done"] + resumed.json()["done"]}
            assert len(new) == 6 and not new & set(mine)  # noqa: PLR2004
            assert len(await chain(r, "run.bulk")) == 3  # noqa: PLR2004

    run(body())


def test_runs_are_searched_by_key_error_class_version_and_time(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(PLAIN)
            failed = await fail_at_ship(r, "plain")
            other = await start(r, "plain")

            async def ids(**query: Any) -> list[int]:
                answer = await r.http.get(PREFIX + "/runs", params=query, headers=operator())
                assert answer.status_code == 200, answer.text  # noqa: PLR2004
                return [x["run_id"] for x in answer.json()["runs"]]

            assert await ids(error_class="permanent") == [failed]
            assert await ids(error_class="timeout") == []
            digest = (await r.env.layer.run(failed)).deployment_digest
            assert await ids(digest=digest) == [other, failed]
            assert await ids(digest="sha256:" + "0" * 64) == []
            assert await ids(folder="demo", state="failed") == [failed]
            hour = dt.timedelta(hours=1)
            now = dt.datetime.now(dt.UTC)
            assert await ids(since=(now - hour).isoformat()) == [other, failed]
            assert await ids(until=(now - hour).isoformat()) == []
            assert await ids(stuck="true") == []
            resumed = (
                await r.http.post(
                    f"{PREFIX}/runs/{failed}/retry",
                    json={"from": "failed_step"},
                    headers=operator(),
                )
            ).json()["run_id"]
            assert await ids(retry_of=failed) == [resumed]
            assert await ids(key=f"resume:{failed}") == [resumed]
            listed = await r.http.get(
                PREFIX + "/runs", params={"error_class": "permanent"}, headers=operator()
            )
            (line,) = listed.json()["runs"]
            assert (line["failed_step"], line["error_class"]) == ("ship", "permanent")
            for bad in ({"since": "yesterday"}, {"stuck": "maybe"}, {"retry_of": "x"}):
                answer = await r.http.get(PREFIX + "/runs", params=bad, headers=operator())
                assert answer.json()["code"] == "FLOW-API-INVALID-REQUEST", bad

    run(body())


def test_the_watchdog_flags_runs_and_schedules_once(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn, shipped=("schedule",)) as r:
            await r.apply(HELLO)
            waiting = await r.start("hello")
            await r.env.layer.claim("w1", 1)
            watchdog = Watchdog(r.env.pool, r.env.layer)
            assert await watchdog.round() == {"stuck": 0, "schedules_late": 0}
            await overdue_waits(r.env.pool)
            assert await watchdog.round() == {"stuck": 1, "schedules_late": 0}
            assert await watchdog.round() == {"stuck": 0, "schedules_late": 0}
            (entry,) = await chain(r, "run.stuck")
            assert entry["object"] == str(waiting)
            assert entry["detail"] == {"reason": "wait_overdue", "workflow": "hello"}
            listed = await r.http.get(
                PREFIX + "/runs", params={"stuck": "true"}, headers=operator()
            )
            assert [(x["run_id"], x["stuck_reason"]) for x in listed.json()["runs"]] == [
                (waiting, "wait_overdue")
            ]
            # A schedule whose next planned time passed long ago.
            now = dt.datetime.now(dt.UTC)
            digest = (await r.env.layer.run(waiting)).deployment_digest
            for name, position in (("late", now - dt.timedelta(hours=3)), ("fine", now)):
                await r.env.pool.execute(
                    "INSERT INTO flow_providers.subscriptions (id, provider, trigger, config,"
                    " source, workflow, folder, deployment_digest, position)"
                    " VALUES ($1, 'schedule', 'cron', $2, $3, 'hello', 'demo', $4, $5)",
                    f"hello.{name}",
                    {"cron": "0 * * * *", "timezone": "UTC"},
                    f"urn:papaia:flow:hello:{name}",
                    digest,
                    position.isoformat(),
                )
            assert (await watchdog.round())["schedules_late"] == 1
            assert (await watchdog.round())["schedules_late"] == 0
            assert sorted(watchdog.late) == ["hello.late"]
            (entry,) = await chain(r, "schedule.late")
            assert entry["object"] == "hello.late"

    run(body())


PAY = (
    HEAD.replace("NAME", "pay")
    + """\
  triggers:
    - {id: start, type: manual@1}
    - id: payments
      type: demo/tick@1
      signal: {name: paid, correlation: "${trigger.data.ref}", or_start: true}
  steps:
    - id: answer
      type: wait_signal@1
      signal: paid
      correlation: "${trigger.data.ref}"
    - {id: done, type: end@1, outcome: succeeded}
"""
)


def test_a_trigger_signals_a_waiting_run_or_starts_one(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(PAY)
            dep = await r.api.deployments.active("pay")
            assert dep is not None
            subscription = "pay.payments"
            if not await r.env.pool.fetchval(
                "SELECT 1 FROM flow_providers.subscriptions WHERE id = $1", subscription
            ):
                await r.registry.bind(
                    Binding(
                        id=subscription,
                        provider="demo",
                        trigger="tick",
                        workflow="pay",
                        folder="demo",
                        deployment_digest=dep["deployment_digest"],
                        config={},
                        source="urn:demo:pay",
                    )
                )
            source = await r.env.pool.fetchval(
                "SELECT source FROM flow_providers.subscriptions WHERE id = $1", subscription
            )
            ingress = PgIngress(r.env.pool, KEY)
            mdigest = (await Catalog(r.env.pool).provider("demo"))["manifest_digest"]
            session = await ingress.open_session("demo", "i1", mdigest, ["v1alpha"])
            inst = await ingress.authenticate(session.token)
            await ingress.subscriptions(inst)
            await r.registry.assign_leases()
            (sub,) = (await ingress.subscriptions(inst)).subscriptions
            consumer = Consumer(
                r.env.pool,
                r.env.layer,
                admit=trigger_filter(r.api.interpreter),
                signal=trigger_signal(r.api.interpreter),
                identify=r.api.interpreter.subscription_identity,
            )

            async def events(*refs: tuple[str, str]) -> None:
                batch = [
                    {
                        "specversion": "1.0",
                        "id": event_id,
                        "source": source,
                        "type": "x.demo.tick.v1",
                        "data": {"ref": ref},
                    }
                    for event_id, ref in refs
                ]
                await ingress.deliver(inst, subscription, sub.epoch, batch, "p")
                assert await consumer.run_once() == len(batch)

            async def runs_of(event_id: str) -> Any:
                return await r.env.pool.fetchval(
                    "SELECT run_id FROM flow_providers.events WHERE event_id = $1", event_id
                )

            # Two events at once for one correlation, one for another: no run
            # waits yet, so the first starts one and the second finds it.
            await events(("e1", "k-1"), ("e2", "k-1"), ("e3", "k-2"))
            started = await r.env.layer.runs(workflow="pay")
            assert len(started) == 2  # noqa: PLR2004
            first = await runs_of("e1")
            assert await runs_of("e2") == first
            assert await runs_of("e3") not in (None, first)
            assert await r.env.layer.claim("w1", 5) == []  # the runs enter their wait
            assert (await r.env.layer.run(first)).wait_reason == "signal"
            # A waiting run gets the signal instead of a second run.
            await events(("e4", "k-1"))
            assert len(await r.env.layer.runs(workflow="pay")) == 2  # noqa: PLR2004
            view = await r.env.layer.run(first)
            assert view.state == "succeeded"
            assert view.steps[0].output["id"] == "e4"
            # That run has ended: the next event of the correlation starts a new one.
            await events(("e5", "k-1"))
            assert len(await r.env.layer.runs(workflow="pay")) == 3  # noqa: PLR2004
            # The search finds both runs of the correlation, newest first.
            found = [x.run_id for x in await r.env.layer.runs(key="k-1")]
            assert found == [await runs_of("e5"), first]

    run(body())


def test_a_retry_counts_against_the_quotas_of_run_starts(dsn: str) -> None:  # noqa: F811, PLR0915
    """Review finding 6: a retry in bulk and a retry from the failed step
    start runs; a quota that refuses a start refuses them too."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(HELLO)
            runs = [await r.start("hello") for _ in range(3)]
            await r.env.layer.claim("w1", 10)
            for run_id in runs:
                await r.env.layer.cancel(run_id, actor="P-op", reason="incident")
            quota = await r.http.post(
                PREFIX + "/quotas",
                json={"scope": "workflow:hello", "runs_per_hour": 4},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert quota.status_code == 200, quota.text  # noqa: PLR2004
            url = PREFIX + "/runs/bulk"
            again = {"filter": {"state": "cancelled", "workflow": "hello"}, "max": 5, "reason": "x"}
            # Three started, the quota is four: one retry fits. Asking for
            # the same retry again finds its run and needs no room.
            control = r.api.control
            assert isinstance(control, LocalControl)
            one = dataclasses.replace(
                recovery.retry_start(await r.env.layer.run(runs[0]), "P-op"),
                start_key="retry:0123456789abcdef:1",
            )
            fourth = await control.start_run(one)
            assert await control.start_run(one) == fourth
            assert len(await r.env.layer.runs(workflow="hello")) == 4  # noqa: PLR2004
            retried = await r.http.post(url, json={**again, "action": "retry"}, headers=operator())
            assert retried.status_code == 200, retried.text  # noqa: PLR2004
            answer = retried.json()
            assert answer["count"] == 0, answer
            assert [s["reason"] for s in answer["skipped"]] == ["FLOW-QUOTA-RUNS-EXCEEDED"] * 3
            assert all(1 <= s["retry_after"] <= 3600 for s in answer["skipped"])  # noqa: PLR2004
            assert len(await r.env.layer.runs(workflow="hello")) == 4  # noqa: PLR2004
            resumed = await r.http.post(
                url, json={**again, "action": "retry_from_failed_step"}, headers=operator()
            )
            assert resumed.json()["count"] == 0, resumed.text
            assert {s["reason"] for s in resumed.json()["skipped"]} == {"FLOW-QUOTA-RUNS-EXCEEDED"}
            single = await r.http.post(
                f"{PREFIX}/runs/{runs[0]}/retry", json={"from": "failed_step"}, headers=operator()
            )
            assert (single.status_code, single.json()["code"]) == (429, "FLOW-QUOTA-RUNS-EXCEEDED")
            assert "retry-after" in single.headers
            assert len(await r.env.layer.runs(workflow="hello")) == 4  # noqa: PLR2004
            # With room the run is continued; asking again finds it, quota or not.
            wider = await r.http.post(
                PREFIX + "/quotas",
                json={"scope": "workflow:hello", "runs_per_hour": 5},
                headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
            )
            assert wider.status_code == 200, wider.text  # noqa: PLR2004
            single = await r.http.post(
                f"{PREFIX}/runs/{runs[0]}/retry", json={"from": "failed_step"}, headers=operator()
            )
            assert single.status_code == 201, single.text  # noqa: PLR2004
            repeated = await r.http.post(
                f"{PREFIX}/runs/{runs[0]}/retry", json={"from": "failed_step"}, headers=operator()
            )
            assert repeated.status_code == 201, repeated.text  # noqa: PLR2004
            assert repeated.json()["run_id"] == single.json()["run_id"]
            assert len(await r.env.layer.runs(workflow="hello")) == 5  # noqa: PLR2004

    run(body())
