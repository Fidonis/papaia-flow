"""Data-subject requests over the API: access (Art. 15), erasure of single
runs (Art. 17) that survives a restore, restriction (Art. 18), only for the
data protection officer, recorded (DS-09, T-59, T-60; ADR 0087).
The database tests need ``FLOW_TEST_DSN``."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from api_support import HELLO, ApiRig, api_rig, auth
from engine_support import EveryTrace, dsn, run  # noqa: F401 - fixture
from test_subject_rights import restore_payload

from papaia_flow_services import blocklog, subject_rights
from papaia_flow_services import governance as gov
from papaia_flow_services.commands import LocalControl

PREFIX = "/api/v1"
REQUESTS = PREFIX + "/data-subjects/requests"
PSEUDONYMS = gov.Pseudonyms(b"k" * 32)
DPO = "dpo"  # the rig designates P-dpo as data protection officer
ADA = "P-u-1"  # the person behind the default token of the rig
MAIL = "ada@example.org"
QUICK = HELLO.replace("name: hello", "name: quick").replace(
    "type: wait@1\n      duration: 1h", "type: set@1\n      values: {n: 1}"
)


def configure(r: ApiRig) -> LocalControl:
    control = r.api.control
    assert isinstance(control, LocalControl)
    control.pseudonyms = PSEUDONYMS
    return control


async def _post(r: ApiRig, body: dict[str, Any], who: str = DPO) -> Any:
    return await r.http.post(
        REQUESTS, json=body, headers=auth("flow-reviewer", key=str(uuid.uuid4()), sub=who)
    )


async def _start(r: ApiRig, workflow: str, data: dict[str, Any]) -> int:
    answer = await r.http.post(
        PREFIX + "/runs",
        json={"workflow": workflow, "input": data},
        headers=auth("flow-user", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 201, answer.text
    run_id: int = answer.json()["run_id"]
    return run_id


async def _finished(r: ApiRig, data: dict[str, Any]) -> int:
    """A run of ``quick`` that ended; its step ran in this process."""
    run_id = await _start(r, "quick", data)
    for _ in range(5):
        if (await r.env.layer.run(run_id)).finished:
            return run_id
        claims = await r.env.layer.claim("w1", 1)
        for claim in claims:
            await r.env.layer.mark(claim)
            from papaia_flow_engine.retry import Outcome  # noqa: PLC0415

            await r.env.layer.report(claim, Outcome.OK, {"to": MAIL})
    assert (await r.env.layer.run(run_id)).finished
    return run_id


async def _chain(r: ApiRig) -> list[dict[str, Any]]:
    rows = await r.env.pool.fetch("SELECT body FROM flow_gov.chain ORDER BY seq")
    return [json.loads(x["body"]) for x in rows]


async def _evidence(r: ApiRig, person: str) -> int:
    seq: int = await r.env.pool.fetchval(
        "INSERT INTO flow_gov.approval_evidence (business_key, release_id, workflow, folder,"
        " environment, slot, decision, person, deployment_digest, parameter_hash, risk_level)"
        " VALUES ('order-7', NULL, 'quick', 'demo', 'dev', 'task:ok', 'approve', $1, $2, $2,"
        " 'G') RETURNING seq",
        person,
        "sha256:" + "a" * 64,
    )
    return seq


def test_validation_of_requests() -> None:
    ok = subject_rights.parse(
        {"kind": "access", "person_id": ADA, "identifiers": [MAIL], "reference": "DSAR-1"}
    )
    assert (ok.kind, ok.person_id, ok.identifiers) == ("access", ADA, (MAIL,))
    bad: list[dict[str, Any]] = [
        {"kind": "access", "reference": "DSAR-1"},  # nobody to look for
        {"kind": "forget", "person_id": ADA, "reference": "x"},
        {"kind": "access", "person_id": ADA},  # no reference
        {"kind": "erasure", "reference": "x"},  # nothing to erase
        {"kind": "restriction", "person_id": ADA, "reference": "x"},  # runs are named
        {"kind": "access", "identifiers": [""], "reference": "x"},
        {"kind": "access", "identifiers": ["x"] * 21, "reference": "x"},
        {"kind": "erasure", "run_ids": ["1"], "reference": "x"},
        {"kind": "erasure", "state_entries": [{"workflow": "w"}], "reference": "x"},
    ]
    for body in bad:
        try:
            subject_rights.parse(body)
        except subject_rights.SubjectRequestError as exc:
            assert exc.code == "FLOW-API-INVALID-REQUEST", body
        else:
            raise AssertionError(body)


def test_access_erasure_and_restore_for_one_person(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:  # noqa: PLR0915 - one request after the other
        async with api_rig(dsn) as r:
            control = configure(r)
            await r.apply(QUICK)
            await r.apply(HELLO)
            mine = await _finished(r, {"note": "x"})
            about = await _finished(r, {"customer": {"mail": MAIL}})
            r.env.layer.own_traces = EveryTrace()  # a collector of traces is set (ADR 0237)
            open_run = await _start(r, "hello", {"mail": MAIL})
            r.env.layer.own_traces = None
            await r.env.pool.execute(
                "INSERT INTO flow_api.state_entries (workflow, key, value, size, last_key,"
                " last_run) VALUES ('quick', $1, $2, 10, 'k', $3)",
                MAIL,
                {"seen": True},
                about,
            )
            seq = await _evidence(r, ADA)
            await gov.AccessLog(r.env.pool, PSEUDONYMS).record(
                gov.AccessRecord(
                    ADA,
                    "quick",
                    "sha256:" + "a" * 64,
                    mine,
                    "done",
                    1,
                    "service",
                    "set@1",
                    "allow",
                    "sha256:" + "b" * 64,
                )
            )

            # Only the data protection officer files requests.
            refused = await _post(
                r, {"kind": "access", "person_id": ADA, "reference": "DSAR-1"}, "adm"
            )
            assert (refused.status_code, refused.json()["code"]) == (
                403,
                "FLOW-SUBJECT-DPO-ONLY",
            )

            # Art. 15: the search finds the runs, the export carries everything.
            access = await _post(
                r,
                {"kind": "access", "person_id": ADA, "identifiers": [MAIL], "reference": "DSAR-1"},
            )
            assert access.status_code == 201, access.text
            found = access.json()
            assert set(found["runs"]) == {mine, about, open_run}
            assert MAIL not in json.dumps(found["result"])  # the answer names no payload
            export = await r.http.get(
                f"{REQUESTS}/{found['id']}/export", headers=auth("flow-reviewer", sub=DPO)
            )
            assert export.status_code == 200, export.text
            assert export.headers["cache-control"] == "no-store"
            data = export.json()
            runs = {x["run_id"]: x for x in data["runs"]}
            assert runs[about]["input"]["data"] == {"customer": {"mail": MAIL}}
            assert runs[mine]["started_by"] == ADA and runs[mine]["journal"]
            # What Flow keeps of the trace: nothing new without a collector.
            assert "own_trace" not in runs[mine]
            assert runs[open_run]["own_trace"] == (await r.env.layer.run(open_run)).own_trace
            assert runs[open_run]["own_trace"] is not None
            assert [e["key"] for e in data["state_entries"]] == [MAIL]
            assert [e["seq"] for e in data["approval_evidence"]] == [seq]
            assert [e["run_id"] for e in data["access_log"]] == [mine]
            other = await r.http.get(
                f"{REQUESTS}/{found['id']}/export", headers=auth("flow-reviewer", sub="adm")
            )
            assert other.status_code == 403
            # DS-09: evidence is found by its business key as well.
            by_key = await _post(
                r, {"kind": "access", "identifiers": ["order-7"], "reference": "DSAR-1"}
            )
            keyed = await r.http.get(
                f"{REQUESTS}/{by_key.json()['id']}/export", headers=auth("flow-reviewer", sub=DPO)
            )
            assert [e["seq"] for e in keyed.json()["approval_evidence"]] == [seq]

            # Art. 17: a run that is still running is not erased.
            active = await _post(
                r, {"kind": "erasure", "run_ids": [open_run], "reference": "DSAR-1"}
            )
            assert (active.status_code, active.json()["code"]) == (
                409,
                "FLOW-SUBJECT-RUN-ACTIVE",
            )
            log = blocklog.BlockLog(tmp_path / "block.jsonl")
            await blocklog.copy_new(r.env.pool, log)
            erased = await _post(
                r,
                {
                    "kind": "erasure",
                    "person_id": ADA,
                    "run_ids": [mine, about],
                    "state_entries": [{"workflow": "quick", "key": MAIL}],
                    "reference": "DSAR-1",
                },
            )
            assert erased.status_code == 201, erased.text
            result = erased.json()["result"]
            assert sorted(result["erased_runs"]) == sorted([mine, about])
            assert result["state_entries"] == 1
            assert result["evidence_pseudonymised"] == 1
            assert "governance_chain" in result["retained"]
            view = (
                await r.http.get(f"{PREFIX}/runs/{about}", headers=auth("flow-admin", sub="adm"))
            ).json()
            assert (view["input"], view["erased_at"] is not None) == (None, True)
            retry = await r.http.post(
                f"{PREFIX}/runs/{about}/retry",
                json={},
                headers=auth("flow-operator", key=str(uuid.uuid4())),
            )
            assert (retry.status_code, retry.json()["code"]) == (409, "FLOW-RUN-ERASED")
            person = await r.env.pool.fetchval(
                "SELECT person FROM flow_gov.approval_evidence WHERE seq = $1", seq
            )
            assert person == PSEUDONYMS.of(ADA)  # T-60: the evidence stays, pseudonymised
            chain = await _chain(r)
            erasures = [e for e in chain if e["action"] in ("run.erased", "state.erased")]
            assert sorted(int(e["object"]) for e in erasures if e["action"] == "run.erased") == (
                sorted([mine, about])
            )
            key_hash = "sha256:" + hashlib.sha256(MAIL.encode()).hexdigest()
            assert [e["detail"]["key_hash"] for e in erasures if e["action"] == "state.erased"] == [
                key_hash
            ]
            assert ADA not in json.dumps(erasures) and MAIL not in json.dumps(chain)

            # After the erasure the person is no longer found in run data.
            again = await _post(
                r,
                {"kind": "access", "person_id": ADA, "identifiers": [MAIL], "reference": "DSAR-2"},
            )
            assert set(again.json()["runs"]) == {open_run}

            # T-59: a restore to the state before the erasure; the block
            # protocol erases the runs again before the hold ends.
            await blocklog.copy_new(r.env.pool, log)
            before = max(
                e["seq"]
                for e in chain
                if e["action"] not in ("run.erased", "state.erased")
                and e["seq"] < min(x["seq"] for x in erasures)
            )
            await _restore_to(r, before, about)
            assert (await r.env.layer.run(about)).input is not None
            restore = blocklog.Restore(r.env.pool, r.env.layer, r.api.access, log)
            assert await restore.start() is True
            assert (await r.env.layer.run(about)).input is None
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.state_entries") == 0
            assert control.pseudonyms is PSEUDONYMS

    run(body())


async def _restore_to(r: ApiRig, seq: int, run_id: int) -> None:
    """What a restore of a backup taken at chain position ``seq`` leaves: the
    chain ends there, the run holds its payload, the state entry is back."""
    async with r.env.pool.acquire() as con:
        await con.execute("ALTER TABLE flow_gov.chain DISABLE TRIGGER chain_append_only")
        await con.execute("DELETE FROM flow_gov.chain WHERE seq > $1", seq)
        await con.execute("ALTER TABLE flow_gov.chain ENABLE TRIGGER chain_append_only")
        await con.execute(
            "UPDATE flow_gov.head SET seq = $1,"
            " hash = (SELECT hash FROM flow_gov.chain WHERE seq = $1)",
            seq,
        )
        await restore_payload(r.env, run_id, {"customer": {"mail": MAIL}})
        await con.execute(
            "INSERT INTO flow_api.state_entries (workflow, key, value, size, last_key, last_run)"
            " VALUES ('quick', $1, '{}', 2, 'k', $2)",
            MAIL,
            run_id,
        )


async def _seen(r: ApiRig, run_id: int) -> Any:
    """The run as a reviewer sees it: redacted payload (SE-17)."""
    answer = await r.http.get(f"{PREFIX}/runs/{run_id}", headers=auth("flow-reviewer", sub="rev"))
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_restriction_withholds_payload_and_pauses_the_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(HELLO)
            run_id = await _start(r, "hello", {"mail": MAIL})
            queued = await _post(
                r, {"kind": "restriction", "run_ids": [run_id], "reference": "DSAR-3"}
            )
            assert (queued.status_code, queued.json()["code"]) == (409, "FLOW-SUBJECT-RUN-STATE")
            assert await r.env.layer.claim("w1", 1) == []  # the run enters its wait
            assert (await r.env.layer.run(run_id)).state == "waiting"
            assert (await _seen(r, run_id))["payload_view"] == "redacted"
            restricted = await _post(
                r, {"kind": "restriction", "run_ids": [run_id], "reference": "DSAR-3"}
            )
            assert restricted.status_code == 201, restricted.text
            view = await _seen(r, run_id)
            assert (view["state"], view["restricted"], view["payload_view"]) == (
                "paused",
                True,
                "withheld",
            )
            assert view["input"] is None
            lifted = await _post(
                r, {"kind": "lift_restriction", "run_ids": [run_id], "reference": "DSAR-3"}
            )
            assert lifted.status_code == 201, lifted.text
            view = await _seen(r, run_id)
            assert (view["state"], view["restricted"], view["payload_view"]) == (
                "running",
                False,
                "redacted",
            )
            listed = await r.http.get(REQUESTS, headers=auth("flow-reviewer", sub=DPO))
            assert [x["kind"] for x in listed.json()["requests"]] == [
                "lift_restriction",
                "restriction",
            ]
            assert "identifiers" not in json.dumps(listed.json()["requests"][0]["result"])

    run(body())


def test_a_finished_restricted_run_is_not_retried(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            configure(r)
            await r.apply(QUICK)
            run_id = await _finished(r, {"mail": MAIL})
            restricted = await _post(
                r, {"kind": "restriction", "run_ids": [run_id], "reference": "DSAR-4"}
            )
            assert restricted.status_code == 201, restricted.text
            retry = await r.http.post(
                f"{PREFIX}/runs/{run_id}/retry",
                json={},
                headers=auth("flow-operator", key=str(uuid.uuid4())),
            )
            assert (retry.status_code, retry.json()["code"]) == (409, "FLOW-RUN-RESTRICTED")

    run(body())
