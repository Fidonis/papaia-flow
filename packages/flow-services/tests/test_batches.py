"""Batch over rows in runs of their own (FA-33, GW-16, A9, ADR 0078)."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from typing import Any

from api_support import ApiRig, api_rig, auth
from engine_support import dsn, run  # noqa: F401 - fixture

from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.executors import build_call
from papaia_flow_services.batches import Batches, is_batch_start

MASS = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata:
  name: mass
  folder: demo
spec:
  data_class: internal
  run_as: {mode: service, identity: svc-flow-demo}
  triggers:
    - id: start
      type: manual@1
  steps:
    - id: prep
      type: set@1
      values: {tag: imported}
    - id: rows
      type: batch@1
      items: "${trigger.data.rows}"
      size: 7
      parallel: 3
      steps:
        - id: put
          type: crm/put@1
          idempotency_key: "row-${item.id}"
          input: {id: "${item.id}", tag: "${steps.prep.output.tag}"}
    - id: after
      type: crm/report@1
      input: {failed: "${steps.rows.output.failed}"}
"""


def crm_manifest() -> dict[str, Any]:
    """The target system as a provider with three actions."""
    actions = [
        {
            "name": name,
            "version": 1,
            "title": {"en": name},
            "effect": "read",
            "retry": "safe",
            "input_schema": {"type": "object"},
            "output_schema": {"type": "object"},
            "errors": ["retryable"],
        }
        for name in ("put", "report", "export")
    ]
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": "crm",
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {"endpoint": {"base_path": "/v1"}, "actions": actions},
    }


async def apply(r: ApiRig, text: str) -> None:
    await r.registry.register(crm_manifest(), endpoint="https://127.0.0.1:9")
    await r.apply(text)


ROWS = 100
BAD = {3, 17, 18, 64, 99}  # rows the target refuses


class Target:
    """The system the body writes to: counts accepted writes per row."""

    def __init__(self) -> None:
        self.accepted: Counter[int] = Counter()
        self.reports: list[Any] = []

    def call(self, step_type: str, config: dict[str, Any]) -> tuple[Outcome, Any]:
        data = config["input"]
        if step_type.startswith("crm/report"):
            self.reports.append(data)
            return Outcome.OK, {}
        if data["id"] in BAD:
            return Outcome.PERMANENT, {"class": "invalid_input", "detail": "refused"}
        assert data["tag"] == "imported"  # the chunk sees the parent's values
        self.accepted[data["id"]] += 1
        return Outcome.OK, {"ok": data["id"]}


async def start_with(r: ApiRig, workflow: str, data: dict[str, Any]) -> int:
    answer = await r.http.post(
        "/api/v1/runs",
        json={"workflow": workflow, "input": data},
        headers=auth("flow-user", key=str(uuid.uuid4())),
    )
    assert answer.status_code == 201, answer.text
    run_id: int = answer.json()["run_id"]
    return run_id


async def round_(r: ApiRig, batches: Batches, target: Target) -> int:
    """One round of workers and flow-control: every claimable step runs."""
    claims = await r.env.layer.claim("w", 50)
    for claim in claims:
        assert claim.plan is not None
        view = await r.env.layer.run(claim.run_id)
        workflow = await r.api.interpreter.workflow(view.deployment_digest)
        call = build_call(workflow, claim.run_id, claim.plan, claim.idempotency_key, claim.attempt)
        await r.env.layer.mark(claim)
        if is_batch_start(call.type, claim.step_id):
            result = await batches.start(call, workflow)
            outcome, output = result.outcome, result.output
        else:
            outcome, output = target.call(call.type, call.config)
        await r.env.layer.report(claim, outcome, output)
    await batches.advance()
    return len(claims)


async def finish(r: ApiRig, batches: Batches, target: Target, run_id: int) -> Any:
    for _ in range(200):
        await round_(r, batches, target)
        view = await r.env.layer.run(run_id)
        if view.finished:
            return view
    raise AssertionError("the run did not finish")


