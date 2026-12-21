"""The own audit view of a standalone installation names who started a run
and who decided its approval (FL-37, FLO-52-A1/A6; ADR 0046, ADR 0132).

* The start of a run is a row ``run.started`` of the run audit
  of the execution layer, written in the transaction of the start.
* The decision of an approval is an entry ``approval.decided`` of the
  governance chain; the API role reads its outcome entries through the one
  function ``flow_gov.run_decisions`` and has no privilege on the chain.
* ``GET /audit`` merges both, newest first, with the filters ``run``,
  ``action``, ``actor`` and ``limit`` across both sources.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import datetime as dt
import re
import urllib.parse
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg
import httpx
import pytest
from api_support import ALL, ApiRig, api_rig, approvals_of, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import PREFIX
from papaia_flow_services.api_store import api_grants
from papaia_flow_services.directory import Directory, Person

ROLE = "flow_api_audit_t"
DECIDE = "openid flow:approval.decide"
CONSOLE = "flow-console"
COMMENT = "Bitte nur bis Freitag, vertraulich"
NAMES = {"P-anna": "Anna Albrecht", "P-ben": "Ben Berger", "P-cem": "Cem Celik"}

OFFER = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: offer-check
  folder: sales
  title: Angebot prüfen
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: request
      type: form@1
      title: Angebot einreichen
      input_schema:
        type: object
        required: [subject]
        additionalProperties: false
        properties:
          subject: {type: string, title: Betreff, maxLength: 80}
  steps:
    - id: release
      type: approval@1
      assignees: {persons: [P-anna, P-ben]}
      outcomes: [approved, rejected]
    - id: done
      type: end@1
      outcome: succeeded
"""


async def _persons(r: ApiRig) -> None:
    """The persons of the directory with their display names; their rights
    come from the group of everyone, their roles from the token."""
    await Directory(r.env.pool, "idp").reconcile(
        [
            Person(person, f"kc-{person}", person[2:], True, (ALL,), display=name)
            for person, name in NAMES.items()
        ]
    )


async def _submit(r: ApiRig, sub: str) -> int:
    sent = await r.http.post(
        PREFIX + "/forms/offer-check/submissions",
        json={"input": {"subject": f"Angebot von {sub}"}},
        headers=auth("flow-user", sub=sub, key=str(uuid.uuid4())),
    )
    assert sent.status_code == 201, sent.text  # noqa: PLR2004
    run_id: int = sent.json()["run_id"]
    return run_id


async def _task(r: ApiRig, run_id: int) -> Any:
    return await r.env.pool.fetchrow(
        "SELECT id, parameter_hash FROM flow_api.approval_tasks WHERE run_id = $1", run_id
    )


async def _decide(r: ApiRig, run_id: int, sub: str, *roles: str) -> httpx.Response:
    task = await _task(r, run_id)
    return await r.http.post(
        f"{PREFIX}/approvals/{task['id']}/decision",
        json={
            "outcome": "approved",
            "parameter_hash": task["parameter_hash"],
            "comment": COMMENT,
        },
        headers=auth(
            "flow-user", *roles, sub=sub, scope=DECIDE, azp=CONSOLE, key=str(uuid.uuid4())
        ),
    )


async def _two_runs(r: ApiRig) -> tuple[int, int]:
    """Anna's run with a refused self-approval and Ben's decision; Cem's run
    decided by Ben as well."""
    await _persons(r)
    await r.apply(OFFER)
    anna = await _submit(r, "anna")
    cem = await _submit(r, "cem")
    await r.env.layer.claim("w1", 5)
    await approvals_of(r).sync()
    refused = await _decide(r, anna, "anna")
    assert (refused.status_code, refused.json()["code"]) == (403, "FLOW-APPROVAL-SELF")
    for run_id in (anna, cem):
        done = await _decide(r, run_id, "ben", "flow-reviewer")
        assert done.status_code == 200, done.text  # noqa: PLR2004
    return anna, cem


async def _audit(r: ApiRig, query: str = "", *roles: str) -> httpx.Response:
    return await r.http.get(
        f"{PREFIX}/audit{query}", headers=auth(*(roles or ("flow-admin",)), sub="dana")
    )


