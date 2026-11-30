"""Leader loops of flow-control (AR-28, AR-53, GW-57) and the loading of definitions.

Needs ``FLOW_TEST_DSN`` (``make test-db``).
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from engine_support import DIGEST, dsn, event_identity, require_dsn, run  # noqa: F401
from interpreter_support import definition
from services_support import rig

from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.poller import Poller
from papaia_flow_contract.registry import Binding
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_providers import files
from papaia_flow_services.control import ControlLoops, register_shipped, trigger_filter
from papaia_flow_services.poller_service import ControlSink, RemotePoller
from papaia_flow_services.worker import ControlClient, ControlError


@pytest.fixture(scope="module")
def evaluator() -> Iterator[Evaluator]:
    require_dsn()  # skip before the expression helper starts
    ev = Evaluator()
    try:
        yield ev
    finally:
        ev.close()


def test_poller_polls_over_mtls_without_database_and_control_starts_runs(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            (root / "in").mkdir(parents=True)
            past = time.time() - 30
            for name in ("a.txt", "b.txt"):
                (root / "in" / name).write_text(name)
                os.utime(root / "in" / name, (past, past))
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            workflow = r.interp.load(
                definition("- {id: t, type: transform@1, output: {v: 1}}", name="inbox")
            )
            await r.registry.bind(
                Binding(
                    id="inbox",
                    provider="files",
                    trigger="new_file",
                    workflow=workflow.name,
                    folder=workflow.folder,
                    deployment_digest=workflow.digest,
                    config={"directory": "in", "settle_s": 0},
                    source="urn:papaia:files:inbox",
                )
            )
            # flow-poller: worker certificate of pool "poller", no database (ADR 0038).
            cert = r.ca.worker("poller", "p1")
            control = ControlClient(await r.client(cert, "service", r.control_url))
            poller = RemotePoller(
                control, Poller(ControlSink(control), await r.client(cert, "provider"))
            )
            assert await poller.round() == 2  # noqa: PLR2004
            assert await poller.round() == 0
            loops = ControlLoops(
                r.env.layer,
                r.registry,
                r.actions,
                Consumer(r.env.pool, r.env.layer, identify=event_identity),
            )
            released: list[int] = []

            async def restore_release() -> int:
                released.append(1)
                return 1

            loops.restore_release = restore_release

            async def erasure_parked() -> int:
                return 0

            loops.erasure_parked = erasure_parked
            first = await loops.tick()
            assert first["started"] == 2  # noqa: PLR2004
            assert first["purged"] >= 0
            # Runs a restore halted whose person granted again (ADR 0160).
            assert (first["restore_released"], released) == (1, [1])
            assert first["erasure_parked"] == 0
            stop = asyncio.Event()
            task = asyncio.create_task(loops.run(stop, tick_s=0.01))
            await asyncio.sleep(0.05)
            stop.set()
            await task

    run(body())


def test_poll_pool_and_step_pools_are_separate(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            step_worker = ControlClient(
                await r.client(r.ca.worker("default", "w1"), "service", r.control_url)
            )
            poller = ControlClient(
                await r.client(r.ca.worker("poller", "p1"), "service", r.control_url)
            )
            for client, path, body in (
                (step_worker, "polls/claim", {}),
                (step_worker, "polls/deliver", {"subscription": "s", "epoch": 1, "events": []}),
                (poller, "claim", {"slots": 1}),
            ):
                with pytest.raises(ControlError) as err:
                    await client.post(path, body)
                assert (err.value.status, err.value.reason) == (403, "wrong_identity")
            with pytest.raises(ControlError) as err:
                await poller.post(
                    "polls/deliver", {"subscription": "nope", "epoch": 1, "events": []}
                )
            assert err.value.status == 404  # noqa: PLR2004
            with pytest.raises(ControlError) as err:
                await poller.post("polls/deliver", {"subscription": "s", "events": []})
            assert err.value.status == 400  # noqa: PLR2004

    run(body())


def test_register_shipped(dsn: str, tmp_path: Path, evaluator: Evaluator) -> None:  # noqa: F811
    async def body() -> None:
        async with rig(dsn, tmp_path, evaluator) as r:
            assert await register_shipped(r.registry, "files=https://provider-files:8443") == [
                "files"
            ]
            assert (await r.registry.target("files")).endpoint == "https://provider-files:8443"
            assert await register_shipped(r.registry, "") == []
            assert await register_shipped(
                r.registry, "schedule, sql=https://provider-sql:8443"
            ) == ["schedule", "sql"]
            assert (await r.registry.target("schedule")).endpoint is None
            for bad in ("files=http://x", "other=https://x", "schedule=https://x", "sql"):
                with pytest.raises(ValueError, match="invalid"):
                    await register_shipped(r.registry, bad)

    run(body())


def test_the_trigger_filter_of_a_subscription_decides_the_start(evaluator: Evaluator) -> None:
    # The subscription is named `<workflow>.<trigger id>` at deployment.
    interp = Interpreter(evaluator)
    text = definition("- {id: tell, type: notify@1, to: {groups: [ops]}, text: hi}", name="inbox")
    text = text.replace(
        "    - {id: start, type: manual@1}\n",
        "    - id: mail-in\n"
        "      type: mail/received@1\n"
        "      connection: inbox\n"
        '      when: "${!trigger.data.auto_submitted}"\n',
    )
    workflow = interp.load(text)
    admit = trigger_filter(interp)
    person = {"id": "m-1", "data": {"auto_submitted": False}}
    robot = {"id": "m-2", "data": {"auto_submitted": True}}

    async def go() -> list[bool]:
        return [
            await admit("inbox.mail-in", workflow.digest, person),
            await admit("inbox.mail-in", workflow.digest, robot),
            # A deployment the interpreter cannot load admits nothing.
            await admit("inbox.mail-in", "sha256:" + "0" * 64, person),
        ]

    assert asyncio.run(go()) == [True, False, False]
