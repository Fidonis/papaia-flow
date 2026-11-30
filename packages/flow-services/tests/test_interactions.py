"""Where the areas of ADR 0113 to 0117 meet: a retry from the failed step
with settings, notifications and signals, the failure handler inside the
control round, bundles with persons, erasure of what the limits keep.

Steps are executed by hand through the execution layer (claim, mark,
report): checked against a stand-in of the worker, not against live
providers.
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, event_identity, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import PSEUDONYMS, rig
from test_bundles import chain as chain_of
from test_bundles import get, installation, post
from test_notifications import (
    DONE,
    Clock,
    Smtp,
    _deliver,
    _in_force,
    _setup,
    _tell,
    evaluator,  # noqa: F401 - fixture
    person,
)
from test_recovery_api import (
    HEAD,
    ORDER,
    TELL_OPS,
    chain,
    fail_at_ship,
    handlers,
    operator,
    start,
    step,
)

from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.consumer import Consumer
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release import bundle as bundle_format
from papaia_flow_services import erasure, limits, recovery
from papaia_flow_services.api import PREFIX
from papaia_flow_services.control import ControlLoops
from papaia_flow_services.failure_handler import bound as failure_bound
from papaia_flow_services.limits import ApiLimits, Rate
from papaia_flow_services.notifications import Notifications
from papaia_flow_services.oidc import Principal
from papaia_flow_services.subject_rights import SubjectRights
from papaia_flow_services.watchdog import Watchdog

STEP_B = '    - {id: b, type: notify@1, to: {groups: [ops]}, text: "b ${settings.limit}"}\n'
PRICED = (
    HEAD.replace("NAME", "priced")
    + """\
  settings:
    limit: {type: integer, default: 1000}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: a, type: notify@1, to: {groups: [ops]}, text: "a ${settings.limit}"}