@asynccontextmanager
async def _as_api(r: ApiRig) -> AsyncIterator[asyncpg.Connection]:
    """A connection with the privileges of the API role (``api_grants``)."""
    async with r.env.pool.acquire() as con:
        if await con.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", ROLE):
            await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
            await con.execute(f"DROP ROLE {ROLE}")
        await con.execute(f"CREATE ROLE {ROLE} NOLOGIN")
        for statement in api_grants(ROLE):
            await con.execute(statement)
        await con.execute(f"SET ROLE {ROLE}")
        try:
            yield con
        finally:
            await con.execute("RESET ROLE")
            await con.execute(f"DROP OWNED BY {ROLE} CASCADE")
            await con.execute(f"DROP ROLE {ROLE}")


# -- the read function of the chain -------------------------------------------------------


def test_the_function_returns_only_the_outcome_entries_of_the_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            anna, cem = await _two_runs(r)
            (task,) = [await _task(r, anna)]
            rows = await r.env.pool.fetch(
                "SELECT * FROM flow_gov.run_decisions($1, NULL, 100)", anna
            )
            # Only the outcomes, newest first; no ``requested`` entry, no
            # entry of Cem's run, no comment digest or other detail.
            assert [(x["actor"], x["phase"], x["code"]) for x in rows] == [
                ("P-ben", "done", None),
                ("P-anna", "failed", "FLOW-APPROVAL-SELF"),
            ]
            assert {x["task"] for x in rows} == {task["id"]}
            assert {x["run_id"] for x in rows} == {anna}
            assert set(rows[0].keys()) == {"at", "actor", "task", "run_id", "phase", "code", "via"}
            assert all(isinstance(x["at"], dt.datetime) for x in rows)
            assert "sha256" not in repr([dict(x) for x in rows])
            # All runs: Cem's decision too; at most ``max``; a person filter.
            every = await r.env.pool.fetch("SELECT * FROM flow_gov.run_decisions(NULL, NULL, 10)")
            assert [x["run_id"] for x in every] == [cem, anna, anna]
            one = await r.env.pool.fetch("SELECT * FROM flow_gov.run_decisions(NULL, NULL, 1)")
            assert [x["run_id"] for x in one] == [cem]
            bens = await r.env.pool.fetch(
                "SELECT * FROM flow_gov.run_decisions(NULL, ARRAY['P-ben'], 10)"
            )
            assert [x["run_id"] for x in bens] == [cem, anna]
            # The chain holds the requested entries and the digest all the same.
            requested = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_gov.chain WHERE body::jsonb->>'action'"
                " = 'approval.decided' AND body::jsonb->'detail'->>'phase' = 'requested'"
            )
            assert requested == 3  # noqa: PLR2004
            for bad in (0, -1, 1001):
                with pytest.raises(asyncpg.InvalidParameterValueError):
                    await r.env.pool.fetch(
                        "SELECT * FROM flow_gov.run_decisions(NULL, NULL, $1)", bad
                    )

    run(body())


