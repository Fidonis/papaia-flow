"""Platform halt against the database: the mirror, the refused starts, the
notice and the rights (FL-40, FLO-55, PLT-61; ADR 0134)."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from api_support import ApiRig, api_rig, auth
from engine_support import dsn, require_dsn, run  # noqa: F401 - fixture
from interpreter_support import definition
from services_support import rig as services_rig

from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.consumer import Consumer
from papaia_flow_contract.registry import Registry
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_providers import files
from papaia_flow_services import platform_halt
from papaia_flow_services.api import PREFIX
from papaia_flow_services.commands import LocalControl
from papaia_flow_services.control import ControlLoops
from papaia_flow_services.platform_halt import HaltWatch
from papaia_flow_services.worker import ControlError


def write_state(directory: Path, **fields: Any) -> None:
    body = {"active": True, "since": 1790000000, "reason": "incident 42", "by": "host:ops"}
    body.update(fields)
    tmp = directory / ".halt.json.tmp"
    tmp.write_text(json.dumps(body), encoding="utf-8")
    os.replace(tmp, directory / platform_halt.STATE_FILE)


def loops_of(r: ApiRig, watch: HaltWatch) -> ControlLoops:
    return ControlLoops(
        r.env.layer,
        Registry(r.env.pool),
        PgActions(r.env.pool),
        Consumer(r.env.pool, r.env.layer),
        halt=watch,
    )


async def start(r: ApiRig) -> Any:
    return await r.http.post(
        PREFIX + "/runs",
        json={"workflow": "hello"},
        headers=auth("flow-user", key=str(uuid.uuid4())),
    )


def test_a_round_of_flow_control_pauses_and_continues_the_runs(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    """FLO-55-A1, A3 and A7 with the file of the platform: one round after
    the command returned every run is paused; a new process keeps the halt;
    lifting it lets the runs continue; both are audited with person and
    reason and the mark of the host."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            run_id = await r.start()
            await r.env.layer.claim("w", 1)  # the run enters its timer wait
            watch = HaltWatch(tmp_path)
            loops = loops_of(r, watch)
            assert (await loops.tick())["platform_halt"] == 0

            write_state(tmp_path)
            moved = await loops.tick()
            assert moved["platform_halt"] == 1
            assert moved["failed_parts"] == 0
            assert (await r.env.layer.run(run_id)).state == "paused"
            assert await r.env.layer.kill_switches() == ["platform"]

            # All services of Flow restart: the halt is still there.
            again = loops_of(r, HaltWatch(tmp_path))
            assert (await again.tick())["platform_halt"] == 0
            assert (await r.env.layer.run(run_id)).state == "paused"

            write_state(tmp_path, active=False, reason="incident closed", by="host:dana")
            assert (await again.tick())["platform_halt"] == 1
            await r.env.layer.claim("w", 1)
            assert (await r.env.layer.run(run_id)).state == "waiting"  # it waits on
            assert await r.env.layer.kill_switches() == []
            audit = [(a.action, a.actor, a.scope, a.reason) for a in await r.env.layer.audit()]
            assert ("kill_on", "host:ops", "platform", "incident 42") in audit
            assert ("kill_off", "host:dana", "platform", "incident closed") in audit

    run(body())


