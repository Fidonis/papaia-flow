"""The context of the run in the call of a provider that declares it (ADR 0230).

The provider under test checks every block against the contract. Most tests need
``FLOW_TEST_DSN`` (``make test-db``): steps run through the worker protocol
with a remote worker of the rig, over mTLS.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from api_support import reset_access, reset_api
from contract_support import KEY, ContractEnv, event
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import Rig, rig
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from papaia_flow_contract.admin import Catalog, replayed_event
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Binding, Target, build_free
from papaia_flow_contract.spec import (
    declares_run_context,
    manifest_digest,
    manifest_errors,
    run_context_valid,
)
from papaia_flow_definition.validator import ValidatorSettings
from papaia_flow_engine.run_identity import RunIdentity, for_run
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_sdk.app import provider_app
from papaia_flow_services import run_context
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.batches import Batches
from papaia_flow_services.capability_approval import hashes, unapproved
from papaia_flow_services.governance import argument_hash
from papaia_flow_services.provider_host import SHIPPED
from papaia_flow_services.recovery import retry_start
from papaia_flow_services.run_context import UnsettledError
from papaia_flow_services.subflows import Subflows

DONE = {"succeeded", "failed", "compensated", "compensation_failed"}
ANNA = "5f0c1e2a-1111-4222-8333-944455556666"
BEN = "6a1d2f3b-2222-4333-8444-a55566667777"
ACCOUNT = "svc-flow-ops"

STEP = """
- id: reply
  type: desk/reply@1
  input: {text: "${trigger.data.text}"}
"""
SERVICE = definition(STEP)
CALLER = SERVICE.replace("{mode: service, identity: svc-flow-ops}", "{mode: caller}")
OWNER = SERVICE.replace("{mode: service, identity: svc-flow-ops}", "{mode: owner}")


def _action(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"en": name},
        "effect": "send",
        "retry": "safe",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "errors": ["permanent"],
    }


def _manifest(*, declares: bool = True) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "endpoint": {"base_path": "/v1"},
        "triggers": [
            {
                "name": "tick",
                "version": 1,
                "title": {"en": "Message"},
                "delivery": "stream",
                "guarantee": "at_least_once",
                "replay": "source",
                "config_schema": {"type": "object"},
                "events": [{"type": "x.demo.tick.v1"}],
                "trust": "untrusted",
            }
        ],
        "actions": [_action("reply"), _action("undo")],
    }
    if declares:
        spec["run_context"] = True
    return {
        "apiVersion": "provider.flow.papaia/v1alpha",
        "kind": "Provider",
        "metadata": {
            "name": "desk",
            "vendor": "example",
            "version": "1.0.0",
            "license": "MIT",
            "contract": "v1alpha",
        },
        "spec": spec,
    }


class Desk:
    """The provider: keeps every call that reached an action."""

    def __init__(self, manifest: dict[str, Any] | None = None, *, sdk: bool = False) -> None:
        self.manifest = manifest or _manifest()
        self.sdk = sdk
        self.calls: list[dict[str, Any]] = []
        self.fail = False

    async def _reply(self, data: Any, call: dict[str, Any]) -> Any:
        self.calls.append(call)
        return {"sent": True}

    async def _plain(self, request: Request) -> JSONResponse:
        call = await request.json()
        self.calls.append(call)
        if declares_run_context(self.manifest) and not run_context_valid(call.get("run_context")):
            return JSONResponse({"status": "failed", "error": {"class": "auth"}})
        if self.fail:
            return JSONResponse({"status": "failed", "error": {"class": "permanent"}})
        return JSONResponse({"status": "succeeded", "output": {"sent": True}})

    def app(self) -> Any:
        if self.sdk:
            return provider_app(self.manifest, actions={"reply": self._reply, "undo": self._reply})
        # The SDK answers a repeated key from memory, also a failed one; a
        # continued step repeats its key, so these tests answer by themselves.
        return Starlette(routes=[Route("/v1/actions/{name}", self._plain, methods=["POST"])])

    @property
    def blocks(self) -> list[Any]:
        return [c.get("run_context") for c in self.calls]


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


async def _serve(r: Rig, desk: Desk) -> str:
    url = await r.provider("desk", desk.app())
    await r.registry.register(desk.manifest, endpoint=url)
    return url


def _message(text: Any = "hello", ident: str = "m-1") -> dict[str, Any]:
    return {"id": ident, "source": "urn:x", "data": {"text": text}}


class Custody:
    """The custody of subject tokens: every section is open."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()

    async def admits(self, run_id: int, deadline: Any) -> bool:
        return True


