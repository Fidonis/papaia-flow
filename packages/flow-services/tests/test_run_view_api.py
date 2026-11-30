"""``GET /runs/{run_id}`` as the run view reads it (FL-07; FLO-08-A1,
FLO-08-A3, FLO-08-A4, FLO-08-A5) and ``GET /runs`` as the run list reads
it (FLOW-052). Needs ``FLOW_TEST_DSN`` (``make test-db``)."""

from __future__ import annotations

from api_support import ApiRig, api_rig, auth
from engine_support import as_person, dsn, run  # noqa: F401 - fixture

from papaia_flow_services.api import PREFIX

ANNA = "P-u-1"


async def _named(r: ApiRig, pid: str, display: str) -> None:
    await r.env.pool.execute(
        "INSERT INTO flow_directory.persons (person_id, external_id, user_name, active, source,"
        " display_name) VALUES ($1, $1, $1, true, 'idp', $2)",
        pid,
        display,
    )


def test_identity_column_for_a_service_run_and_a_person_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            service = await r.start()
            person = await r.start()
            await as_person(r.env.pool, person, ANNA)
            # Named in the directory after the starts: a directory entry
            # brings its own groups, and the rig's start relies on the token's.
            await _named(r, ANNA, "Anna Beispiel")
            reader = auth("flow-auditor")

            got = (await r.http.get(f"{PREFIX}/runs/{service}", headers=reader)).json()
            step = got["steps"][0]
            assert step["identity"] == {
                "kind": "service",
                "subject": "svc-flow-demo",
                "name": "svc-flow-demo",
            }
            assert step["writes"] is False
            assert step["problem"] is None
            assert "duration_s" in step
            assert got["identity"]["kind"] == "service"

            got = (await r.http.get(f"{PREFIX}/runs/{person}", headers=reader)).json()
            assert {s["identity"]["name"] for s in got["steps"]} == {"Anna Beispiel"}
            assert got["identity"] == {"kind": "person", "subject": ANNA, "name": "Anna Beispiel"}
            assert got["origin"] == {"trigger": "manual", "module": "flow-console"}

    run(body())


def test_payload_is_withheld_and_actions_follow_the_rights(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            # Operations without a view into the payload: metadata only (FLO-08-A4).
            seen = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-auditor"))
            meta = seen.json()
            assert (meta["payload_view"], meta["input"]) == ("withheld", None)
            assert meta["actions"] == []
            operator = auth("flow-operator")
            own = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=operator)).json()
            assert own["actions"] == ["cancel"]
            # Someone without a view into the run learns nothing (FLO-08-A3).
            other = auth("flow-user", sub="u-2")
            hidden = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=other)
            assert hidden.status_code == 404
            assert "steps" not in hidden.json()

    run(body())


def test_run_list_names_who_each_run_ran_as_like_the_run_view(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            service = await r.start()
            person = await r.start()
            await as_person(r.env.pool, person, ANNA)
            await _named(r, ANNA, "Anna Beispiel")

            got = await r.http.get(f"{PREFIX}/runs", headers=auth("flow-auditor"))
            assert got.status_code == 200
            listed = {row["run_id"]: row for row in got.json()["runs"]}
            assert listed[service]["identity"] == {
                "kind": "service",
                "subject": "svc-flow-demo",
                "name": "svc-flow-demo",
            }
            assert listed[person]["identity"] == {
                "kind": "person",
                "subject": ANNA,
                "name": "Anna Beispiel",
            }
            # The same as the run view says of the run (FLOW-052).
            one = (await r.http.get(f"{PREFIX}/runs/{person}", headers=auth("flow-auditor"))).json()
            assert listed[person]["identity"] == one["identity"]

    run(body())


def test_the_run_view_carries_the_tree_of_its_version(dsn: str) -> None:  # noqa: F811
    """The run tree on the computed canvas (FLOW-066): ids, types and the
    nesting of the version the run started on, no settings of a step."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            got = (await r.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-auditor"))).json()
            assert got["tree"] == {
                "triggers": [{"id": "start", "type": "manual@1"}],
                "steps": [{"id": "pause", "type": "wait@1"}, {"id": "done", "type": "end@1"}],
            }
            assert "1h" not in repr(got["tree"])

    run(body())


def test_technical_details_are_for_flow_admin_only(dsn: str) -> None:  # noqa: F811
    """ "Technische Angaben" (FLO-08-A2, FLOW-066): flow-admin reads them, a
    person without the role learns from the run view that there are none for
    them and the API refuses them; a run outside the rights stays unknown."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            url = f"{PREFIX}/runs/{run_id}"
            admin = auth("flow-admin", sub="adm")
            view = (await r.http.get(url, headers=admin)).json()
            assert view["technical"] is True
            got = await r.http.get(f"{url}/details", headers=admin)
            assert got.status_code == 200, got.text
            details = got.json()
            assert details["run_id"] == run_id
            assert details["deployment_digest"].startswith("sha256:")
            assert [s["id"] for s in details["steps"]] == [s["id"] for s in view["steps"]]
            assert details["steps"][0]["id"] == "pause"
            assert {"input", "output"}.isdisjoint(details)
            assert all({"output", "error"}.isdisjoint(s) for s in details["steps"])

            for role in ("flow-operator", "flow-auditor", "flow-user"):
                seen = (await r.http.get(url, headers=auth(role))).json()
                assert seen["technical"] is False, role
                refused = await r.http.get(f"{url}/details", headers=auth(role))
                assert refused.status_code == 403, (role, refused.text)
                assert refused.json()["code"] == "FLOW-ACCESS-NO-ROLE"
                assert "steps" not in refused.json()

            other = await r.http.get(f"{url}/details", headers=auth("flow-user", sub="u-2"))
            assert other.status_code == 404, other.text
            missing = await r.http.get(f"{PREFIX}/runs/999999/details", headers=admin)
            assert missing.status_code == 404

    run(body())