def test_the_api_role_executes_the_function_and_cannot_read_the_chain(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            anna, _cem = await _two_runs(r)
            async with _as_api(r) as con:
                rows = await con.fetch("SELECT * FROM flow_gov.run_decisions($1, NULL, 10)", anna)
                assert len(rows) == 2  # noqa: PLR2004
                for statement in (
                    "SELECT * FROM flow_gov.chain",
                    "SELECT body FROM flow_gov.chain WHERE seq = 1",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await con.fetch(statement)
            # Nobody else may execute it.
            granted = await r.env.pool.fetchval(
                "SELECT has_function_privilege('public', 'flow_gov.run_decisions(bigint,"
                " text[], integer)', 'EXECUTE')"
            )
            assert granted is False
            definer = await r.env.pool.fetchrow(
                "SELECT prosecdef, proconfig FROM pg_proc WHERE proname = 'run_decisions'"
            )
            assert definer["prosecdef"] is True
            assert definer["proconfig"] == ["search_path=pg_catalog, pg_temp"]

    run(body())


# -- GET /audit: both persons of a run ---------------------------------------------------


def test_the_audit_of_a_run_names_the_starter_and_the_decider(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            anna, cem = await _two_runs(r)
            task = await _task(r, anna)
            answer = await _audit(r, f"?run={anna}")
            assert answer.status_code == 200, answer.text  # noqa: PLR2004
            rows = answer.json()["audit"]
            # How long the approval evidence is kept, by default (GW-33; #66 study).
            assert answer.json()["retention"] == {"evidence_years": 10, "evidence_plain_years": 0}
            assert [(x["action"], x["actor"], x["actor_name"], x["result"]) for x in rows] == [
                ("approval.decided", "P-ben", "Ben Berger", "done"),
                ("approval.decided", "P-anna", "Anna Albrecht", "denied"),
                ("run.started", "P-anna", "Anna Albrecht", "done"),
            ]
            ben, refused, started = rows
            assert ben["object"] == f"approval_task/{task['id']}"
            assert (ben["run"], refused["run"], started["run"]) == (anna, anna, anna)
            assert refused["code"] == "FLOW-APPROVAL-SELF"
            assert "code" not in ben
            digest = (await r.env.layer.run(anna)).deployment_digest
            assert (started["reason"], started["version"]) == ("form", digest)
            # The number of the version the run started on, next to its digest (#66).
            assert re.fullmatch(r"[0-9]+\.[0-9]+", started["version_number"])
            assert "version_number" not in ben
            times = [dt.datetime.fromisoformat(x["at"]) for x in rows]
            assert times == sorted(times, reverse=True)
            # No comment text and no digest of it in the answer.
            assert COMMENT not in answer.text
            assert "sha256:" not in answer.text.replace(digest, "")
            # The filters keep their meaning across both sources.
            by_ben = (await _audit(r, f"?run={anna}&actor=P-ben")).json()["audit"]
            assert [(x["action"], x["actor"]) for x in by_ben] == [("approval.decided", "P-ben")]
            by_name = (await _audit(r, f"?run={anna}&actor=Ben%20Berger")).json()["audit"]
            assert by_name == by_ben
            starts = (await _audit(r, "?action=run.started")).json()["audit"]
            assert [(x["run"], x["actor"]) for x in starts] == [(cem, "P-cem"), (anna, "P-anna")]
            assert len((await _audit(r, f"?run={anna}&limit=1")).json()["audit"]) == 1
            # The period of an auditor (#66): both sources, both ends included.
            first, last = min(times), max(times)
            since = urllib.parse.quote(first.isoformat())
            until = urllib.parse.quote(last.isoformat())
            within = (await _audit(r, f"?run={anna}&since={since}&until={until}")).json()["audit"]
            assert [x["action"] for x in within] == [x["action"] for x in rows]
            later = urllib.parse.quote((last + dt.timedelta(seconds=1)).isoformat())
            assert (await _audit(r, f"?run={anna}&since={later}")).json()["audit"] == []
            before = urllib.parse.quote((first - dt.timedelta(seconds=1)).isoformat())
            assert (await _audit(r, f"?until={before}")).json()["audit"] == []
            just_ben = urllib.parse.quote(times[0].isoformat())
            newest = (await _audit(r, f"?run={anna}&since={just_ben}")).json()["audit"]
            assert [x["actor"] for x in newest] == ["P-ben"]
            refused = await _audit(r, "?since=yesterday")
            assert refused.status_code == 400  # noqa: PLR2004
            every = (await _audit(r)).json()["audit"]
            assert {x["run"] for x in every} == {anna, cem}
            assert len(every) == 5  # noqa: PLR2004
            # Rows of another run are absent from the run's view.
            assert all(x["run"] == anna for x in rows)

    run(body())


def test_a_person_without_the_capability_audit_gets_403(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            anna, _cem = await _two_runs(r)
            for who in ("flow-user", "flow-reviewer", "flow-author"):
                refused = await _audit(r, f"?run={anna}", who)
                assert refused.status_code == 403, who  # noqa: PLR2004
                assert "P-anna" not in refused.text

    run(body())


def test_a_service_actor_has_no_display_name(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _persons(r)
            await r.apply(OFFER.replace("type: form@1", "type: manual@1"))
            # A start by hand fills the manual trigger's input (ADR 0202).
            run_id = await r.start("offer-check", {"subject": "Angebot 7"})
            await r.env.layer.cancel(run_id, actor="svc-flow-demo", reason="Wartung")
            rows = (await _audit(r, f"?run={run_id}")).json()["audit"]
            assert [x["action"] for x in rows] == ["cancel", "run.started"]
            assert "actor_name" not in rows[0]
            assert rows[0]["reason"] == "Wartung"

    run(body())
