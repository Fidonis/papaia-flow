"""Remote workers over the worker protocol (OP-13, B-04, B-07, B-16, AR-57, AR-61, GW-59).

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from api_support import reset_api
from engine_support import dsn, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import PSEUDONYMS, Rig, rig
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from papaia_flow_contract import ingress as ing
from papaia_flow_contract.spec import manifest_digest
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import platform_audit
from papaia_flow_services.batches import Batches
from papaia_flow_services.exchange import StepAuth
from papaia_flow_services.governance import AccessLog
from papaia_flow_services.subflows import Subflows
from papaia_flow_services.worker import ControlError


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()  # skip before the expression helper starts
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


WRITE = definition(
    """
- id: write
  type: files/write_file@1
  connection: share
  input: {path: "out/a.txt", text: "hello"}
"""
)


def _manifest(
    name: str, action: str = "send", *, is_async: bool = False, retry: str = "safe"
) -> dict[str, Any]:
    spec_action: dict[str, Any] = {
        "name": action,
        "version": 1,
        "title": {"en": action},
        "effect": "send",
        "retry": retry,
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "errors": ["retryable"],
    }
    if is_async:
        spec_action["async"] = True
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": name,
            "vendor": "fidonis",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": {"endpoint": {"base_path": "/v1"}, "actions": [spec_action]},
    }


def _send(provider: str, extra: str = "") -> str:
    return definition(
        f"""
- id: send
  type: {provider}/send@1
  connection: c1
  input: {{n: 1}}
{extra}"""
    )


def test_remote_worker_runs_a_step_against_a_provider(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            run_id = await r.start(WRITE)
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert (root / "out" / "a.txt").read_text() == "hello"
            assert await r.env.marks(run_id) == 1
            # ADR 0080: flow-control recorded which provider got the execution.
            granted = await r.env.pool.fetch(
                "SELECT provider FROM flow_providers.executions WHERE execution LIKE $1",
                f"{run_id}:%",
            )
            assert [g["provider"] for g in granted] == ["files"]

    run(body())


def test_one_trace_from_the_start_of_the_run_to_the_provider(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """B-20, OP-29 (ADR 0081): the claim carries the trace of the run, the
    worker opens a span of the step in it and sends that to the provider."""
    trace = "4bf92f3577b34da6a3ce929d0e0e4736"
    seen: list[str] = []

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            app = files.create_app(root)

            async def recording(scope: Any, receive: Any, send: Any) -> None:
                if scope["type"] == "http":
                    headers = dict(scope["headers"])
                    seen.append(headers.get(b"traceparent", b"").decode())
                await app(scope, receive, send)

            url = await r.provider("files", recording)
            await r.registry.register(files.MANIFEST, endpoint=url)
            workflow = r.interp.load(WRITE)
            start = r.interp.run_start(workflow, {"id": "e-1", "data": {}}, trigger="manual")
            run_id = await r.env.layer.start(
                dataclasses.replace(start, traceparent=f"00-{trace}-00f067aa0ba902b7-01")
            )
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"

    run(body())
    calls = [value for value in seen if value]
    assert calls
    assert all(value.split("-")[1] == trace for value in calls)
    assert all(value.split("-")[2] != "00f067aa0ba902b7" for value in calls)


def test_provider_certificate_is_refused_on_the_worker_protocol(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            http = await r.client(r.ca.provider("files"), "service", r.control_url)
            with pytest.raises(httpx.HTTPError):
                await http.post("/worker/v1/claim", json={"slots": 1})

    run(body())


def test_pool_and_proof_are_bound_to_the_certificate(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.registry.register(_manifest("p1"), endpoint="https://127.0.0.1:9")
            await r.start(_send("p1"))
            other_pool = await r.worker(pool="fetch", name="w9")
            assert (await other_pool.control.post("claim", {"slots": 5}))["claims"] == []
            w1, w2 = await r.worker(name="w1"), await r.worker(name="w2")
            (step,) = (await w1.control.post("claim", {"slots": 5}))["claims"]
            with pytest.raises(ControlError) as caught:
                await w2.control.post("mark", {"proof": step["proof"]})
            assert (caught.value.status, caught.value.reason) == (403, "invalid_proof")
            with pytest.raises(ControlError):
                await w1.control.post("mark", {"proof": step["proof"] + "x"})
            # SE-93: p1 is no OIDC resource of the installation, so the step
            # carries neither a token nor a context assertion (ADR 0056).
            assert step["token"] is None
            assert step["context"] is None

    run(body())


def test_oidc_resource_without_token_source_gets_no_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Fail closed: a provider listed as OIDC resource gets no call without its token."""

    async def body() -> None:
        auth = StepAuth({"p1": "aud-p1"}, None, None, None)
        async with rig(dsn, tmp_path, evaluator, step_auth=auth) as r:
            await r.registry.register(_manifest("p1"), endpoint="https://127.0.0.1:9")
            run_id = await r.start(_send("p1"))
            w1 = await r.worker()
            (step,) = (await w1.control.post("claim", {"slots": 5}))["claims"]
            assert (step["refused"], step["target"], step["token"]) == ("token", None, None)
            assert run_id == step["run_id"]

    run(body())


