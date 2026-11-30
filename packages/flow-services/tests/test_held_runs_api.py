"""Held runs in the services (FL-41, FLO-31-A1/A2): the responsible person
is told once per hold, and "Fortsetzen" over the API continues the run with
a right checked on the server and an audit entry.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import DIGEST, dsn, plan, run  # noqa: F401 - fixture

from papaia_flow_engine.interface import HeldRun, StepPlan
from papaia_flow_engine.retry import Outcome
from papaia_flow_services.api import PREFIX
from papaia_flow_services.notifications import MAIL_TITLES, TEXTS, Notifications

WRITE = StepPlan("archive", repeatability="idempotent", max_attempts=1, provider="paperless")


async def _person(r: ApiRig, person_id: str) -> None:
    await r.env.sql(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source)"
        " VALUES ($1, $1, $1, true, 'idp')",
        person_id,
    )


async def _held(r: ApiRig) -> int:
    run_id = await r.env.layer.enqueue(plan(WRITE, workflow="hello", folder="/"))
    (claim,) = await r.env.layer.claim("w1", 1)
    await r.env.layer.mark(claim)
    await r.env.layer.report(claim, Outcome.RETRYABLE, {"class": "retryable"})
    assert (await r.env.layer.run(run_id)).held
    return run_id


async def _tell(r: ApiRig, started_by: str, hold: int = 1) -> None:
    held = HeldRun(
        run_id=7,
        hold=hold,
        workflow="hello",
        folder="/",
        deployment_digest=DIGEST,
        step="archive",
        started_by=started_by,
    )
    async with r.env.pool.acquire() as con, con.transaction():
        await Notifications(r.env.pool).held(con, held)


async def _notices(r: ApiRig, run_id: int) -> list[Any]:
    return await r.env.rows(
        "SELECT kind, urgency, recipients, subject, body FROM flow_api.notifications"
        " WHERE run_id = $1 ORDER BY id",
        run_id,
    )


def test_the_starter_is_told_on_the_task_list_once_per_hold(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _person(r, "P-anna")
            await _tell(r, "P-anna")
            await _tell(r, "P-anna")  # the same hold again: no second notice
            notices = await _notices(r, 7)
            assert [(n["kind"], n["urgency"], n["recipients"]) for n in notices] == [
                ("held", "action", 1)
            ]
            # Built-in text only: no value of the run leaves with it.
            assert notices[0]["subject"] is None and notices[0]["body"] is None
            mine = await Notifications(r.env.pool).mine("P-anna")
            assert [(m["kind"], m["title"]) for m in mine] == [
                ("held", "Lauf angehalten im Ablauf „hello“")
            ]
            await _tell(r, "P-anna", hold=2)
            assert len(await _notices(r, 7)) == 2  # noqa: PLR2004 - a second hold

    run(body())


def test_the_submitter_of_the_release_is_told_for_a_service_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await _person(r, "P-ben")
            await r.env.sql(
                "INSERT INTO flow_api.releases (workflow, folder, environment, definition,"
                " definition_digest, behaviour_digest, deployment_digest, lock, capabilities,"
                " risk_level, risk_reasons, slots, change_class, author_ceiling, submitter,"
                " authors, state) VALUES ('hello', '/', 'dev', '', 'd', 'b', $1, '{}'::jsonb,"
                " '[]'::jsonb, 'G', '[]'::jsonb, '[]'::jsonb, 'new', '{}'::jsonb, 'P-ben',"
                " '[]'::jsonb, 'active')",
                DIGEST,
            )
            await _tell(r, "")
            assert [(n["kind"], n["recipients"]) for n in await _notices(r, 7)] == [("held", 1)]
            mine = await Notifications(r.env.pool).mine("P-ben")
            assert [m["kind"] for m in mine] == ["held"]

    run(body())


def test_a_hold_in_the_execution_layer_records_the_notice(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _held(r)
            # Nobody to name here: the notice is kept and marked undeliverable.
            rows = await r.env.rows(
                "SELECT kind, undeliverable FROM flow_api.notifications WHERE run_id = $1",
                run_id,
            )
            assert [(n["kind"], n["undeliverable"]) for n in rows] == [("held", True)]

    run(body())


def test_continue_over_the_api(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _held(r)
            url = f"{PREFIX}/runs/{run_id}/continue"
            # Reading a run is not the right to continue it.
            refused = await r.http.post(
                url, json={"reason": "up again"}, headers=auth("flow-auditor", key="c-0")
            )
            assert refused.status_code == 403, refused.text  # noqa: PLR2004
            unknown = await r.http.post(
                url, json={"reason": "x", "force": True}, headers=auth("flow-operator", key="c-1")
            )
            assert unknown.status_code == 400, unknown.text  # noqa: PLR2004
            ok = await r.http.post(
                url, json={"reason": "up again"}, headers=auth("flow-operator", key="c-2")
            )
            assert ok.status_code == 200, ok.text  # noqa: PLR2004
            assert ok.json()["state"] == "running"
            audit = await r.env.layer.audit(run_id)
            assert [(a.action, a.reason) for a in audit] == [("continue", "up again")]
            again = await r.http.post(
                url, json={"reason": "up again"}, headers=auth("flow-operator", key="c-3")
            )
            assert again.status_code == 409, again.text  # noqa: PLR2004

    run(body())


def test_resume_from_the_run_view_ends_the_held_run_without_a_second_write(
    dsn: str,  # noqa: F811
) -> None:
    """ "Fortsetzen" in the run view (FLO-31-A2, FLOW-066): the run view offers
    it for the held run, the continue endpoint takes it once, the held step
    runs once more and succeeds, the run ends, and nothing is left to claim,
    so the target gets exactly one write. A second "Fortsetzen" is refused."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            run_id = await _held(r)
            operator = auth("flow-operator", key="v-0")
            seen = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=operator)).json()
            assert seen["held"] is True
            assert "resume" in seen["actions"]
            assert seen["problem"]["code"] == "FLOW-TARGET-UNREACHABLE"
            url = f"{PREFIX}/runs/{run_id}/continue"
            ok = await r.http.post(
                url, json={"reason": "Fortsetzen"}, headers=auth("flow-operator", key="v-1")
            )
            assert ok.status_code == 200, ok.text  # noqa: PLR2004
            writes = await r.env.layer.claim("w1", 10)
            assert [c.run_id for c in writes] == [run_id]
            await r.env.layer.mark(writes[0])
            await r.env.layer.report(writes[0], Outcome.OK, {"stored": 1})
            assert await r.env.layer.claim("w1", 10) == []
            ended = await r.env.layer.run(run_id)
            assert (ended.state, ended.held) == ("succeeded", False)
            assert [s.status for s in ended.steps] == ["succeeded"]
            again = await r.http.post(
                url, json={"reason": "Fortsetzen"}, headers=auth("flow-operator", key="v-2")
            )
            assert again.status_code == 409, again.text  # noqa: PLR2004
            assert await r.env.layer.claim("w1", 10) == []
            view = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=operator)).json()
            assert (view["state"], view["actions"], view["problem"]) == ("succeeded", [], None)

    run(body())


def test_built_in_texts_of_a_held_run_name_no_value() -> None:
    for locale in ("de", "en"):
        subject, text = TEXTS["held"][locale]
        assert "{w}" in subject and "{w}" in text
        assert "{w}" in MAIL_TITLES["held"][locale]
    assert TEXTS["held"]["de"][0] == "Lauf angehalten im Ablauf „{w}“"
