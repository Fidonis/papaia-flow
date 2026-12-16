"""State between runs and lookup tables (FA-34, GW-08; ADR 0076).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_support import FOUR_EYES_MODES, api_rig, auth, follow_four_eyes, reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import rig

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import Call
from papaia_flow_interpreter.planner import Workflow
from papaia_flow_services import state_store
from papaia_flow_services.api import PREFIX
from papaia_flow_services.state_store import LookupError_, StateStore, folder_chain


def _wf(name: str = "sync", folder: str = "ops/eu") -> Workflow:
    return Workflow(
        "sha256:" + "0" * 64, {"metadata": {"name": name, "folder": folder}, "spec": {}}
    )


def _call(kind: str, config: dict[str, Any], key: str = "k-1", run_id: int = 1) -> Call:
    return Call(
        run_id=run_id,
        step_id="s",
        type=f"{kind}@1",
        config=config,
        idempotency_key=key,
        attempt=1,
        data_class="internal",
        run_as={"mode": "service", "identity": "svc-flow-demo"},
    )


def test_folder_chain_is_nearest_first() -> None:
    assert folder_chain("ops/eu/de") == ["ops/eu/de", "ops/eu", "ops"]
    assert folder_chain("ops") == ["ops"]


# -- the store ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


def test_compare_and_set_lets_exactly_one_of_two_writers_win(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_api(dsn)
            store = StateStore(r.env.pool)
            wf = _wf("cas")
            first = _call("state.set", {"scope": "workflow", "key": "pos", "value": 1}, "a")
            assert (await store.execute(first, wf)).outcome is Outcome.OK
            # Two runs read 1 and both try to move on: one wins (FA-34).
            racers = [
                _call(
                    "state.set",
                    {"scope": "workflow", "key": "pos", "value": n, "expected": 1},
                    f"r-{n}",
                    run_id=n,
                )
                for n in (2, 3)
            ]
            results = await asyncio.gather(*(store.execute(c, wf) for c in racers))
            outcomes = sorted(r.outcome.value for r in results)
            assert outcomes == ["conflict", "ok"]
            loser = next(r for r in results if r.outcome is Outcome.CONFLICT)
            winner = next(r for r in results if r.outcome is Outcome.OK)
            assert loser.output["value"] == winner.output["value"]

            # A repeated attempt of the winner has no second effect.
            again = racers[0] if results[0].outcome is Outcome.OK else racers[1]
            version = await r.env.pool.fetchval(
                "SELECT version FROM flow_api.state_entries WHERE workflow = 'cas'"
            )
            assert (await store.execute(again, wf)).outcome is Outcome.OK
            assert version == await r.env.pool.fetchval(
                "SELECT version FROM flow_api.state_entries WHERE workflow = 'cas'"
            )

    run(body())


def test_limits_of_gw08(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_api(dsn)
            store = StateStore(r.env.pool)
            wf = _wf("limits")
            big = "x" * (state_store.VALUE_MAX + 1)
            result = await store.execute(
                _call("state.set", {"scope": "workflow", "key": "b", "value": big}), wf
            )
            assert result.output["class"] == "state_limit"
            monkeypatch.setattr(state_store, "KEYS_MAX", 2)
            for n in range(2):
                ok = await store.execute(
                    _call("state.set", {"scope": "workflow", "key": f"k{n}", "value": n}, f"x{n}"),
                    wf,
                )
                assert ok.outcome is Outcome.OK
            third = await store.execute(
                _call("state.set", {"scope": "workflow", "key": "k2", "value": 2}, "x2"), wf
            )
            assert third.output["class"] == "state_limit"
            # Overwriting an existing key is no new key.
            assert (
                await store.execute(
                    _call("state.set", {"scope": "workflow", "key": "k1", "value": 9}, "x3"), wf
                )
            ).outcome is Outcome.OK

    run(body())


def test_lookup_tables_need_a_second_person_and_are_read_only_for_runs(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_api(dsn)
            store = StateStore(r.env.pool)
            get = _call("state.get", {"scope": "folder", "key": "approvers"})
            assert (await store.execute(get, _wf())).outcome is Outcome.NOT_FOUND

            await store.propose("ops", "approvers", {"4711": "anna"}, actor="person/p1")
            with pytest.raises(LookupError_, match="ops/approvers"):
                await store.propose("ops", "approvers", {"4711": "otto"}, actor="person/p1")
            # Not in force before the decision.
            assert (await store.execute(get, _wf())).outcome is Outcome.NOT_FOUND
            with pytest.raises(LookupError_) as sod:
                await store.decide(
                    "ops", "approvers", 1, approve=True, person="person/p1", reason="mine"
                )
            assert sod.value.code == "FLOW-LOOKUP-SAME-PERSON"
            await store.decide("ops", "approvers", 1, approve=True, person="person/p2", reason="ok")
            found = await store.execute(get, _wf())
            assert found.output == {"value": {"4711": "anna"}, "folder": "ops", "version": 1}

            # The nearest folder wins once its own table is approved.
            await store.propose("ops/eu", "approvers", {"4711": "eva"}, actor="person/p1")
            await store.decide(
                "ops/eu", "approvers", 1, approve=True, person="person/p2", reason="eu"
            )
            assert (await store.execute(get, _wf())).output["folder"] == "ops/eu"
            assert (await store.execute(get, _wf(folder="ops/us"))).output["folder"] == "ops"

            # A new version replaces the old one only when approved.
            await store.propose("ops", "approvers", {"4711": "otto"}, actor="person/p1")
            await store.decide(
                "ops", "approvers", 2, approve=False, person="person/p2", reason="no"
            )
            assert (await store.execute(get, _wf(folder="ops"))).output["version"] == 1

            refused = await store.execute(
                _call("state.set", {"scope": "folder", "key": "approvers", "value": {}}), _wf()
            )
            assert refused.output["class"] == "read_only"
            rows = await state_store.lookups(r.env.pool, "ops")
            assert [(x["version"], x["state"]) for x in rows] == [(2, "rejected"), (1, "approved")]

    run(body())


# -- through the worker protocol: A3 remembers its position over two runs ----------------

A3 = definition(
    """