"""
    + STEP_B
)


async def set_limit(r: ApiRig, workflow: str, value: int) -> None:
    """A new version of the settings of ``workflow``, proposed and approved."""
    url = f"{PREFIX}/workflows/{workflow}/settings"
    proposed = await r.http.put(
        url,
        json={"values": {"limit": value}},
        headers=auth("flow-author", sub="aut", key=str(uuid.uuid4())),
    )
    assert proposed.status_code == 201, proposed.text  # noqa: PLR2004
    decided = await r.http.post(
        f"{url}/versions/{proposed.json()['version']}/decision",
        json={"decision": "approve", "reason": "new limit"},
        headers=auth("flow-reviewer", sub="rev", key=str(uuid.uuid4())),
    )
    assert decided.status_code == 200, decided.text  # noqa: PLR2004


async def pins(r: ApiRig) -> dict[int, tuple[int, Any]]:
    rows = await r.env.pool.fetch("SELECT run_id, version, settings FROM flow_api.run_settings")
    return {row["run_id"]: (row["version"], row["settings"]) for row in rows}


def test_a_run_continued_at_its_failed_step_keeps_the_settings_of_its_origin(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(PRICED)
            first = await start(r, "priced")
            assert (await step(r)).plan.config["text"] == "a 1000"
            failed = await step(r, Outcome.PERMANENT, {"code": "E"})
            assert failed.plan.config["text"] == "b 1000"
            await set_limit(r, "priced", 5)
            answer = await r.http.post(
                f"{PREFIX}/runs/{first}/retry", json={"from": "failed_step"}, headers=operator()
            )
            assert answer.status_code == 201, answer.text  # noqa: PLR2004
            second = answer.json()["run_id"]
            (claim,) = await r.env.layer.claim("w1", 1)
            # The step that failed runs again under the key of the first
            # attempt, so it is rendered with the values of that attempt.
            assert claim.idempotency_key == f"{first}:b:0"
            assert claim.plan is not None
            assert claim.plan.config["text"] == "b 1000"
            assert await pins(r) == {
                first: (0, {"limit": 1000}),
                second: (0, {"limit": 1000}),
            }
            # A new planner (a restart) reads the same pin.
            r.api.interpreter.checkpoints.clear()
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.OK, {"sent": True})
            assert (await r.env.layer.run(second)).state == "succeeded"
            # A retry from the start is a new run with the values in force.
            full = await r.http.post(f"{PREFIX}/runs/{first}/retry", json={}, headers=operator())
            assert full.status_code == 201, full.text  # noqa: PLR2004
            assert (await step(r)).plan.config["text"] == "a 5"

    run(body())


def test_a_refused_retry_from_the_failed_step_leaves_no_pin_behind(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(
                PRICED.replace("name: priced", "name: ends").replace(
                    STEP_B, "    - {id: stop, type: end@1, outcome: failed}\n"
                )
            )
            ends = await start(r, "ends")
            await step(r)
            assert (await r.env.layer.run(ends)).state == "failed"
            answer = await r.http.post(
                f"{PREFIX}/runs/{ends}/retry", json={"from": "failed_step"}, headers=operator()
            )
            assert (answer.status_code, answer.json()["code"]) == (409, "FLOW-RUN-RESUME-NOTHING")
            assert set(await pins(r)) == {ends}
            assert all(run_id == ends for _, run_id in r.api.interpreter.checkpoints)

    run(body())


ONE_AT_A_TIME = TELL_OPS.replace(
    "  triggers:", '  concurrency: {key: "ops", max: 1, on_conflict: reject}\n  triggers:'
)


async def outcomes(r: ApiRig, *runs: int) -> list[str]:
    found = [await r.env.layer.failure_notice(run_id) for run_id in runs]
    return [notice["outcome"] if notice else "none" for notice in found]


def test_a_handler_that_admits_no_run_keeps_its_failures_and_blocks_no_other(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(ONE_AT_A_TIME)
            await r.apply(TELL_OPS.replace("name: tell-ops", "name: tell-others"))
            await r.apply(ORDER)
            await r.apply(
                ORDER.replace("name: order", "name: other").replace("tell-ops", "tell-others")
            )
            first, second, third = [await fail_at_ship(r) for _ in range(3)]
            behind = await fail_at_ship(r, "other")
            rounds = handlers(r)
            # The handler of the first three takes one run at a time: the
            # second start is refused. The round goes on to the fourth.
            assert await rounds.round() == 2  # noqa: PLR2004
            assert await outcomes(r, first, second, third, behind) == [
                "started",
                "pending",
                "pending",
                "started",
            ]
            assert await rounds.round() == 0
            # The handler run ends: the next failure gets its run.
            busy = await r.env.layer.failure_notice(first)
            assert busy is not None
            (claim,) = [
                c for c in await r.env.layer.claim("w1", 2) if c.run_id == busy["handler_run"]
            ]
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.OK, {"sent": True})
            assert await rounds.round() == 1
            assert await outcomes(r, first, second, third) == ["started", "started", "pending"]

    run(body())


def test_a_handler_that_cannot_be_started_is_recorded_after_a_few_rounds(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(TELL_OPS)
            await r.apply(TELL_OPS.replace("name: tell-ops", "name: tell-others"))
            await r.apply(ORDER)
            await r.apply(
                ORDER.replace("name: order", "name: other").replace("tell-ops", "tell-others")
            )
            broken = await fail_at_ship(r)
            sound = await fail_at_ship(r, "other")
            rounds = handlers(r)
            real = r.env.layer.start

            async def refuse(start: Any, *args: Any, **kwargs: Any) -> int:
                if start.workflow == "tell-ops":
                    raise RuntimeError("no start today")
                return await real(start, *args, **kwargs)

            rounds.layer = _Starts(r.env.layer, refuse)  # type: ignore[assignment]
            assert await rounds.round() == 1
            assert await outcomes(r, broken, sound) == ["pending", "started"]
            assert await rounds.round() == 0
            assert await outcomes(r, broken) == ["pending"]
            assert await rounds.round() == 0
            assert await r.env.layer.failure_notice(broken) == {
                "outcome": "handler_start_failed",
                "handler": "tell-ops",
                "handler_run": None,
            }
            assert await rounds.round() == 0
            entries = await chain(r, "run.failure_handler")
            assert [(e["object"], e["detail"]["outcome"]) for e in entries] == [
                (str(sound), "started"),
                (str(broken), "handler_start_failed"),
            ]

    run(body())


class _Starts:
    """The execution layer with another ``start``."""

    def __init__(self, layer: Any, start: Any) -> None:
        self._layer, self.start = layer, start

    def __getattr__(self, name: str) -> Any:
        return getattr(self._layer, name)


class _Broken:
    """A part of the control round that always fails."""

    def __getattr__(self, name: str) -> Any:
        async def fail(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError(f"{name} is broken")

        return fail


def test_a_failing_part_of_the_control_round_does_not_stop_the_parts_after_it(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(TELL_OPS)
            await r.apply(ORDER)
            failed = await fail_at_ship(r)
            waiting = await start(r, "order")
            watchdog = Watchdog(r.env.pool, r.env.layer, queue_age_s=0.0)
            loops = ControlLoops(
                r.env.layer,
                r.registry,
                PgActions(r.env.pool),
                Consumer(r.env.pool, r.env.layer, identify=event_identity),
                subflows=_Broken(),  # type: ignore[arg-type]
                approvals=_Broken(),  # type: ignore[arg-type]
                failures=handlers(r),
                watchdog=watchdog,
                export_every_s=0.0,
            )
            moved = await loops.tick()
            assert moved["failed_parts"] == 2  # noqa: PLR2004
            # The parts behind the broken ones ran: the handler was started
            # and the watchdog flagged the step nobody took.
            assert moved["failure_handlers"] == 1
            assert await outcomes(r, failed) == ["started"]
            assert (await r.env.layer.run(waiting)).stuck_reason == "queue_age"
            assert "exported" in moved and "host_actions" in moved
            # A round without a broken part reports none.
            loops.subflows = loops.approvals = None
            assert (await loops.tick())["failed_parts"] == 0

    run(body())


def test_a_notify_step_run_again_in_a_continued_run_sends_no_second_message(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            await _setup(r, smtp, clock)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            # P-ben is not in the directory: the message is recorded for
            # P-anna and the step fails as asked.
            first = await r.start(
                _tell("  on_undeliverable: fail\n", to="{persons: [P-anna, P-ben]}")
            )
            worker = await r.worker(notifications=True)
            assert await r.until(worker, first, DONE) == "failed"
            await _deliver(worker, clock, rounds=1)
            assert [sent[0] for sent in smtp.sent] == [["anna@example.org"]]
            second = await r.env.layer.resume(first)
            assert await r.until(worker, second, DONE) == "failed"
            error = (await r.env.layer.run(second)).steps[0].error
            assert error["detail"]["code"] == "FLOW-NOTIFY-UNDELIVERABLE"
            await _deliver(worker, clock, rounds=1)
            rows = await r.env.pool.fetch("SELECT run_id, origin_run FROM flow_api.notifications")
            assert [tuple(row) for row in rows] == [(first, None)]
            assert [sent[0] for sent in smtp.sent] == [["anna@example.org"]]

    run(body())


def test_the_cap_of_notifications_counts_the_runs_of_a_chain_together(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,  # noqa: F811
) -> None:
    flood = definition(
        """