async def _persons(r: Rig) -> AccessStore:
    """Runs as the caller, with the hand-overs flow-control asks for."""
    await reset_access(r.env.dsn)
    store = AccessStore(r.env.pool)
    r.protocol.vault = Custody()  # type: ignore[assignment]
    r.protocol.run_holder = store.run_holder
    return store


async def _as_caller(r: Rig, person: str = ANNA) -> int:
    start = r.interp.run_start(
        r.interp.load(CALLER), _message(), trigger="manual", started_by=person
    )
    return await r.env.layer.start(start)


async def _bound(
    r: Rig, text: str, *, owner: str = "", provider: str = "desk", sub: str = "probe.start"
) -> tuple[ContractEnv, Consumer]:
    """``text`` subscribed to the messages of ``provider``."""
    workflow = r.interp.load(text, owner=owner)
    await r.registry.bind(
        Binding(
            id=sub,
            provider=provider,
            trigger="tick",
            workflow=workflow.name,
            folder=workflow.folder,
            deployment_digest=workflow.digest,
            config={},
            source=f"urn:demo:{sub}",
        )
    )

    async def identify(_sub: str, _digest: str) -> RunIdentity:
        if owner:
            return for_run("event", "owner", owner=owner)
        return for_run("event", "service", service_account=ACCOUNT)

    async def ready(_person: str, _workflow: str) -> bool:
        return True

    consumer = Consumer(r.env.pool, r.env.layer, identify=identify, owner_ready=ready)
    digest = manifest_digest((await r.registry.target(provider)).manifest)
    return ContractEnv(r.env, PgIngress(r.env.pool, KEY), r.registry, digest), consumer


async def _deliver(
    c: ContractEnv, *idents: str, provider: str = "desk", sub_id: str = "probe.start"
) -> None:
    inst = await c.instance(provider=provider)
    await c.ingress.subscriptions(inst)
    await c.registry.assign_leases()
    (sub,) = (await c.ingress.subscriptions(inst)).subscriptions
    events = [event(i, source=f"urn:demo:{sub_id}", data={"text": f"text of {i}"}) for i in idents]
    result = await c.ingress.deliver(inst, sub.id, sub.epoch, events, None)
    assert [r.status for r in result.results] == ["accepted"] * len(idents), result


def _event(ident: str, provider: str = "desk", sub: str = "probe.start") -> dict[str, str]:
    return {
        "origin": f"provider:{provider}",
        "provider": provider,
        "type": "x.demo.tick.v1",
        "subscription": sub,
        "id": ident,
    }


async def _latest(r: Rig) -> int:
    return max(x.run_id for x in await r.env.layer.runs())


# -- the block per identity --------------------------------------------------------------


def test_a_run_under_a_service_account_names_workflow_version_account_and_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk(sdk=True)
            await _serve(r, desk)
            run_id = await r.start(SERVICE, _message())
            assert await r.until(await r.worker(), run_id, DONE) == "succeeded"
            view = await r.env.layer.run(run_id)
            assert desk.blocks == [
                {
                    "workflow": "probe",
                    "version": view.deployment_digest,
                    "identity": {"kind": "service", "subject": ACCOUNT},
                    "run": run_id,
                    "first_run": run_id,
                    # Started by hand: the input looks like an event, and no
                    # event of a subscription started the run.
                    "test": False,
                }
            ]

    run(body())


def test_a_run_as_the_caller_names_the_person_and_only_the_provider_learns_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await _persons(r)
            desk = Desk()
            await _serve(r, desk)
            run_id = await _as_caller(r)
            assert await r.until(await r.worker(), run_id, DONE) == "succeeded"
            assert desk.blocks[0]["identity"] == {"kind": "person", "subject": ANNA}
            # A failing call and a refused one name nobody either.
            desk.fail = True
            failed = await _as_caller(r)
            assert await r.until(await r.worker(name="w2"), failed, DONE) == "failed"
            (step,) = (await r.env.layer.run(failed)).steps
            assert ANNA not in json.dumps(step.error)
            # SE-61: the access log hashes the arguments of the step, without the block.
            rows = await r.env.pool.fetch("SELECT * FROM flow_gov.access_log")
            assert rows and {row["argument_hash"] for row in rows} == {
                argument_hash({"input": {"text": "hello"}})
            }

    with caplog.at_level(logging.DEBUG):
        run(body())
    assert ANNA not in caplog.text


