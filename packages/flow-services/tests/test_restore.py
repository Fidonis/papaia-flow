"""Block protocol and restore hold (SE-66; T-34 part)."""

from __future__ import annotations

from pathlib import Path

from api_support import ApiRig, api_rig
from engine_support import EveryTrace, dsn, event_identity, run  # noqa: F401 - fixture

from papaia_flow_access.model import FolderRole, SubjectKind
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.consumer import Consumer
from papaia_flow_engine.interface import NOBODY_ENTERED, RunStart
from papaia_flow_engine.run_identity import for_run
from papaia_flow_engine.run_lines import lines
from papaia_flow_services import blocklog, trace_modes
from papaia_flow_services.control import ControlLoops

KILL = "folder:demo"


async def _restore_to(r: ApiRig, seq: int, binding_id: int) -> None:
    """What a restore of the backup taken at chain position ``seq`` leaves."""
    async with r.env.pool.acquire() as con:
        await con.execute("ALTER TABLE flow_gov.chain DISABLE TRIGGER chain_append_only")
        await con.execute("DELETE FROM flow_gov.chain WHERE seq > $1", seq)
        await con.execute("ALTER TABLE flow_gov.chain ENABLE TRIGGER chain_append_only")
        await con.execute(
            "UPDATE flow_gov.head SET seq = $1,"
            " hash = (SELECT hash FROM flow_gov.chain WHERE seq = $1)",
            seq,
        )
        await con.execute(
            "UPDATE flow_access.bindings SET revoked_at = NULL, revoked_by = NULL WHERE id = $1",
            binding_id,
        )
    await r.env.layer.set_kill_switch(KILL, False)


def _told_start(digest: str) -> RunStart:
    """A run whose content could be recorded (ADR 0246)."""
    return RunStart(
        workflow="hello",
        folder="demo",
        deployment_digest=digest,
        input={"data": {}},
        identity=for_run("event", "service", service_account="svc-flow-demo"),
        above_run=None,
        told_at=NOBODY_ENTERED,
    )


def _actions(rows: list[dict[str, object]]) -> list[str]:
    return [str(r["action"]) for r in rows]


def test_restore_holds_until_block_protocol_is_applied_and_released(  # noqa: PLR0915
    dsn: str,  # noqa: F811
    tmp_path: Path,
) -> None:
    async def body() -> None:
        async with api_rig(dsn) as r:
            access = r.api.access
            log = blocklog.BlockLog(tmp_path / "block" / "protocol.jsonl")
            restore = blocklog.Restore(r.env.pool, r.env.layer, access, log, collector=True)
            loops = ControlLoops(
                r.env.layer,
                r.registry,
                PgActions(r.env.pool),
                Consumer(r.env.pool, r.env.layer, identify=event_identity),
                restore=restore,
                export_every_s=0.0,
            )
            assert await restore.start() is False  # nothing to compare yet
            applied = await r.apply()
            bid = await access.bind(SubjectKind.PERSON, "P-z", "/", FolderRole.VIEWER, "dev", "rig")
            backup = int(await r.env.val("SELECT seq FROM flow_gov.head"))

            # After the backup: a revocation and a kill switch.
            await access.revoke(bid, actor="P-adm")
            await r.api.control.send(
                "kill_switch",
                {"scope": KILL, "on": True, "reason": "incident", "actor": "P-op"},
                "a" * 64,
            )
            moved = await loops.tick()
            assert moved["blocked"] == 2  # noqa: PLR2004
            assert [line["entry"]["action"] for line in log.lines()] == [
                "binding.revoked",
                "kill_switch.set",
            ]
            assert log.verify() == []
            await r.event(applied["deployment_digest"])
            assert await r.env.val("SELECT count(*) FROM flow_providers.events") == 1

            r.env.layer.own_traces = EveryTrace()
            told = await r.env.layer.start(_told_start(applied["deployment_digest"]))
            assert (await lines(r.env.pool, [told]))[told].told_at == NOBODY_ENTERED
            r.env.layer.own_traces = None
            await r.env.layer.cancel(told, actor="t", reason="t")  # also of an ended run
            await _restore_to(r, backup, bid)
            assert await access.binding(bid) is not None  # the restore brought it back
            assert await blocklog.diverged(r.env.pool, log)

            # Leader start after the restore: hold, apply the lost entries again.
            assert await restore.start() is True
            # Nor who was told of debug before they entered something (ADR 0246).
            assert (await lines(r.env.pool, [told]))[told].told_at is None
            # What was switched off since the backup is not known (ADR 0241).
            assert (await trace_modes.stored(r.env.pool))["installation"] == "off"
            assert await access.binding(bid) is None
            assert await r.env.layer.kill_switches() == ["folder:demo", "global"]
            chain = [
                dict(x)
                for x in await r.env.rows(
                    "SELECT body::jsonb->>'action' AS action FROM flow_gov.chain"
                    " WHERE seq > $1 ORDER BY seq",
                    backup,
                )
            ]
            assert _actions(chain)[:2] == ["trace_mode.set", "restore.held"]
            assert _actions(chain).count("restore.reapplied") == 2  # noqa: PLR2004

            # On hold: no trigger starts a run (the event came before the
            # restore), no lease is handed out, the ingress refuses deliveries.
            held = await loops.tick()
            assert (held["held"], held["started"], held["leases"], held["blocked"]) == (1, 0, 0, 0)
            assert await restore.start() is True  # a restart keeps the hold

            # Release only on request, then everything runs again.
            assert await blocklog.request_release(r.env.pool, "P-adm", "IdP and anchor checked")
            released = await loops.tick()
            assert released["held"] == 0
            assert released["started"] == 1
            assert await r.env.layer.kill_switches() == ["folder:demo"]
            assert not await blocklog.diverged(r.env.pool, log)
            assert await restore.start() is False
            assert log.verify() == []
            assert log.lines()[-1]["kind"] == "rebase"

    run(body())


def test_block_protocol_detects_a_changed_line(tmp_path: Path) -> None:
    log = blocklog.BlockLog(tmp_path / "p.jsonl")
    log.append([{"kind": "entry", "chain_seq": 1, "chain_hash": "00", "entry": {}}])
    log.append([{"kind": "entry", "chain_seq": 2, "chain_hash": "11", "entry": {}}])
    assert log.verify() == []
    text = log.path.read_text("utf-8").replace('"chain_seq": 1', '"chain_seq": 9')
    log.path.write_text(text, "utf-8")
    assert log.verify() == [1]
    assert log.position() == (2, "11")
