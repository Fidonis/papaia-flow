"""``artifact.put`` and ``artifact.get`` executed by flow-control, bound to the
run (ADR 0125, amending ADR 0096 and ADR 0121).

Needs ``FLOW_TEST_DSN`` (``make test-db``). Steps run through the worker
protocol with a remote worker of the rig; no provider is involved.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from contract_support import KEY, ContractEnv, manifest
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import Rig, rig

from papaia_flow_contract import artifact_holds
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Registry
from papaia_flow_engine.retry import Outcome
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.executors import Call
from papaia_flow_services import run_artifacts
from papaia_flow_services.run_artifacts import RunArtifacts

DONE = {"succeeded", "failed", "cancelled", "timed_out"}

KEEP = definition(
    """
- {id: put, type: artifact.put@1, name: note.txt, content: "hello ${trigger.data.who}"}
- {id: get, type: artifact.get@1, ref: "${steps.put.output.ref}"}
""",
    name="keep",
)
PEEK = definition(
    """
- {id: get, type: artifact.get@1, ref: "${trigger.data.ref}"}
""",
    name="peek",
)


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


def _sum(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _call(kind: str, config: Any, run_id: int = 7, step: str = "s", attempt: int = 1) -> Call:
    return Call(
        run_id=run_id,
        step_id=step,
        type=f"{kind}@1",
        config=config,
        idempotency_key=f"{run_id}/{step}/0",
        attempt=attempt,
        data_class="internal",
        run_as={"mode": "service", "identity": "svc-flow-ops"},
    )


async def _armed(r: Rig) -> RunArtifacts:
    store = RunArtifacts(r.env.pool, r.env.layer)
    r.protocol.artifacts = store
    return store


async def _outputs(r: Rig, run_id: int) -> dict[str, Any]:
    view = await r.env.layer.run(run_id)
    return {s.id: s.output for s in view.steps}


async def _error(r: Rig, run_id: int) -> Any:
    view = await r.env.layer.run(run_id)
    return next(s.error for s in view.steps if s.error)


def test_artifact_steps_run_in_flow_control_and_read_the_runs_own_artifact(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await _armed(r)
            worker = await r.worker()
            first = await r.start(KEEP, {"id": "e-1", "data": {"who": "Ada"}})
            assert await r.until(worker, first, DONE) == "succeeded"
            out = await _outputs(r, first)
            put, got = out["put"], out["get"]
            assert put["ref"].startswith("art_")
            assert put["sha256"] == _sum(b"hello Ada")
            assert (put["size"], put["media_type"], put["name"]) == (9, "text/plain", "note.txt")
            assert got["content"] == "hello Ada"
            # In the store of ADR 0096, bound to the execution of the put,
            # unreferenced: it keeps the expiry of an upload.
            row = await r.env.pool.fetchrow(
                "SELECT provider, execution, subscription, referenced, expires_at"
                " FROM flow_providers.artifacts WHERE ref = $1",
                put["ref"],
            )
            assert row["provider"] is None and row["subscription"] is None
            assert row["execution"] == f"{first}:put:1"
            assert not row["referenced"]
            assert row["expires_at"] > dt.datetime.now(dt.UTC) + dt.timedelta(hours=23)

            # Another run, even with the exact address and checksum, is refused.
            for ref in (put["ref"], {"ref": put["ref"], "sha256": put["sha256"]}):
                other = await r.start(PEEK, {"id": "e-2", "data": {"ref": ref}})
                assert await r.until(worker, other, DONE) == "failed"
                error = await _error(r, other)
                assert error["detail"]["class"] == "artifact_not_of_run"
                assert error["detail"]["code"] == "FLOW-ARTIFACT-NOT-OF-RUN"
                assert "content" not in error["detail"]

            # Erased with the run data like an upload of the run (ADR 0097).
            async def kept(_run: int) -> bool:
                return False

            assert await artifact_holds.release_run(r.env.pool, first, kept) == 1
            assert not await r.env.pool.fetchval(
                "SELECT count(*) FROM flow_providers.artifacts WHERE ref = $1", put["ref"]
            )

    run(body())


def test_a_run_continued_at_its_failed_step_reads_the_artifacts_of_its_chain(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await _armed(r)
            worker = await r.worker()
            first = await r.start(KEEP, {"id": "e-1", "data": {"who": "Grace"}})
            # One round: flow-control executes the put at the claim; the get is
            # planned after it and not taken in the same round.
            await worker.round()
            await worker.idle()
            assert set(await _outputs(r, first)) >= {"put"}
            assert (await _outputs(r, first)).get("get") is None
            await r.env.layer.cancel(first)
            second = await r.env.layer.resume(first)
            assert await r.until(worker, second, DONE) == "succeeded"
            out = await _outputs(r, second)
            # The put was replayed from the first run's record; the get of the
            # continued run reads the first run's artifact.
            assert out["get"]["content"] == "hello Grace"
            assert out["get"]["ref"] == (await _outputs(r, first))["put"]["ref"]
            # A full restart is a new chain: it puts its own artifact.
            third = await r.start(PEEK, {"id": "e-3", "data": {"ref": out["get"]["ref"]}})
            assert await r.until(worker, third, DONE) == "failed"

    run(body())


def test_the_rules_of_the_store_hold_for_reads(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def body() -> None:  # noqa: PLR0915 - one store, its rules in turn
        async with rig(dsn, tmp_path, evaluator) as r:
            store = await _armed(r)
            run_id = await r.start(PEEK, {"id": "e-1", "data": {"ref": "x"}})
            mine: dict[str, Any] = {"origin_run": None, "trigger": {}}

            async def put(config: Any, step: str = "p", attempt: int = 1) -> Any:
                call = _call("artifact.put", config, run_id, step, attempt)
                return await store.execute(call, **mine)

            async def get(ref: Any, rid: int = run_id, **kw: Any) -> Any:
                call = _call("artifact.get", {"ref": ref}, rid)
                return await store.execute(call, **{**mine, **kw})

            # JSON content is kept as JSON and read back as it was.
            doc = await put({"content": {"rows": [1, 2]}})
            assert doc.outcome is Outcome.OK
            assert doc.output["media_type"] == "application/json"
            assert (await get(doc.output["ref"])).output["content"] == {"rows": [1, 2]}
            # A repeated attempt of the same step with the same content is the
            # same artifact (flow-control may stop between write and report).
            again = await put({"content": {"rows": [1, 2]}}, attempt=2)
            assert again.output["ref"] == doc.output["ref"]
            # A checksum that does not match the reference is refused.
            wrong = await get({"ref": doc.output["ref"], "sha256": _sum(b"x")})
            assert wrong.output["class"] == "artifact_not_of_run"
            # Unknown and expired artifacts are refused like foreign ones.
            assert (await get("art_" + "0" * 32)).output["class"] == "artifact_not_of_run"
            await r.env.pool.execute(
                "UPDATE flow_providers.artifacts SET expires_at = clock_timestamp()"
                " - interval '1 second' WHERE ref = $1",
                doc.output["ref"],
            )
            assert (await get(doc.output["ref"])).output["class"] == "artifact_not_of_run"
            # Content changed in the store is refused on reading (AR-21).
            text = await put({"content": "plain"}, step="t")
            await r.env.pool.execute(
                "UPDATE flow_providers.artifacts SET data = 'other' WHERE ref = $1",
                text.output["ref"],
            )
            assert (await get(text.output["ref"])).output["class"] == "artifact_not_of_run"
            # A run that is not of the chain, and an unknown run, are refused.
            note = await put({"content": "note"}, step="n")
            assert (await get(note.output["ref"], rid=run_id + 1000)).output["class"] == (
                "artifact_not_of_run"
            )

            # Artifacts of the event that started the run belong to it;
            # another upload for the same subscription does not.
            registry = Registry(r.env.pool)
            c = ContractEnv(
                r.env, PgIngress(r.env.pool, KEY), registry, await registry.register(manifest())
            )
            await c.bind()
            inst, _ = await c.leased()
            named = await c.ingress.put_artifact(
                inst, b'{"a": 1}', _sum(b'{"a": 1}'), "application/json", subscription="s1"
            )
            unnamed = await c.ingress.put_artifact(
                inst, b"b", _sum(b"b"), "text/plain", subscription="s1"
            )
            event = {"flowsubscription": "s1", "flowartifacts": named.ref}
            assert (await get(named.ref, trigger=event)).output["content"] == {"a": 1}
            assert (await get(unnamed.ref, trigger=event)).output["class"] == (
                "artifact_not_of_run"
            )
            assert (await get(named.ref)).output["class"] == "artifact_not_of_run"

            # An upload of a provider for an execution of this run is the run's.
            until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=60)
            await PgActions(r.env.pool).grant_execution(inst.provider, f"{run_id}:fetch:1", until)
            pdf = await c.ingress.put_artifact(
                inst, b"%PDF-1", _sum(b"%PDF-1"), "application/pdf", execution=f"{run_id}:fetch:1"
            )
            # Binary content is not read into the run; it goes to a provider step.
            binary = await get(pdf.ref)
            assert binary.output["code"] == "FLOW-ARTIFACT-NOT-TEXT"

            # Bounds: GW-02 for a put, the inline bound for a read.
            monkeypatch.setattr(run_artifacts, "INLINE_MAX", 3)
            assert (await get(note.output["ref"])).output["code"] == "FLOW-ARTIFACT-TOO-LARGE"
            monkeypatch.setattr(run_artifacts, "PUT_MAX", 4)
            big = await put({"content": "too big"}, step="b")
            assert big.outcome is Outcome.PERMANENT
            assert big.output["code"] == "FLOW-ARTIFACT-TOO-LARGE"

    run(body())


def test_a_csv_for_excel_is_kept_with_the_bytes_of_its_byte_order_mark(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """Template A3 puts the text of csv_write with utf-8-sig: the store holds
    EF BB BF, not an escaped character, and the declared media type."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            store = await _armed(r)
            run_id = await r.start(PEEK, {"id": "e-1", "data": {"ref": "x"}})
            text = "﻿row;step;error\r\n1;Müller;x\r\n"
            call = _call("artifact.put", {"content": text, "media_type": "text/csv"}, run_id)
            put = await store.execute(call, origin_run=None, trigger={})
            assert put.outcome is Outcome.OK
            row = await r.env.pool.fetchrow(
                "SELECT data, media_type FROM flow_providers.artifacts WHERE ref = $1",
                put.output["ref"],
            )
            assert bytes(row["data"]).startswith(b"\xef\xbb\xbfrow;step;error\r\n1;M\xc3\xbcller")
            assert row["media_type"] == "text/csv"

    run(body())