class Crashing(Batches):
    """flow-control that dies once right after the engine started a chunk run,
    before it noted the run (the window a restart must survive)."""

    crashed = False

    async def _started(self, con: Any, batch_id: int, n: int, run_id: int) -> None:
        if not self.crashed:
            self.crashed = True
            raise ConnectionError("flow-control stopped")
        await super()._started(con, batch_id, n, run_id)


def test_a9_every_row_once_or_in_the_error_list_across_a_restart(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, MASS)
            target = Target()
            rows = [{"id": i} for i in range(ROWS)]
            run_id = await start_with(r, "mass", {"rows": rows})
            first = Crashing(r.env.pool, r.env.layer, r.api.interpreter)
            for _ in range(3):
                try:
                    await round_(r, first, target)
                except ConnectionError:
                    break
            assert first.crashed
            # Restart: new flow-control, replay checkpoints lost.
            r.api.interpreter.checkpoints.clear()
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            view = await finish(r, batches, target, run_id)
            assert view.state == "succeeded", view.output
            good = set(range(ROWS)) - BAD
            assert set(target.accepted) == good
            assert all(n == 1 for n in target.accepted.values()), target.accepted
            errors = await r.env.pool.fetch(
                "SELECT row_no, step, error FROM flow_api.batch_errors ORDER BY row_no"
            )
            assert [e["row_no"] for e in errors] == sorted(BAD)
            assert errors[0]["step"] == "rows[3]/put"
            (rows_step,) = [s for s in view.steps if s.id == "rows"]
            summary = rows_step.output["output"]
            assert {k: summary[k] for k in ("total", "processed", "failed", "skipped")} == {
                "total": ROWS,
                "processed": ROWS - len(BAD),
                "failed": len(BAD),
                "skipped": 0,
            }
            assert [e["row"] for e in summary["errors"]] == sorted(BAD)
            assert target.reports == [{"failed": len(BAD)}]
            # One run per chunk, even for the chunk whose start was cut off.
            chunks = await r.env.pool.fetch(
                "SELECT n, child_run, state, rows FROM flow_api.batch_chunks ORDER BY n"
            )
            assert len(chunks) == -(-ROWS // 7)
            assert len({c["child_run"] for c in chunks}) == len(chunks)
            runs = await r.env.layer.runs(workflow="mass", limit=100)
            assert len(runs) == 1 + len(chunks)  # the parent and one run per chunk
            # The rows live in the chunk runs only, not twice.
            assert all(c["rows"] is None for c in chunks)
            assert {c["state"] for c in chunks} == {"done"}

    run(body())


def test_parallel_bounds_the_running_chunks(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, MASS)
            target = Target()
            run_id = await start_with(r, "mass", {"rows": [{"id": i} for i in range(50)]})
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            peak = 0
            for _ in range(200):
                await round_(r, batches, target)
                started = await r.env.pool.fetchval(
                    "SELECT count(*) FROM flow_api.batch_chunks WHERE state = 'started'"
                )
                peak = max(peak, started)
                if (await r.env.layer.run(run_id)).finished:
                    break
            assert peak == 3

    run(body())


LIMITED = MASS.replace("      parallel: 3\n", "      parallel: 1\n      max_errors: 1\n")


def test_over_the_error_limit_the_batch_stops_and_fails(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, LIMITED)
            target = Target()
            run_id = await start_with(r, "mass", {"rows": [{"id": i} for i in range(ROWS)]})
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            view = await finish(r, batches, target, run_id)
            assert view.state == "failed"
            assert view.output["error"]["class"] == "batch_failed"
            detail = view.output["error"]["detail"]
            # Chunks run one at a time: the third chunk (rows 14-20) holds the
            # second and third error, no chunk after it starts.
            assert detail["failed"] == 3
            assert detail["skipped"] == ROWS - 21
            assert max(target.accepted) == 20
            assert target.reports == []
            skipped = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_api.batch_chunks WHERE state = 'skipped'"
            )
            assert skipped == -(-(ROWS - 21) // 7)

    run(body())


def test_a_parent_that_ends_takes_its_chunks_along(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, MASS)
            target = Target()
            run_id = await start_with(r, "mass", {"rows": [{"id": i} for i in range(40)]})
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            claims = await r.env.layer.claim("w", 5)
            (claim,) = claims
            assert claim.plan is not None
            view = await r.env.layer.run(run_id)
            workflow = await r.api.interpreter.workflow(view.deployment_digest)
            call = build_call(workflow, run_id, claim.plan, claim.idempotency_key, claim.attempt)
            await r.env.layer.mark(claim)
            result = await batches.start(call, workflow)
            await r.env.layer.report(claim, result.outcome, result.output)
            await batches.advance()  # three chunk runs start
            children = [
                c["child_run"]
                for c in await r.env.pool.fetch(
                    "SELECT child_run FROM flow_api.batch_chunks WHERE state = 'started'"
                )
            ]
            assert len(children) == 3
            await r.env.layer.cancel(run_id, actor="P-op", reason="wrong file")
            await batches.advance()
            for child in children:
                assert (await r.env.layer.run(child)).state == "cancelled"
            state = await r.env.pool.fetchval("SELECT state FROM flow_api.batches")
            assert state == "cancelled"
            pending = await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_api.batch_chunks WHERE state = 'pending'"
            )
            assert pending == 0
            body = await r.env.pool.fetchval(
                "SELECT body FROM flow_gov.chain WHERE body::jsonb->>'action'"
                " = 'run.batch_cancelled'"
            )
            assert body is not None
            entry = json.loads(body) if isinstance(body, str) else body
            assert (entry["object_kind"], entry["object"]) == ("run", str(run_id)), entry
            assert entry["detail"]["cancelled_runs"] == 3
            # Every row is accounted for: the 21 rows of the cancelled chunk
            # runs on the error list with their run, the other 19 skipped.
            listed = await r.env.pool.fetch(
                "SELECT row_no, error, child_run FROM flow_api.batch_errors ORDER BY row_no"
            )
            assert [e["row_no"] for e in listed] == list(range(21))
            assert {json.dumps(e["error"]) for e in listed} == {
                json.dumps({"class": "chunk_cancelled", "detail": None})
            }
            assert {e["child_run"] for e in listed} == set(children)
            counts = await r.env.pool.fetchrow(
                "SELECT total, processed, failed, skipped FROM flow_api.batches"
            )
            assert dict(counts) == {"total": 40, "processed": 0, "failed": 21, "skipped": 19}
            assert target.accepted == Counter()

    run(body())