- id: each
  type: for@1
  items: "${[1, 2, 3, 4]}"
  max_parallel: 1
  steps:
    - id: tell
      type: notify@1
      to: {persons: [P-anna]}
      text: Row done.
"""
    )

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=_in_force) as r:
            smtp, clock = Smtp(), Clock()
            notifications = await _setup(r, smtp, clock, run_cap=2)
            await person(r.env.pool, "P-anna", mail_to="anna@example.org")
            first = await r.start(flood)
            worker = await r.worker(notifications=True)
            assert await r.until(worker, first, DONE) == "failed"
            count = "SELECT count(*) FROM flow_api.notifications"
            assert await r.env.pool.fetchval(count) == 2  # noqa: PLR2004
            # Continued at the row that hit the cap: the cap is still reached.
            second = await r.env.layer.resume(first)
            assert await r.until(worker, second, DONE) == "failed"
            errors = [s.error for s in (await r.env.layer.run(second)).steps if s.error]
            assert errors[0]["detail"]["code"] == "FLOW-NOTIFY-RUN-CAP"
            assert await r.env.pool.fetchval(count) == 2  # noqa: PLR2004
            # With a higher cap the rows left are told, under the first run.
            notifications.run_cap = 4
            third = await r.env.layer.resume(second)
            assert await r.until(worker, third, DONE) == "succeeded"
            rows = await r.env.pool.fetch(
                "SELECT run_id, origin_run FROM flow_api.notifications ORDER BY id"
            )
            assert [tuple(row) for row in rows] == [
                (first, None),
                (first, None),
                (third, first),
                (third, first),
            ]

    run(body())


NAMES_PERSONS = (
    HEAD.replace("NAME", "tell-anna")
    + """\
  settings:
    owner: {type: person, default: P-carl}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - {id: tell, type: notify@1, to: {persons: [P-anna, P-ben]}, text: "done"}
    - {id: also, type: notify@1, to: {persons: ["${settings.owner}"]}, text: "done"}
    - {id: ops, type: notify@1, to: {groups: [ops]}, text: "done"}