- {id: last, type: state.get@1, scope: workflow, key: position}
- id: save
  type: state.set@1
  scope: workflow
  key: position
  value: "${trigger.data.position}"
  expected: "${steps.last.output.value}"
""",
    name="reconcile",
)


def test_a3_remembers_its_position_between_runs(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await reset_api(dsn)
            worker = await r.worker()
            first = await r.start(A3, {"id": "e-1", "data": {"position": 10}})
            assert await r.until(worker, first, {"succeeded", "failed"}) == "succeeded"
            second = await r.start(A3, {"id": "e-2", "data": {"position": 20}})
            assert await r.until(worker, second, {"succeeded", "failed"}) == "succeeded"
            stored = await r.env.pool.fetchrow(
                "SELECT value, version FROM flow_api.state_entries"
                " WHERE workflow = 'reconcile' AND key = 'position'"
            )
            assert (stored["value"], stored["version"]) == (20, 2)

    run(body())


# -- through the API ---------------------------------------------------------------------


def test_lookup_api_keeps_four_eyes_and_chains_both_steps(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            url = PREFIX + "/lookups"
            table = {"folder": "/ops", "name": "cost_centres", "value": {"4711": "anna"}}
            proposed = await r.http.post(url, json=table, headers=auth("flow-admin", key="p-1"))
            assert proposed.status_code == 201, proposed.text
            assert proposed.json()["state"] == "proposed"

            decision = url + "/cost_centres/versions/1/decision"
            verdict = {"folder": "/ops", "decision": "approve", "reason": "ok"}
            own = await r.http.post(
                decision, json=verdict, headers=auth("flow-reviewer", key="d-1")
            )
            assert own.json()["code"] == "FLOW-LOOKUP-SAME-PERSON"
            other = auth("flow-reviewer", sub="u-2", key="d-2")
            assert (await r.http.post(decision, json=verdict, headers=other)).status_code == 200

            listed = await r.http.get(url, params={"folder": "/ops"}, headers=auth("flow-user"))
            assert [(x["version"], x["state"]) for x in listed.json()["lookups"]] == [
                (1, "approved")
            ]
            root = await r.http.get(url, params={"folder": "/"}, headers=auth("flow-user"))
            assert root.json()["code"] == "FLOW-API-INVALID-REQUEST"
            rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
            entries = [json.loads(row["body"]) for row in rows]
            steps = [
                (e["action"], e["detail"]["phase"])
                for e in entries
                if e["action"].startswith("lookup.")
            ]
            assert steps == [
                ("lookup.proposed", "requested"),
                ("lookup.proposed", "done"),
                ("lookup.decided", "requested"),
                ("lookup.decided", "failed"),
                ("lookup.decided", "requested"),
                ("lookup.decided", "done"),
            ]

    run(body())


@pytest.mark.parametrize("mode", FOUR_EYES_MODES)
def test_the_proposer_approves_a_lookup_table_only_with_four_eyes_off(
    dsn: str,  # noqa: F811
    mode: str,
) -> None:
    """ADR 0186: the lookup table follows the four-eyes setting."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await follow_four_eyes(r, mode)
            url = PREFIX + "/lookups"
            table = {"folder": "/ops", "name": "cost_centres", "value": {"4711": "anna"}}
            proposed = await r.http.post(url, json=table, headers=auth("flow-admin", key="p-1"))
            assert proposed.status_code == 201, proposed.text  # noqa: PLR2004
            decision = url + "/cost_centres/versions/1/decision"
            verdict = {"folder": "/ops", "decision": "approve", "reason": "ok"}
            own = await r.http.post(
                decision, json=verdict, headers=auth("flow-reviewer", key="d-1")
            )
            if mode != "off":
                assert own.json()["code"] == "FLOW-LOOKUP-SAME-PERSON", own.text
                return
            assert own.status_code == 200, own.text  # noqa: PLR2004
            assert own.json()["selbstfreigabe"] is True

    run(body())