def test_a_run_as_the_owner_started_by_an_event_names_owner_subscription_and_event(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            r.interp.validation = ValidatorSettings(delegated_person_runs=True)
            desk = Desk()
            await _serve(r, desk)
            contract, consumer = await _bound(r, OWNER, owner=ANNA)
            await _deliver(contract, "m-7")
            assert await consumer.run_once() == 1
            run_id = await _latest(r)
            assert await r.until(await r.worker(), run_id, DONE) == "succeeded"
            (block,) = desk.blocks
            assert block["identity"] == {"kind": "person", "subject": ANNA}
            assert block["event"] == _event("m-7")

    run(body())


# -- event, schedule, chain ----------------------------------------------------------------


def test_the_event_stays_with_the_chain_and_a_run_from_the_start_has_none(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            desk.fail = True
            await _serve(r, desk)
            contract, consumer = await _bound(r, SERVICE)
            await _deliver(contract, "m-1", "m-2")
            assert await consumer.run_once() == 2
            worker = await r.worker()
            first, other = sorted(x.run_id for x in await r.env.layer.runs())
            for one in (first, other):
                assert await r.until(worker, one, DONE) == "failed"
            begun = _event("m-1")
            assert {b["run"]: b["event"]["id"] for b in desk.blocks} == {first: "m-1", other: "m-2"}
            assert all(b["first_run"] == b["run"] for b in desk.blocks)

            # Continued at the failed step, twice: the first run of the chain
            # and its event stay (ADR 0116).
            second = await r.env.layer.resume(first, started_by=BEN)
            assert await r.until(worker, second, DONE) == "failed"
            third = await r.env.layer.resume(second, started_by=BEN)
            desk.fail = False
            assert await r.until(worker, third, DONE) == "succeeded"
            for run_id, block in zip((second, third), desk.blocks[-2:], strict=True):
                assert (block["run"], block["first_run"]) == (run_id, first)
                assert block["event"] == begun
                # A service run keeps its account, whoever continues it.
                assert block["identity"] == {"kind": "service", "subject": ACCOUNT}

            # From the start again: a person starts a new run with a copy of
            # the input. It is a chain of its own, and no event started it.
            view = await r.env.layer.run(first)
            assert view.input["id"] == "m-1"
            again = await r.env.layer.start(retry_start(view, BEN))
            assert await r.until(worker, again, DONE) == "succeeded"
            assert (desk.blocks[-1]["run"], desk.blocks[-1]["first_run"]) == (again, again)
            assert "event" not in desk.blocks[-1]

    run(body())


def test_the_same_event_id_of_another_provider_is_another_event(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The sender chooses the id of an event: a workflow subscribed to
    ``other`` gets an event with the id of a message of ``desk``. The provider
    of the event tells the two apart, also after the subscription was moved."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            other = _manifest(declares=False)
            other["metadata"]["name"] = "other"
            await r.registry.register(other, endpoint="https://127.0.0.1:9")
            evil = definition(STEP, name="evil")
            contract, consumer = await _bound(r, evil, provider="other", sub="evil.start")
            await _deliver(contract, "m-1", "m-2", provider="other", sub_id="evil.start")
            assert await consumer.run_once(limit=1) == 1
            worker = await r.worker()
            assert await r.until(worker, await _latest(r), DONE) == "succeeded"
            # The author binds the same trigger to ``desk`` while an accepted
            # event of ``other`` still waits for its run.
            workflow = r.interp.load(evil)
            await r.registry.sync_workflow(
                "evil",
                [
                    Binding(
                        id="evil.start",
                        provider="desk",
                        trigger="tick",
                        workflow="evil",
                        folder=workflow.folder,
                        deployment_digest=workflow.digest,
                        config={},
                        source="urn:demo:evil.start",
                    )
                ],
            )
            assert await consumer.run_once() == 1
            assert await r.until(worker, await _latest(r), DONE) == "succeeded"
            assert [b["event"] for b in desk.blocks] == [
                _event("m-1", "other", "evil.start"),
                _event("m-2", "other", "evil.start"),
            ]
            # An event accepted before its origin was recorded states nothing.
            await r.env.pool.execute("UPDATE flow_providers.events SET origin = NULL")
            again = await r.env.layer.start(
                await Catalog(r.env.pool).replay_start(1, identify=consumer.identify)
            )
            assert await r.until(worker, again, DONE) == "failed"
            (step,) = (await r.env.layer.run(again)).steps
            assert step.error["detail"]["class"] == "run_context"

    run(body())


def test_an_effect_is_not_repeated_when_another_person_continues_the_run(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The step keeps its idempotency key (ADR 0116), and the SDK finds the
    answer of the chain although the run now acts as someone else."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await _persons(r)
            desk = Desk(sdk=True)
            app, lost = desk.app(), [True]

            async def losing(scope: Any, receive: Any, send: Any) -> None:
                """The action ran, and its first answer does not arrive."""
                if scope["type"] != "http" or not lost:
                    await app(scope, receive, send)
                    return
                lost.clear()

                async def drop(message: Any) -> None:
                    return None

                await app(scope, receive, drop)
                await JSONResponse({}, 400)(scope, receive, send)

            url = await r.provider("desk", losing)
            await r.registry.register(desk.manifest, endpoint=url)
            worker = await r.worker()
            first = await _as_caller(r, ANNA)
            assert await r.until(worker, first, DONE) == "failed"
            second = await r.env.layer.resume(first, started_by=BEN)
            assert await r.until(worker, second, DONE) == "succeeded"
            assert len(desk.calls) == 1

    run(body())


def test_a_person_who_continues_a_run_is_named_not_the_one_who_started_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await _persons(r)
            desk = Desk()
            desk.fail = True
            await _serve(r, desk)
            worker = await r.worker()
            first = await _as_caller(r, ANNA)
            assert await r.until(worker, first, DONE) == "failed"
            desk.fail = False
            second = await r.env.layer.resume(first, started_by=BEN)
            assert await r.until(worker, second, DONE) == "succeeded"
            block = desk.blocks[-1]
            assert block["identity"] == {"kind": "person", "subject": BEN}
            assert (block["run"], block["first_run"]) == (second, first)

    run(body())


def test_a_replayed_event_is_the_event_of_the_new_run_from_its_first_step(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The start key names the event, so a step claimed before the replay is
    recorded knows it; a run replayed before the key existed uses the record."""

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            contract, consumer = await _bound(r, SERVICE)
            await _deliver(contract, "m-1")
            await consumer.run_once()
            worker = await r.worker()
            assert await r.until(worker, await _latest(r), DONE) == "succeeded"
            catalog = Catalog(r.env.pool)
            (listed,) = await catalog.events("probe.start")
            seq = listed["sequence"]
            start = await catalog.replay_start(seq, identify=consumer.identify)
            assert replayed_event(start.start_key) == seq
            unrecorded = await r.env.layer.start(start)
            assert await r.until(worker, unrecorded, DONE) == "succeeded"
            earlier = await r.env.layer.start(dataclasses.replace(start, start_key=None))
            await catalog.record_replay(seq, earlier)
            assert await r.until(worker, earlier, DONE) == "succeeded"
            assert [b["event"]["id"] for b in desk.blocks] == ["m-1"] * 3
            assert desk.blocks[1]["first_run"] == unrecorded
            assert (await catalog.replay_start(seq)).start_key != start.start_key

    run(body())


def test_a_scheduled_run_without_an_event_of_a_subscription_names_none(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            workflow = r.interp.load(SERVICE)
            run_id = await r.env.layer.start(
                r.interp.run_start(workflow, _message(), trigger="schedule")
            )
            assert await r.until(await r.worker(), run_id, DONE) == "succeeded"
            assert "event" not in desk.blocks[0]

    run(body())


# -- runs started by runs --------------------------------------------------------------------


def test_a_subflow_is_a_run_of_its_own_with_its_own_chain(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    child = definition(STEP, name="child").replace(ACCOUNT, "svc-flow-child")

    class Active:
        async def by_digest(self, digest: str, *, active: bool = False) -> dict[str, Any]:
            return {"definition": child, "lock": None, "legacy": False}

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            digest = r.interp.load(child).digest
            r.protocol.subflows = Subflows(
                r.env.pool,
                r.env.layer,
                Active(),  # type: ignore[arg-type]
                r.interp,
            )
            parent = await r.start(
                definition(
                    f'- {{id: sub, type: subflow@1, digest: "{digest}", input: {{text: hi}}}}',
                    name="parent",
                )
            )
            worker = await r.worker()
            for _ in range(100):
                await worker.round()
                await worker.idle()
                if desk.calls:
                    break
            (block,) = desk.blocks
            assert block["run"] == block["first_run"] != parent
            assert (block["workflow"], block["version"]) == ("child", digest)
            assert block["identity"]["subject"] == "svc-flow-child"
            assert "event" not in block

    run(body())


def test_a_chunk_of_a_batch_is_a_run_of_its_own_of_the_same_workflow(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    mass = definition(
        """
- id: rows
  type: batch@1
  items: "${trigger.data.rows}"
  size: 1
  steps:
    - {id: reply, type: desk/reply@1, input: {text: "${item.n}"}}
""",
        name="mass",
    )

    async def body() -> None:
        await reset_api(dsn)
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            batches = Batches(r.env.pool, r.env.layer, r.interp)
            r.protocol.batches = batches
            rows = [{"n": 1}, {"n": 2}]
            parent = await r.start(mass, {"id": "e-1", "data": {"rows": rows}})
            worker = await r.worker()
            for _ in range(100):
                await worker.round()
                await worker.idle()
                await batches.advance()
                if len(desk.calls) == len(rows):
                    break
            assert len({b["run"] for b in desk.blocks}) == len(rows)
            for block in desk.blocks:
                assert block["run"] == block["first_run"] != parent
                assert (block["workflow"], block["identity"]["subject"]) == ("mass", ACCOUNT)
                assert "event" not in block

    run(body())


# -- only where it is declared and approved ----------------------------------------------------


def test_an_undeclared_provider_gets_the_call_of_before(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            await r.registry.register(_manifest(declares=False), endpoint="https://127.0.0.1:9")
            await r.start(SERVICE, _message())
            (step,) = (await (await r.worker()).control.post("claim", {"slots": 1}))["claims"]
            assert sorted(step) == [
                "attempt",
                "call",
                "connection",
                "context",
                "deadline",
                "fence",
                "lease_until",
                "llm",
                "proof",
                "refused",
                "repeatability",
                "run_id",
                "step_id",
                "target",
                "token",
                "traceparent",
            ]

    run(body())


def test_a_new_declaration_waits_for_its_approval_and_halts_nothing(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            before = _manifest(declares=False)
            desk = Desk(before)
            url = await _serve(r, desk)
            worker = await r.worker()
            pinned = hashes(before)

            async def called() -> Any:
                # The start needs the lock file of a release (ADR 0066).
                run_id = await r.start(SERVICE, _message(), capabilities=pinned)
                (step,) = (await worker.control.post("claim", {"slots": 1}))["claims"]
                assert (step["run_id"], step["refused"]) == (run_id, None)
                return step.get("run_context")

            assert await called() is None
            await r.registry.register(
                _manifest(), endpoint=url, state="proposed", registered_by="adm1"
            )
            assert await called() is None  # the approved registration stays in force
            await r.registry.decide("desk", approve=True, actor="rev", reason="checked")
            assert (await called())["identity"]["subject"] == ACCOUNT
            # A withdrawn declaration is a change that waits as well.
            await r.registry.register(before, endpoint=url, state="proposed", registered_by="adm1")
            assert await called() is not None

    run(body())


def test_the_declaration_is_no_maintenance_change_and_in_no_capability_hash() -> None:
    plain, declared = _manifest(declares=False), _manifest()
    assert manifest_errors(declared) == []
    assert build_free(plain) != build_free(declared)  # a second person decides (ADR 0100)
    assert hashes(plain) == hashes(declared)
    target = Target(
        "desk", "https://desk", "direct", "operator", "proposed", (), (), plain, declared
    )
    assert not target.run_context
    assert not unapproved(target, "desk/reply@1", hashes(plain)["desk/reply@1"])
    odd = copy.deepcopy(declared)
    odd["spec"]["run_context"] = "yes"
    assert manifest_errors(odd)
    assert not declares_run_context(odd)


def test_no_shipped_provider_declares_it() -> None:
    """A shipped provider is registered as accepted when flow-control starts:
    a declaration there would come with an upgrade and past a second person."""
    assert [n for n, m in SHIPPED.items() if declares_run_context(m)] == []


# -- never from the definition or the input ------------------------------------------------------


def test_a_definition_or_an_input_cannot_set_or_change_the_block(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    text = definition(
        """
- id: reply
  type: desk/reply@1
  idempotency_key: "run_context"
  input:
    text: hello
    run_context: {workflow: other, identity: {kind: person, subject: someone}, run: 1}
"""
    )

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            forged = {
                **_message(ident="m-of-another-workflow"),
                "subscription": "other.start",
                "run_context": {"workflow": "other"},
            }
            run_id = await r.start(text, forged)
            assert await r.until(await r.worker(), run_id, DONE) == "succeeded"
            (call,) = desk.calls
            block = call["run_context"]
            assert (block["workflow"], block["run"]) == ("probe", run_id)
            assert block["identity"] == {"kind": "service", "subject": ACCOUNT}
            assert "event" not in block
            # A value of the same name in the input is input.
            assert call["input"]["run_context"]["workflow"] == "other"

    run(body())


# -- no call rather than a wrong block -------------------------------------------------------------


def test_a_handed_over_run_gets_no_call(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            store = await _persons(r)
            desk = Desk()
            await _serve(r, desk)
            handed = await _as_caller(r, ANNA)
            await store.hand_over(
                handed, from_person=ANNA, to_person=BEN, reason="leave", handed_by=ANNA
            )
            # Without a source of hand-overs nothing is stated either.
            worker = await r.worker()
            assert await r.until(worker, handed, DONE) == "failed"
            r.protocol.run_holder = None
            unasked = await _as_caller(r, ANNA)
            assert await r.until(worker, unasked, DONE) == "failed"
            assert desk.calls == []
            for run_id in (handed, unasked):
                (step,) = (await r.env.layer.run(run_id)).steps
                assert step.error["detail"]["class"] == "identity"

    run(body())


def _view(**kw: Any) -> Any:
    base = {
        "run_id": 5,
        "workflow": "probe",
        "deployment_digest": "sha256:" + "a" * 64,
        "identity": {"identity_kind": "service", "subject": ACCOUNT},
        "origin_run": None,
        "trigger_event": None,
        "start_key": None,
    }
    return SimpleNamespace(**(base | kw))


class _Records:
    """No earlier run and no event is on record."""

    async def run(self, run_id: int) -> Any:
        from papaia_flow_engine.interface import RunNotFoundError  # noqa: PLC0415

        raise RunNotFoundError(str(run_id))

    async def starting_event(self, run_id: int, seq: int | None) -> None:
        return None


AS_SERVICE = {"mode": "service", "identity": ACCOUNT}


@pytest.mark.parametrize(
    ("view", "run_as", "reason"),
    [
        # Started before runs carried an identity (ADR 0133).
        ({"identity": None}, AS_SERVICE, "identity"),
        # The service section of a run as a person, another account.
        (
            {"identity": {"identity_kind": "person", "subject": ANNA}},
            AS_SERVICE,
            "identity",
        ),
        ({}, {"mode": "service", "identity": "svc-flow-other"}, "identity"),
        # The first run of the chain, or the event of the run, is gone.
        ({"origin_run": 3}, AS_SERVICE, "run_context"),
        ({"trigger_event": 9}, AS_SERVICE, "run_context"),
    ],
)
def test_what_is_not_on_record_is_not_stated(
    view: dict[str, Any], run_as: dict[str, Any], reason: str
) -> None:
    records = _Records()
    with pytest.raises(UnsettledError) as refused:
        asyncio.run(run_context.of_run(_view(**view), run_as, records, records))
    assert refused.value.reason == reason
    assert ANNA not in str(refused.value)
    assert asyncio.run(run_context.of_run(_view(), AS_SERVICE, records, records))["run"] == 5


# -- the other ways of a call ----------------------------------------------------------------


def test_the_back_channel_and_a_compensation_carry_it(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    undone = definition(
        """
- id: reply
  type: desk/reply@1
  input: {text: a}
  compensate:
    - {id: back, type: desk/undo@1, input: {text: b}}
- {id: stop, type: end@1, outcome: failed}
"""
    )

    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            desk = Desk()
            await _serve(r, desk)
            worker = await r.worker()
            run_id = await r.start(undone)
            ends = {"compensated", "compensation_failed"}
            assert await r.until(worker, run_id, ends) == "compensated"
            assert [b["run"] for b in desk.blocks] == [run_id, run_id]

            await r.registry.set_reach("desk", "back_channel")
            digest = manifest_digest(desk.manifest)
            ingress = PgIngress(r.env.pool, KEY)
            session = await ingress.open_session("desk", "d1", digest, ["v1alpha"])
            inst = await ingress.authenticate(session.token)
            waiting = await r.start(SERVICE, _message())
            await worker.round()
            (job,) = await r.actions.fetch(inst, 5, wait_s=5)
            assert job.call["run_context"]["run"] == waiting
            await r.actions.answer(inst, job.id, {"status": "succeeded", "output": {}})
            await worker.idle()

    run(body())