PAGED = MASS.replace(
    'items: "${trigger.data.rows}"', 'items: "${steps.fetch.output.pages}"'
).replace(
    "  steps:\n    - id: prep\n",
    "  steps:\n    - id: fetch\n      type: crm/export@1\n      input: {}\n    - id: prep\n",
)


async def artifact(r: ApiRig, data: bytes, execution: str, media: str) -> dict[str, Any]:
    ref = "art_" + uuid.uuid4().hex
    digest = "sha256:" + hashlib.sha256(data).hexdigest()
    await r.env.pool.execute(
        "INSERT INTO flow_providers.artifacts (ref, provider, execution, data, size, sha256,"
        " media_type, expires_at) VALUES ($1, 'crm', $2, $3, $4, $5, $6,"
        " clock_timestamp() + interval '1 hour')",
        ref,
        execution,
        data,
        len(data),
        digest,
        media,
    )
    return {"ref": ref, "sha256": digest, "size": len(data), "media_type": media}


def test_rows_come_in_pages_of_artifacts_bound_to_the_run(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, PAGED)
            run_id = await start_with(r, "mass", {})
            (claim,) = await r.env.layer.claim("w", 5)
            assert claim.step_id == "fetch"
            execution = f"{run_id}:fetch:1"
            lines = b"".join(json.dumps({"id": i}).encode() + b"\n" for i in range(30))
            array = json.dumps([{"id": i} for i in range(30, 45)]).encode()
            pages = [
                await artifact(r, lines, execution, "application/x-ndjson"),
                await artifact(r, array, execution, "application/json"),
            ]
            await r.env.layer.mark(claim)
            await r.env.layer.report(claim, Outcome.OK, {"pages": pages})
            target = Target()
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            view = await finish(r, batches, target, run_id)
            assert view.state == "succeeded", view.output
            assert set(target.accepted) == set(range(45)) - BAD

    run(body())