"""
)
PLACES = ["tell-anna: setting 'owner'", "tell-anna: step 'tell'"]


def test_a_bundle_holds_literal_persons_only_when_the_exporter_says_so(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn) as a:
            await a.apply(NAMES_PERSONS)
            refused = await get(a, "/workflows/tell-anna/bundle")
            assert refused.status_code == 409, refused.text  # noqa: PLR2004
            assert refused.json()["code"] == "FLOW-BUNDLE-PERSONS"
            assert refused.json()["places"] == PLACES
            assert not any(p in refused.text for p in ("P-anna", "P-ben", "P-carl"))
            bad = await get(a, "/workflows/tell-anna/bundle?include_persons=yes")
            assert bad.json()["code"] == "FLOW-API-INVALID-REQUEST"
            assert await chain_of(a, "bundle.persons_included") == []
            # The exporter says so: the bundle is marked and the chain has it.
            taken = await get(a, "/workflows/tell-anna/bundle?include_persons=true", sub="eve")
            assert taken.status_code == 200, taken.text  # noqa: PLR2004
            text = taken.content.decode("utf-8")
            document = bundle_format.parse(text)
            assert bundle_format.verify_digests(document)["persons"] == PLACES
            (entry,) = await chain_of(a, "bundle.persons_included")
            assert (entry["object"], entry["actor"]) == ("tell-anna", "P-eve")
            assert entry["detail"] == {
                "places": PLACES,
                "bundle": taken.headers["x-flow-bundle-digest"],
            }
            # A clone stays in the installation: nothing leaves, nothing to say.
            clone = await post(a, "/workflows/tell-anna/clone", {"new_name": "tell-anna-2"})
            assert clone.status_code == 201, clone.text  # noqa: PLR2004
            assert len(await chain_of(a, "bundle.persons_included")) == 1
            # A definition without a literal person is exported as before.
            await a.apply(
                NAMES_PERSONS.replace("tell-anna", "tell-ops")
                .replace("{persons: [P-anna, P-ben]}", "{groups: [ops]}")
                .replace("{type: person, default: P-carl}", "{type: role, default: ops}")
            )
            plain = await get(a, "/workflows/tell-ops/bundle")
            assert plain.status_code == 200, plain.text  # noqa: PLR2004
            assert "persons" not in bundle_format.parse(plain.content.decode("utf-8"))["content"]
        async with installation(dsn) as b:
            await person(b.env.pool, "P-anna")
            done = await post(b, "/imports", {"bundle": text, "accept_untrusted": True})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            report = done.json()["report"]
            # P-anna is known here; where the others stand is named, not who.
            assert report["unknown_persons"] == [
                {"workflow": "tell-anna", "place": "setting 'owner'", "unknown": 1},
                {"workflow": "tell-anna", "place": "step 'tell'", "unknown": 1},
            ]
            assert "P-ben" not in done.text and "P-carl" not in done.text

    run(body())


def test_a_bulk_call_takes_exactly_as_many_runs_as_the_ceiling_allows(
    dsn: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``max`` goes up to the ceiling of the operation (500); the ceiling is
    lowered here so that three runs reach it."""
    monkeypatch.setattr(recovery, "BULK_MAX", 3)

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            runs = [await r.start("hello") for _ in range(3)]
            await r.env.layer.claim("w1", 10)  # every run enters its wait
            cancel = {"action": "cancel", "filter": {"state": "waiting"}, "reason": "incident"}
            url = PREFIX + "/runs/bulk"
            done = await r.http.post(url, json={**cancel, "max": 3}, headers=operator())
            assert done.status_code == 200, done.text  # noqa: PLR2004
            assert (done.json()["matched"], done.json()["count"]) == (3, 3)
            assert sorted(d["run_id"] for d in done.json()["done"]) == runs
            # One run more than the ceiling: the whole call is refused.
            for _ in range(4):
                await r.start("hello")
            await r.env.layer.claim("w1", 10)
            over = await r.http.post(url, json={**cancel, "max": 3}, headers=operator())
            assert (over.status_code, over.json()["code"]) == (409, "FLOW-RUN-BULK-OVER-MAX")
            assert len(await r.env.layer.runs(state="waiting")) == 4  # noqa: PLR2004

    run(body())