def test_starts_are_refused_with_a_clear_answer(dsn: str, tmp_path: Path) -> None:  # noqa: F811
    """FLO-55-A1: a start is refused with FLOW-EMERGENCY-STOP as soon as the
    file says so, before any round mirrored it, and no run exists after."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            control = r.api.control
            assert isinstance(control, LocalControl)
            control.halt = HaltWatch(tmp_path)
            assert (await start(r)).status_code == 201  # noqa: PLR2004
            runs = len(await r.env.layer.runs())

            write_state(tmp_path)
            refused = await start(r)
            assert refused.status_code == 503, refused.text  # noqa: PLR2004
            problem = refused.json()
            assert (problem["code"], problem["detail"]) == ("FLOW-EMERGENCY-STOP", "platform")
            german = await r.http.post(
                PREFIX + "/runs",
                json={"workflow": "hello"},
                headers=auth("flow-user", key=str(uuid.uuid4())) | {"Accept-Language": "de"},
            )
            assert german.json()["title"] == "Der Not-Aus ist gesetzt; es wird nichts gestartet."
            assert len(await r.env.layer.runs()) == runs

            # The mirrored switch refuses as well, without the file at hand.
            await platform_halt.mirror(r.env.layer, control.halt)
            control.halt = None
            assert (await start(r)).json()["detail"] == "platform"
            await r.env.layer.set_kill_switch("platform", False, "closed", "host:ops")
            assert (await start(r)).status_code == 201  # noqa: PLR2004

            # So does the global kill switch of Flow.
            await r.env.layer.set_kill_switch("global", True, "stop", "ops")
            refused = await start(r)
            assert (refused.status_code, refused.json()["detail"]) == (503, "global")
            # A scope below the installation refuses no start.
            await r.env.layer.set_kill_switch("global", False, "go", "ops")
            await r.env.layer.set_kill_switch("folder:other", True, "stop", "ops")
            assert (await start(r)).status_code == 201  # noqa: PLR2004

    run(body())


def test_every_person_reads_the_notice_and_only_operators_the_scopes(
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            quiet = await r.http.get(PREFIX + "/switches", headers=auth("flow-user"))
            assert quiet.status_code == 200, quiet.text  # noqa: PLR2004
            assert quiet.json() == {"stopped": False, "by": None, "notice": None}

            await r.env.layer.set_kill_switch("folder:demo", True, "check", "ops")
            write_state(tmp_path)
            await platform_halt.mirror(r.env.layer, HaltWatch(tmp_path))
            seen = (await r.http.get(PREFIX + "/switches", headers=auth("flow-user"))).json()
            assert seen == {"stopped": True, "by": "platform", "notice": platform_halt.NOTICE}
            admin = await r.http.get(PREFIX + "/switches", headers=auth("flow-admin", sub="adm"))
            assert admin.json()["switches"] == ["folder:demo", "platform"]

            await r.env.layer.set_kill_switch("platform", False, "closed", "host:ops")
            await r.env.layer.set_kill_switch("global", True, "stop", "ops")
            seen = (await r.http.get(PREFIX + "/switches", headers=auth("flow-user"))).json()
            assert (seen["by"], seen["notice"]) == ("global", platform_halt.GLOBAL_NOTICE)

            nobody = await r.http.get(PREFIX + "/switches")
            assert nobody.status_code == 401  # noqa: PLR2004

    run(body())


def test_the_platform_switch_is_never_set_or_lifted_over_the_api(dsn: str) -> None:  # noqa: F811
    """FLO-55-A5 and the host as the only source: no role sets or lifts the
    scope `platform`; a person without an operating role sets none at all."""

    async def body() -> None:
        async with api_rig(dsn) as r:
            await r.apply()
            for on in (True, False):
                answer = await r.http.post(
                    PREFIX + "/switches",
                    json={"scope": "platform", "on": on, "reason": "x"},
                    headers=auth("flow-admin", sub="adm", key=str(uuid.uuid4())),
                )
                assert answer.status_code == 400, answer.text  # noqa: PLR2004
            for scope in ("global", "folder:/demo", "workflow:hello"):
                answer = await r.http.post(
                    PREFIX + "/switches",
                    json={"scope": scope, "on": True, "reason": "x"},
                    headers=auth("flow-user", key=str(uuid.uuid4())),
                )
                assert answer.status_code == 403, (scope, answer.text)  # noqa: PLR2004
            assert await r.env.layer.kill_switches() == []

    run(body())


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


def test_flow_control_hands_out_and_marks_nothing_while_halted(
    dsn: str,  # noqa: F811
    tmp_path: Path,
    evaluator: Evaluator,
) -> None:
    """The check of flow-control itself, for a worker that has no folder or
    did not look yet: no claim is handed out and a step claimed before the
    halt gets no mark, so the write never begins (FLO-55-A1). After the halt
    the same step is written once."""

    async def body() -> None:
        state = tmp_path / "state"
        state.mkdir()
        async with services_rig(dsn, tmp_path, evaluator) as r:
            root = tmp_path / "share"
            root.mkdir()
            url = await r.provider("files", files.create_app(root))
            await r.registry.register(files.MANIFEST, endpoint=url)
            r.protocol.halt = HaltWatch(state)
            run_id = await r.start(WRITE)
            worker = await r.worker()

            (step,) = (await worker.control.post("claim", {"slots": 1}))["claims"]
            write_state(state)
            with pytest.raises(ControlError) as refused:
                await worker.control.post("mark", {"proof": step["proof"]})
            assert (refused.value.status, refused.value.reason) == (409, "platform_halt")
            await worker.run_step(step)  # the worker gives up without a call
            assert await worker.control.post("claim", {"slots": 1}) == {"claims": []}
            assert (await worker.control.post("compensations/claim", {}))["compensation"] is None
            assert await worker.round() == 0
            assert await r.env.marks(run_id) == 0
            assert not (root / "out").exists()

            # One round of flow-control pauses the run; lifting continues it.
            assert await platform_halt.mirror(r.env.layer, r.protocol.halt) == 1
            assert await r.state(run_id) == "paused"
            write_state(state, active=False, reason="closed")
            assert await platform_halt.mirror(r.env.layer, r.protocol.halt) == 1
            await r.env.expire_lease(run_id)
            await r.env.layer.reap()
            assert await r.until(worker, run_id, {"succeeded", "failed"}) == "succeeded"
            assert (root / "out" / "a.txt").read_text() == "hello"
            assert await r.env.marks(run_id) == 1

    run(body())