def test_foreign_or_altered_artifacts_are_refused(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, PAGED)
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            line = b'{"id": 1}\n'
            for case in ("foreign", "altered", "claimed", "not_rows"):
                run_id = await start_with(r, "mass", {})
                (claim,) = await r.env.layer.claim("w", 5)
                execution = f"{run_id + 1000}:fetch:1" if case == "foreign" else f"{run_id}:x:1"
                data = b'"text"' if case == "not_rows" else line
                media = "application/json" if case == "not_rows" else "application/x-ndjson"
                page = await artifact(r, data, execution, media)
                if case == "altered":
                    await r.env.pool.execute(
                        "UPDATE flow_providers.artifacts SET data = $2 WHERE ref = $1",
                        page["ref"],
                        b'{"id": 2}\n',
                    )
                if case == "claimed":
                    page["sha256"] = "sha256:" + "0" * 64
                await r.env.layer.mark(claim)
                await r.env.layer.report(claim, Outcome.OK, {"pages": [page]})
                (start,) = await r.env.layer.claim("w", 5)
                assert start.plan is not None
                view = await r.env.layer.run(run_id)
                workflow = await r.api.interpreter.workflow(view.deployment_digest)
                call = build_call(
                    workflow, run_id, start.plan, start.idempotency_key, start.attempt
                )
                await r.env.layer.mark(start)
                result = await batches.start(call, workflow)
                assert result.outcome == Outcome.PERMANENT, case
                expected = "invalid_input" if case == "not_rows" else "forbidden"
                assert result.output["class"] == expected, (case, result.output)
                await r.env.layer.report(start, result.outcome, result.output)
            assert await r.env.pool.fetchval("SELECT count(*) FROM flow_api.batches") == 0

    run(body())


def test_a_chunk_run_is_never_retried_by_hand(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, MASS)
            target = Target()
            run_id = await start_with(r, "mass", {"rows": [{"id": i} for i in range(3)]})
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            await finish(r, batches, target, run_id)
            child = await r.env.pool.fetchval("SELECT child_run FROM flow_api.batch_chunks")
            answer = await r.http.post(
                f"/api/v1/runs/{child}/retry",
                json={},
                headers=auth("flow-operator", key=str(uuid.uuid4())),
            )
            assert answer.status_code == 409, answer.text
            assert answer.json()["code"] == "FLOW-BATCH-CHUNK-RETRY"

    run(body())


def test_the_error_list_is_paged_and_follows_the_payload_rights(dsn: str) -> None:  # noqa: F811
    async def body() -> None:
        async with api_rig(dsn) as r:
            await apply(r, MASS)
            target = Target()
            run_id = await start_with(r, "mass", {"rows": [{"id": i} for i in range(ROWS)]})
            batches = Batches(r.env.pool, r.env.layer, r.api.interpreter)
            await finish(r, batches, target, run_id)
            url = f"/api/v1/runs/{run_id}/batch-errors"
            admin = auth("flow-admin", sub="adm")
            first = await r.http.get(url, params={"step": "rows", "limit": 2}, headers=admin)
            assert first.status_code == 200, first.text
            page = first.json()
            assert [e["row"] for e in page["errors"]] == [3, 17]
            nxt = await r.http.get(
                url, params={"step": "rows", "after": page["next_after"]}, headers=admin
            )
            assert [e["row"] for e in nxt.json()["errors"]] == [18, 64, 99]
            assert nxt.json()["next_after"] is None
            unknown = await r.http.get(url, params={"step": "nope"}, headers=admin)
            assert unknown.status_code == 404
            stranger = await r.http.get(
                url, params={"step": "rows"}, headers=auth("flow-user", sub="other")
            )
            assert stranger.status_code == 404

    run(body())