def test_a_bundle_names_the_failure_handler_and_the_channels_it_needs(dsn: str) -> None:  # noqa: F811
    paged = ORDER.replace('text: "ship"}', 'text: "ship", channel: pager}').replace(
        'text: "charge"}', 'text: "charge", channel: tasklist}'
    )

    async def body() -> None:
        async with installation(dsn) as a:
            await a.apply(TELL_OPS)
            await a.apply(paged)
            taken = await get(a, "/workflows/order/bundle")
            assert taken.status_code == 200, taken.text  # noqa: PLR2004
            text = taken.content.decode("utf-8")
            requires = bundle_format.parse(text)["content"]["requires"]
            # The handler is another workflow and no part of the bundle; the
            # task list is built in and needs nothing.
            assert requires["workflows"] == ["tell-ops"]
            assert requires["channels"] == ["ops-mail", "pager"]
            plain = bundle_format.parse(
                (await get(a, "/workflows/tell-ops/bundle")).content.decode("utf-8")
            )
            # The group it tells is named apart from roles (addendum to ADR 0077).
            assert sorted(plain["content"]["requires"]) == [
                "actions",
                "connections",
                "groups",
                "roles",
                "triggers",
            ]
        async with installation(dsn) as b:
            await Notifications(b.env.pool).configure_channel(
                "pager", kind="mail", connection="notify-mail"
            )
            done = await post(b, "/imports", {"bundle": text, "accept_untrusted": True})
            assert done.status_code == 201, done.text  # noqa: PLR2004
            report = done.json()["report"]
            assert report["missing_workflows"] == ["tell-ops"]
            assert report["missing_channels"] == ["ops-mail"]
            # Neither keeps the draft from planning: a failure without a
            # handler is recorded, a message without its channel stays on
            # the task list.
            assert report["ready"] is True

    run(body())