def test_refused_connection_is_not_sent_and_does_not_count(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.registry.register(_manifest("p1"), endpoint="https://127.0.0.1:9")
            run_id = await r.start(_send("p1"))
            worker = await r.worker()
            await worker.round()
            await worker.idle()
            view = await r.env.layer.run(run_id)
            assert view.state == "running"
            assert view.steps[0].not_sent == 1

    run(body())


def _async_provider(seen: list[dict[str, Any]], status: int = 202) -> Starlette:
    async def send(request: Request) -> JSONResponse:
        body = await request.json()
        seen.append({"body": body, "auth": request.headers.get("authorization")})
        if status == 202:  # noqa: PLR2004
            return JSONResponse({"status": "accepted", "execution_id": body["execution_id"]}, 202)
        return JSONResponse({"status": "succeeded", "output": {"slow": True}})

    return Starlette(routes=[Route("/v1/actions/send", send, methods=["POST"])])


def test_asynchronous_action_with_one_time_callback(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            seen: list[dict[str, Any]] = []
            url = await r.provider("p1", _async_provider(seen))
            await r.registry.register(_manifest("p1", is_async=True), endpoint=url)
            run_id = await r.start(_send("p1"))
            worker = await r.worker()
            await worker.round()
            for _ in range(100):
                if seen:
                    break
                await asyncio.sleep(0.02)
            callback = seen[0]["body"]["callback"]
            assert callback["url"].startswith(
                "https://flow-ingress.example:8443/provider/v1/callbacks/"
            )
            # p1 is no OIDC resource: no run token reaches it (SE-93, ADR 0056).
            assert seen[0]["auth"] is None
            cb_id = callback["url"].rsplit("/", 1)[1]
            await r.actions.callback(
                cb_id, callback["token"], "p1", {"status": "succeeded", "output": {"n": 2}}
            )
            with pytest.raises(ing.ConflictError):
                await r.actions.callback(cb_id, callback["token"], "p1", {"status": "succeeded"})
            await worker.idle()
            view = await r.env.layer.run(run_id)
            assert (view.state, view.steps[0].output) == ("succeeded", {"n": 2})

    run(body())


async def _edge_instance(r: Rig, name: str) -> ing.Instance:
    ingress = ing.PgIngress(r.env.pool, b"k" * 32)
    digest = manifest_digest(_manifest(name, retry="at_most_once"))
    session = await ingress.open_session(name, "device-1", digest, ["v1alpha"])
    return await ingress.authenticate(session.token)


def test_back_channel_job_is_answered(dsn: str, tmp_path: Path, evaluator: Evaluator) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.registry.register(_manifest("edge", retry="at_most_once"))
            await r.registry.set_reach("edge", "back_channel")
            inst = await _edge_instance(r, "edge")
            run_id = await r.start(_send("edge"))
            worker = await r.worker()
            await worker.round()
            jobs = await r.actions.fetch(inst, 5, wait_s=5)
            assert [j.action for j in jobs] == ["send"]
            assert jobs[0].call["input"] == {"n": 1}
            await r.actions.answer(inst, jobs[0].id, {"status": "succeeded", "output": {"ok": 1}})
            await worker.idle()
            assert await r.state(run_id) == "succeeded"

    run(body())


def test_back_channel_at_most_once_lost_after_fetch_goes_to_review(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    # AR-61: the device breaks off after fetching an at_most_once job.
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.registry.register(_manifest("edge", retry="at_most_once"))
            await r.registry.set_reach("edge", "back_channel")
            inst = await _edge_instance(r, "edge")
            run_id = await r.start(_send("edge"))
            worker = await r.worker()
            await worker.round()
            assert len(await r.actions.fetch(inst, 5, wait_s=5)) == 1
            await r.env.pool.execute(
                "UPDATE flow_providers.instances SET disturbed = true WHERE id = $1", inst.id
            )
            await worker.idle()
            assert await r.state(run_id) == "needs_review"

    run(body())


def test_back_channel_job_not_fetched_fails_with_provider_unavailable(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.registry.register(_manifest("edge"))
            await r.registry.set_reach("edge", "back_channel")
            run_id = await r.start(_send("edge"))
            worker = await r.worker()
            await worker.round()
            await asyncio.sleep(0.3)
            await r.env.pool.execute(
                "UPDATE flow_providers.action_jobs SET fetch_by = clock_timestamp()"
            )
            await worker.idle()
            view = await r.env.layer.run(run_id)
            assert view.state == "failed"
            assert view.steps[0].error == {
                "class": "permanent",
                "detail": {"class": "provider_unavailable"},
            }

    run(body())


def test_planned_stop_drains_without_review(dsn: str, tmp_path: Path, evaluator: Evaluator) -> None:  # noqa: F811
    # OP-20 / B-07 part: SIGTERM during a running call; the call finishes and is reported.
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            started = asyncio.Event()

            async def slow(request: Request) -> JSONResponse:
                started.set()
                await asyncio.sleep(0.8)
                return JSONResponse({"status": "succeeded", "output": {"slow": True}})

            app = Starlette(routes=[Route("/v1/actions/send", slow, methods=["POST"])])
            url = await r.provider("p1", app)
            await r.registry.register(_manifest("p1", retry="at_most_once"), endpoint=url)
            ids = [await r.start(_send("p1"), {"id": f"e-{i}", "data": {}}) for i in range(3)]
            worker = await r.worker()
            stop = asyncio.Event()
            running = asyncio.create_task(worker.run(stop, drain_s=10))
            await started.wait()
            stop.set()  # SIGTERM
            await running
            states = [await r.state(i) for i in ids]
            assert "needs_review" not in states
            assert states.count("succeeded") >= 1
            assert await r.env.leased() == 0

    run(body())


def test_heartbeat_abort_on_kill_switch(dsn: str, tmp_path: Path, evaluator: Evaluator) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            started = asyncio.Event()

            async def hang(request: Request) -> JSONResponse:
                started.set()
                await asyncio.sleep(30)
                return JSONResponse({"status": "succeeded"})  # pragma: no cover

            url = await r.provider(
                "p1", Starlette(routes=[Route("/v1/actions/send", hang, methods=["POST"])])
            )
            await r.registry.register(_manifest("p1", retry="at_most_once"), endpoint=url)
            run_id = await r.start(_send("p1"))
            worker = await r.worker()
            await worker.round()
            await started.wait()
            await r.env.layer.set_kill_switch("provider:p1", True, reason="t", actor="op")
            await asyncio.wait_for(worker.idle(), 10)
            assert await r.state(run_id) == "needs_review"  # ADR 0028: aborted at_most_once

    run(body())


def test_compensation_runs_on_the_remote_worker(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            calls: list[str] = []

            def handler(name: str, ok: bool) -> Any:
                async def h(request: Request) -> JSONResponse:
                    calls.append(name)
                    if ok:
                        return JSONResponse({"status": "succeeded", "output": {"id": name}})
                    return JSONResponse({"status": "failed", "error": {"class": "permanent"}})

                return h

            app = Starlette(
                routes=[
                    Route("/v1/actions/book", handler("book", True), methods=["POST"]),
                    Route("/v1/actions/cancel", handler("cancel", True), methods=["POST"]),
                    Route("/v1/actions/ship", handler("ship", False), methods=["POST"]),
                ]
            )
            url = await r.provider("erp", app)
            manifest = _manifest("erp", "book")
            for extra in ("cancel", "ship"):
                manifest["spec"]["actions"].append(
                    {**manifest["spec"]["actions"][0], "name": extra}
                )
            await r.registry.register(manifest, endpoint=url)
            text = definition(
                """
- id: book
  type: erp/book@1
  connection: c1
  input: {n: 1}
  compensate:
    - {id: undo, type: erp/cancel@1, connection: c1, input: {ref: "${steps.book.output.id}"}}
- {id: ship, type: erp/ship@1, connection: c1}
"""
            )
            run_id = await r.start(text)
            worker = await r.worker()
            final = await r.until(worker, run_id, {"compensated", "compensation_failed", "failed"})
            assert final == "compensated"
            assert calls == ["book", "ship", "cancel"]
            assert await r.env.compensation_marks(run_id, "ok") == 1

    run(body())


def test_access_log_per_step_without_payload(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    # SE-61, T-55: a marker in the arguments and the output of a step is in
    # no row of the access log; the person is a pseudonym.
    marker = "MARKER-55-b81e"
    text = definition(
        f"""
- id: write
  type: files/write_file@1
  connection: share
  input: {{path: "out/m.txt", text: "{marker}"}}
"""
    )

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            workflow = r.interp.load(text)
            start = dataclasses.replace(
                r.interp.run_start(
                    workflow, {"id": "e-1", "data": {"note": marker}}, trigger="manual"
                ),
                started_by="P-anna",
            )
            run_id = await r.env.layer.start(start)
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            rows = await r.env.rows("SELECT * FROM flow_gov.access_log")
            assert len(rows) == 1
            row = dict(rows[0])
            assert row["person"] == PSEUDONYMS.of("P-anna")
            assert (row["workflow"], row["step_id"], row["attempt"]) == (workflow.name, "write", 1)
            assert row["scope"] == "files/write_file@1"
            assert (row["decision"], row["outcome"]) == ("allow", "ok")
            assert row["argument_hash"].startswith("sha256:")
            assert row["duration_ms"] is not None
            assert row["size_bytes"] > 0
            assert marker not in repr(row)
            assert "P-anna" not in repr(row)
            # P-20: rows past the period are folded into daily counts.
            log = AccessLog(r.env.pool, PSEUDONYMS)
            assert await log.expire() == 0
            await r.env.sql("UPDATE flow_gov.access_log SET at = at - interval '91 days'")
            assert await log.expire() == 1
            daily = await r.env.rows("SELECT * FROM flow_gov.access_daily")
            assert [(d["steps"], d["outcome"]) for d in daily] == [(1, "ok")]
            assert await r.env.val("SELECT count(*) FROM flow_gov.access_log") == 0

    run(body())


def test_a_write_to_a_target_gives_one_caller_row_in_the_stack(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    # FLO-52-A1, PLT-19-A1: the write of a step is one row of Flow as the
    # caller, with target, capability, effect and result and the correlation
    # id of the run; no argument and no output.
    marker = "MARKER-72-c4d1"
    text = definition(
        f"""
- id: write
  type: files/write_file@1
  connection: share
  input: {{path: "out/m.txt", text: "{marker}"}}
"""
    )

    async def body() -> None:
        platform_audit.configure({"PAPAIA_MODE": "suite"}, program="flow-control")
        try:
            async with rig(dsn, tmp_path, evaluator) as r:
                root = tmp_path / "share"
                root.mkdir()
                url = await r.provider("files", files.create_app(root))
                await r.registry.register(files.MANIFEST, endpoint=url)
                workflow = r.interp.load(text)
                start = dataclasses.replace(
                    r.interp.run_start(workflow, {"id": "e-1", "data": {}}, trigger="manual"),
                    correlation_id="run-72-c",
                )
                run_id = await r.env.layer.start(start)
                await r.env.sql("DELETE FROM audit_outbox")
                worker = await r.worker()
                assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
                bodies = await r.env.rows("SELECT body FROM audit_outbox")
                rows = [json.loads(b["body"]) for b in bodies]
                assert len(rows) == 1
                row = rows[0]
                assert (row["operation"], row["role"], row["effect"]) == (
                    "step.call",
                    "caller",
                    "write",
                )
                assert row["object_ref"] == {"type": "target", "id": "files"}
                assert (row["catalog_id"], row["result"]) == ("files.write_file", "allowed")
                assert row["correlation_id"] == "run-72-c"
                assert row["context"] == {"run": str(run_id), "step": "write"}
                assert marker not in json.dumps(row)
        finally:
            platform_audit.reset()

    run(body())


def test_provider_that_is_not_accepted_gets_no_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """ADR 0050: a proposed provider is not called before a reviewer approves it."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url, state="proposed")
            run_id = await r.start(WRITE)
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "failed"
            assert not (root / "out").exists()

    run(body())


def test_step_over_a_connection_of_another_provider_is_refused_at_the_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """SE-16 rule 7, SE-58: the connection in force must be bound to the
    provider the step calls; else no call, the step fails with
    ``connection`` and the access log records the denial."""
    bound: dict[str, ConnectionBinding] = {
        "share": ConnectionBinding("share", "sql@1", "db", provider="sql", effect="write")
    }

    async def in_force() -> dict[str, ConnectionBinding]:
        return bound

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator, connections=in_force) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            run_id = await r.start(WRITE)
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "failed"
            assert not (root / "out").exists()
            view = await r.env.layer.run(run_id)
            assert view.steps[0].error == {"class": "permanent", "detail": {"class": "connection"}}
            row = await r.env.pool.fetchrow(
                "SELECT decision, reason_code FROM flow_gov.access_log WHERE run_id = $1", run_id
            )
            assert (row["decision"], row["reason_code"]) == ("deny", "connection")
            # Bound to the provider of the step: the call goes out.
            bound["share"] = ConnectionBinding("share", "files@1", "nas", provider="files")
            run_id = await r.start(WRITE)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            # Not in force at all: refused as well.
            bound.clear()
            run_id = await r.start(WRITE)
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "failed"

    run(body())


SUB_CHILD = definition(
    """
- id: done
  type: end@1
  outcome: succeeded
""",
    name="sub-child",
)


@dataclasses.dataclass
class _ActiveChild:
    """The one active deployment a subflow step pins."""

    digest: str

    async def by_digest(self, digest: str, *, active: bool = False) -> dict[str, Any] | None:
        if digest != self.digest:
            return None
        return {"definition": SUB_CHILD, "lock": None, "legacy": False}


def test_subflow_start_is_executed_by_flow_control_not_handed_out(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """ADR 0064: the claim of a subflow start never reaches a worker;
    flow-control starts the child and reports the step itself."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            child_digest = r.interp.load(SUB_CHILD).digest
            r.protocol.subflows = Subflows(
                r.env.pool,
                r.env.layer,
                _ActiveChild(child_digest),  # type: ignore[arg-type]
                r.interp,
            )
            parent_text = definition(
                f"""
- {{id: sub, type: subflow@1, digest: "{child_digest}", input: {{n: 1}}}}
""",
                name="sub-parent",
            )
            parent_run = await r.start(parent_text)
            worker = await r.worker()
            handed = 0
            for _ in range(50):
                handed += await worker.round()
                view = await r.env.layer.run(parent_run)
                if view.wait_reason == "signal":
                    break
                await asyncio.sleep(0.02)
            assert (await r.env.layer.run(parent_run)).wait_reason == "signal"
            assert handed == 0  # no claim reached the worker
            child_run = await r.env.pool.fetchval(
                "SELECT child_run FROM flow_api.subflows WHERE parent_run = $1", parent_run
            )
            assert (await r.env.layer.run(child_run)).state == "succeeded"
            assert await r.protocol.subflows.deliver() == 1
            assert await r.until(worker, parent_run, {"succeeded", "failed"}) == "succeeded"

    run(body())


def test_batch_start_is_executed_by_flow_control_not_handed_out(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """ADR 0078: the claim of a batch start never reaches a worker;
    flow-control loads the rows, runs the chunks and wakes the step."""

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            batches = Batches(r.env.pool, r.env.layer, r.interp)
            r.protocol.batches = batches
            text = definition(
                """
- id: rows
  type: batch@1
  items: "${trigger.data.rows}"
  size: 2
  steps:
    - {id: double, type: set@1, values: {n: "${item.n * 2}"}}
""",
                name="mass",
            )
            rows = [{"n": i} for i in range(5)]
            run_id = await r.start(text, {"id": "e-1", "data": {"rows": rows}})
            worker = await r.worker()
            handed = 0
            for _ in range(50):
                handed += await worker.round()
                if (await r.env.layer.run(run_id)).wait_reason == "signal":
                    break
                await asyncio.sleep(0.02)
            assert (await r.env.layer.run(run_id)).wait_reason == "signal"
            assert handed == 0  # no claim reached the worker
            for _ in range(5):
                await batches.advance()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            (step,) = [s for s in (await r.env.layer.run(run_id)).steps if s.id == "rows"]
            assert step.output["output"]["processed"] == 5

    run(body())


def _recording_provider(seen: list[dict[str, Any]]) -> Starlette:
    async def send(request: Request) -> JSONResponse:
        seen.append(await request.json())
        return JSONResponse({"status": "succeeded", "output": {"ok": True}})

    return Starlette(routes=[Route("/v1/actions/send", send, methods=["POST"])])


READS = definition(
    """
- id: send
  type: p1/send@1
  input: {artifact: "${trigger.data.art}", n: 1}
"""
)


def test_an_artifact_of_the_run_is_handed_over_with_a_token(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    # ADR 0096: the call that goes out carries a fetch token; the stored run
    # does not, and an artifact of another run is never handed over.
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            seen: list[dict[str, Any]] = []
            url = await r.provider("p1", _recording_provider(seen))
            await r.registry.register(_manifest("p1"), endpoint=url)
            data = b"%PDF-1"
            digest = "sha256:" + hashlib.sha256(data).hexdigest()

            async def artifact(ref: str, execution: str) -> None:
                await r.env.pool.execute(
                    "INSERT INTO flow_providers.artifacts (ref, provider, execution, data, size,"
                    " sha256, media_type, expires_at) VALUES ($1, 'p1', $2, $3, $4, $5,"
                    " 'application/pdf', clock_timestamp() + interval '1 hour')",
                    ref,
                    execution,
                    data,
                    len(data),
                    digest,
                )

            own_ref, foreign_ref = "art_" + "a" * 32, "art_" + "b" * 32
            art = {"ref": own_ref, "sha256": digest, "size": len(data)}
            run_id = await r.start(READS, {"id": "e-1", "data": {"art": art}})
            await artifact(own_ref, f"{run_id}:fetch:1")
            other = await r.start(
                READS, {"id": "e-2", "data": {"art": {**art, "ref": foreign_ref}}}
            )
            await artifact(foreign_ref, f"{run_id + 1000}:fetch:1")
            worker = await r.worker()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert await r.until(worker, other, {"succeeded", "failed"}) == "failed"
            assert len(seen) == 1  # the foreign artifact never left flow-control
            token = seen[0]["input"]["artifact"]["token"]
            ingress = ing.PgIngress(r.env.pool, b"k" * 32)  # the key of the rig
            assert await ingress.get_artifact(own_ref, token) == (data, "application/pdf")
            view = await r.env.layer.run(run_id)
            stored = json.dumps(dataclasses.asdict(view), default=str)
            stored += json.dumps(await r.env.layer.audit(run_id), default=str)
            assert own_ref in stored and token not in stored
            failed = await r.env.layer.run(other)
            assert failed.steps[0].error == {
                "class": "permanent",
                "detail": {"class": "artifact_not_of_run"},
            }

    run(body())