def test_subject_rights_and_retention_cover_what_the_limits_and_settings_keep(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            pool = r.env.pool
            # The rate limit keeps one bucket per person with the time of
            # the last call.
            api_limits = ApiLimits(pool, Rate(1.0, 5))
            roles = frozenset({"flow-user"})
            for subject, person_id in (("u-anna", "P-anna"), ("u-ben", "P-ben"), ("svc-crm", "")):
                await api_limits.admit(Principal(subject, roles, person_id=person_id), "x")
            rights = SubjectRights(pool, r.env.layer, PSEUDONYMS)
            (bucket,) = (await rights._of_person("P-anna"))["rate_limit"]
            assert bucket["tokens"] == 4.0 and bucket["updated_at"]  # noqa: PLR2004
            done = await rights.handle(
                {"kind": "erasure", "reference": "DS-7", "person_id": "P-anna"}, "P-dpo"
            )
            assert done["result"]["rate_limit_rows"] == 1
            assert (await rights._of_person("P-anna"))["rate_limit"] == []
            subjects = "SELECT subject FROM flow_api.rate_buckets ORDER BY subject"
            assert [x["subject"] for x in await pool.fetch(subjects)] == [
                "person:P-ben",
                "service:svc-crm",
            ]
            # A bucket nobody charged for a day is full again and says only
            # when its person called last: the hourly purge drops it.
            await pool.execute(
                "UPDATE flow_api.rate_buckets SET updated_at = updated_at - interval '25 hours'"
                " WHERE subject = 'person:P-ben'"
            )
            assert await limits.purge_buckets(pool) == 1
            assert [x["subject"] for x in await pool.fetch(subjects)] == ["service:svc-crm"]

            # The pin of a run goes with the metadata of the run.
            await r.apply(PRICED)
            kept, gone = await start(r, "priced"), await start(r, "priced")
            assert set(await pins(r)) == {kept, gone}
            await erasure.drop_side_rows(pool, [gone])
            assert set(await pins(r)) == {kept}

    run(body())


def test_a_burst_of_failures_of_one_workflow_is_told_in_few_handler_runs(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply(TELL_OPS)
            await r.apply(TELL_OPS.replace("name: tell-ops", "name: tell-others"))
            await r.apply(ORDER)
            await r.apply(
                ORDER.replace("name: order", "name: other").replace("tell-ops", "tell-others")
            )
            failed = [await fail_at_ship(r) for _ in range(6)]
            apart = await fail_at_ship(r, "other")
            rounds = handlers(r)
            rounds.burst, rounds.window_s = 3, 600.0
            # Three handler runs for the six failures of one workflow: two
            # of their own and one that stands for the other four. The other
            # workflow has its own bound.
            assert await rounds.round() == 4  # noqa: PLR2004
            assert await outcomes(r, *failed, apart) == [
                "started",
                "started",
                "collapsed",
                "collapsed",
                "collapsed",
                "started",
                "started",
            ]
            found = [await r.env.layer.failure_notice(run_id) for run_id in failed]
            notices = [notice for notice in found if notice is not None]
            summary = notices[-1]["handler_run"]
            assert [n["handler_run"] for n in notices[2:]] == [summary] * 4
            assert len({n["handler_run"] for n in notices}) == 3  # noqa: PLR2004
            data = (await r.env.layer.run(summary)).input["data"]
            assert (data["run_id"], data["further_failures"]) == (failed[-1], 3)
            own = (await r.env.layer.run(notices[0]["handler_run"])).input["data"]
            assert "further_failures" not in own
            entries = await chain(r, "run.failure_handler")
            assert [e["detail"].get("further_failures") for e in entries] == [None, None, 3, None]
            # The window is used up: a further failure waits for the next one.
            for claim in await r.env.layer.claim("w1", 10):  # the handler runs end
                await r.env.layer.mark(claim)
                await r.env.layer.report(claim, Outcome.OK, {"sent": True})
            late = await fail_at_ship(r)
            assert await rounds.round() == 0
            assert await outcomes(r, late) == ["pending"]
            rounds.window_s = 0.0  # the window has passed
            assert await rounds.round() == 1
            assert await outcomes(r, late) == ["started"]

    run(body())


def test_the_bound_of_the_failure_handler_comes_from_the_environment() -> None:
    assert failure_bound({}) == {"burst": 10, "window_s": 600.0}
    env = {"FLOW_FAILURE_HANDLER_BURST": "3", "FLOW_FAILURE_HANDLER_WINDOW_S": "60"}
    assert failure_bound(env) == {"burst": 3, "window_s": 60.0}
    for bad in ({"FLOW_FAILURE_HANDLER_BURST": "0"}, {"FLOW_FAILURE_HANDLER_WINDOW_S": "-1"}):
        with pytest.raises(ValueError, match="positive"):
            failure_bound(bad)


def test_two_clones_to_one_name_at_the_same_time_give_one_draft(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with installation(dsn) as a:
            await a.apply()
            first, second = await asyncio.gather(
                post(a, "/workflows/hello/clone", {"new_name": "hello-two"}, sub="adm"),
                post(a, "/workflows/hello/clone", {"new_name": "hello-two"}, sub="adm2"),
            )
            answers = sorted([first, second], key=lambda answer: answer.status_code)
            assert [answer.status_code for answer in answers] == [201, 409], second.text
            assert answers[1].json()["code"] == "FLOW-CLONE-NAME-TAKEN"
            assert len(await a.api.deployments.history("hello-two")) == 1
            assert len(await chain_of(a, "workflow.cloned")) == 1

    run(body())
