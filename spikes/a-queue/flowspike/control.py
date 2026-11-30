"""flow-control prototype (M0 spike a). Throw-away code.

Active/passive: every instance tries to take the leader advisory lock on a
dedicated connection; the holder bumps the leadership epoch and fences every
write with it. Only the leader assigns work (FOR UPDATE SKIP LOCKED), runs
the lease reaper and the schedule timer. Workers talk HTTP and never touch
the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from typing import Any

import asyncpg
from aiohttp import web

from flowspike import model

LOCK_KEY = 4242
LEASE_S = 30.0
VERSION = int(os.environ.get("FLOW_VERSION", "1"))
ME = os.environ.get("INSTANCE", "control")
DSN = os.environ["DATABASE_URL"]
LISTEN = os.environ.get("DISABLE_LISTEN", "0") != "1"
SCHEDULE_EVERY_S = float(os.environ.get("SCHEDULE_EVERY_S", "0"))  # 0 = timer off
FALLBACK_POLL_S = 1.0  # GW-44

log = logging.getLogger("control")


class Fenced(Exception):
    """This instance is no longer the leader of the current epoch."""


class Control:
    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None
        self.lock_conn: asyncpg.Connection | None = None
        self.listen_conn: asyncpg.Connection | None = None
        self.epoch: int | None = None
        self.wake = asyncio.Event()
        self.leader_tasks: list[asyncio.Task[None]] = []
        self.stopping = False

    # --- leadership ----------------------------------------------------------
    @property
    def leader(self) -> bool:
        return self.epoch is not None

    async def leadership_loop(self) -> None:
        while not self.stopping:
            try:
                if not self.leader:
                    await self.try_acquire()
                else:
                    assert self.lock_conn is not None
                    await asyncio.wait_for(self.lock_conn.fetchval("SELECT 1"), 3)
            except Exception as exc:  # noqa: BLE001 - any failure means: step down
                if self.leader:
                    log.warning("leadership lost: %r", exc)
                await self.step_down()
            await asyncio.sleep(1.0)

    async def try_acquire(self) -> None:
        if self.lock_conn is None or self.lock_conn.is_closed():
            self.lock_conn = await asyncpg.connect(DSN, timeout=3)
        got = await self.lock_conn.fetchval("SELECT pg_try_advisory_lock($1)", LOCK_KEY)
        if not got:
            return
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '5s'")
            epoch = await conn.fetchval(
                "UPDATE leadership SET epoch = epoch + 1, holder = $1, since = clock_timestamp()"
                " WHERE id = 1 RETURNING epoch",
                ME,
            )
            # Running steps keep their lease across the takeover (OP-116).
            await conn.execute(
                "UPDATE queue SET lease_until = greatest(lease_until,"
                " clock_timestamp() + make_interval(secs => $1)) WHERE state = 'running'",
                LEASE_S,
            )
        self.epoch = epoch
        log.info("leader of epoch %s", epoch)
        if LISTEN:
            self.listen_conn = await asyncpg.connect(DSN, timeout=3)
            await self.listen_conn.add_listener("flow_queue", lambda *_: self.wake.set())
        self.leader_tasks = [
            asyncio.create_task(self.reaper()),
            asyncio.create_task(self.ticker()),
        ]
        if SCHEDULE_EVERY_S > 0:
            self.leader_tasks.append(asyncio.create_task(self.scheduler()))

    async def step_down(self) -> None:
        self.epoch = None
        for t in self.leader_tasks:
            t.cancel()
        self.leader_tasks = []
        for attr in ("listen_conn", "lock_conn"):
            conn = getattr(self, attr)
            setattr(self, attr, None)
            if conn is not None:
                conn.terminate()

    async def fence(self, conn: asyncpg.Connection) -> int:
        epoch = self.epoch
        if epoch is None:
            raise Fenced
        row = await conn.fetchval(
            "SELECT epoch FROM leadership WHERE id = 1 AND epoch = $1 FOR SHARE", epoch
        )
        if row is None:
            raise Fenced
        return epoch

    async def ticker(self) -> None:
        # Fallback poll without wake-up call (OP-09, GW-44).
        while True:
            await asyncio.sleep(FALLBACK_POLL_S)
            self.wake.set()

    # --- assignment --------------------------------------------------------------
    async def claim(self, worker: str, n: int) -> list[dict[str, Any]]:
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            epoch = await self.fence(conn)
            rows = await conn.fetch(
                """
                WITH c AS (
                    SELECT run_id, state AS old_state, due_at AS old_due FROM queue
                    WHERE state IN ('queued', 'waiting') AND due_at <= clock_timestamp()
                    ORDER BY due_at LIMIT $1 FOR UPDATE SKIP LOCKED)
                UPDATE queue q SET state = 'running',
                    lease_until = clock_timestamp() + make_interval(secs => $3),
                    fence = nextval('fence_seq'), worker = $2, attempt = q.attempt + 1,
                    claimed_at = clock_timestamp()
                FROM c WHERE q.run_id = c.run_id
                RETURNING q.run_id, q.step_idx, q.repeat, q.fence, q.attempt, c.old_state,
                    c.old_due
                """,
                n, worker, LEASE_S,
            )
            if not rows:
                return []
            ids = [r["run_id"] for r in rows]
            defs = {
                r["run_id"]: json.loads(r["definition"])
                for r in await conn.fetch(
                    "SELECT run_id, definition FROM runs WHERE run_id = ANY($1)", ids
                )
            }
            tasks, journal, review = [], [], []
            for r in rows:
                model.check(r["old_state"], "running")
                journal.append((r["run_id"], r["step_idx"], r["old_state"], "running",
                                r["fence"], epoch, worker, "claimed", r["old_due"]))
                if r["repeat"] == "at_most_once":
                    prior = await conn.fetchval(
                        "SELECT count(*) FROM attempt_marks WHERE run_id = $1 AND step_idx = $2",
                        r["run_id"], r["step_idx"])
                    if prior:
                        # An earlier attempt may have had an effect: never retry by itself.
                        review.append(r["run_id"])
                        journal.append((r["run_id"], r["step_idx"], "running", "needs_review",
                                        r["fence"], epoch, worker, "prior_attempt", None))
                        continue
                step = defs[r["run_id"]]["steps"][r["step_idx"]]
                tasks.append({"run_id": r["run_id"], "step_idx": r["step_idx"],
                              "fence": r["fence"], "repeat": r["repeat"], "step": step})
            if review:
                await conn.execute("UPDATE queue SET state = 'needs_review' WHERE run_id = ANY($1)",
                                   review)
                await conn.execute("UPDATE runs SET state = 'needs_review' WHERE run_id = ANY($1)",
                                   review)
            await conn.executemany(
                "INSERT INTO journal (run_id, step_idx, from_state, to_state, fence, epoch,"
                " worker, note, due_at) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)", journal)
            return tasks

    async def start(self, run_id: int, fence: int) -> bool:
        """Attempt marker of an at_most_once step, written when the worker is about
        to call (AR-13). Repeating the call with the same fence is harmless."""
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            await self.fence(conn)
            q = await conn.fetchrow(
                "SELECT step_idx, attempt FROM queue WHERE run_id = $1 AND fence = $2"
                " AND state = 'running' AND lease_until >= clock_timestamp() FOR UPDATE",
                run_id, fence)
            if q is None:
                return False
            await conn.execute(
                "INSERT INTO attempt_marks (run_id, step_idx, attempt, fence)"
                " VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
                run_id, q["step_idx"], q["attempt"], fence)
            return True

    async def release(self, tasks: list[dict[str, Any]]) -> None:
        """Give back tasks whose claim response could not reach the worker."""
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            epoch = await self.fence(conn)
            for task in tasks:
                res = await conn.execute(
                    "UPDATE queue SET state = 'queued', lease_until = NULL,"
                    " due_at = clock_timestamp() WHERE run_id = $1 AND fence = $2"
                    " AND state = 'running'", task["run_id"], task["fence"])
                if res.endswith(" 1"):
                    await conn.execute(
                        "INSERT INTO journal (run_id, step_idx, from_state, to_state, fence,"
                        " epoch, note) VALUES ($1, $2, 'running', 'queued', $3, $4, 'released')",
                        task["run_id"], task["step_idx"], task["fence"], epoch)

    async def heartbeat(self, fences: list[list[int]]) -> int:
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            await self.fence(conn)
            res = await conn.execute(
                "UPDATE queue q SET lease_until = clock_timestamp() + make_interval(secs => $3)"
                " FROM unnest($1::bigint[], $2::bigint[]) AS h(run_id, fence)"
                " WHERE q.run_id = h.run_id AND q.fence = h.fence AND q.state = 'running'"
                " AND q.lease_until >= clock_timestamp()",
                [f[0] for f in fences], [f[1] for f in fences], LEASE_S)
            return int(res.split()[-1])

    async def complete(self, body: dict[str, Any]) -> str:
        # Worker protocol v1: {"outcome", "output"}; v2: {"result": {"status", "data"}}.
        if "result" in body:
            if VERSION < 2:
                raise web.HTTPBadRequest(text="protocol v2 needs flow-control v2")
            outcome, output = body["result"]["status"], body["result"].get("data")
        else:
            outcome, output = body["outcome"], body.get("output")
        run_id, fence = int(body["run_id"]), int(body["fence"])
        assert self.pool is not None
        async with self.pool.acquire() as conn, conn.transaction():
            epoch = await self.fence(conn)
            q = await conn.fetchrow(
                "SELECT q.*, q.lease_until >= clock_timestamp() AS lease_ok, r.definition,"
                " r.outputs, r.state_format FROM queue q JOIN runs r USING (run_id)"
                " WHERE q.run_id = $1 FOR UPDATE OF q, r", run_id)
            if q is None or q["fence"] != fence or q["state"] != "running" or not q["lease_ok"]:
                return "fenced"  # AR-14: a frozen worker cannot write after its lease
            steps = json.loads(q["definition"])["steps"]
            idx = q["step_idx"]

            async def journal(src: str, dst: str, note: str, step: int = idx) -> None:
                model.check(src, dst)
                await conn.execute(
                    "INSERT INTO journal (run_id, step_idx, from_state, to_state, fence, epoch,"
                    " worker, note) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
                    run_id, step, src, dst, fence, epoch, body.get("worker"), note)

            if outcome == "not_sent":
                # The worker could not connect to the target: no effect is possible,
                # so the attempt marker of this fence is withdrawn and the step retried.
                await conn.execute("DELETE FROM attempt_marks WHERE run_id = $1 AND fence = $2",
                                   run_id, fence)
                await conn.execute(
                    "UPDATE queue SET state = 'queued', due_at = clock_timestamp() + interval"
                    " '1 s', lease_until = NULL WHERE run_id = $1", run_id)
                await journal("running", "queued", "not_sent")
                return "ok"
            if outcome == "unclear":
                if q["repeat"] == "at_most_once":
                    await conn.execute("UPDATE queue SET state = 'needs_review' WHERE run_id = $1",
                                       run_id)
                    await conn.execute("UPDATE runs SET state = 'needs_review' WHERE run_id = $1",
                                       run_id)
                    await journal("running", "needs_review", "unclear")
                else:
                    await conn.execute(
                        "UPDATE queue SET state = 'queued', due_at = clock_timestamp() + interval"
                        " '1 s', lease_until = NULL WHERE run_id = $1", run_id)
                    await journal("running", "queued", "retry")
                return "ok"
            if outcome != "ok":
                await conn.execute("DELETE FROM queue WHERE run_id = $1", run_id)
                await conn.execute("UPDATE runs SET state = 'failed', finished_at ="
                                   " clock_timestamp() WHERE run_id = $1", run_id)
                await journal("running", "failed", "failed")
                return "ok"
            # Output stored before advancing (AR-14). Format v2 keys by step index.
            outputs = json.loads(q["outputs"])
            if VERSION >= 2:
                if isinstance(outputs, list):
                    outputs = {str(i): o for i, o in enumerate(outputs)}
                outputs[str(idx)] = output
                fmt = 2
            else:
                if not isinstance(outputs, list):
                    raise web.HTTPConflict(text="state format 2 unreadable by v1")
                outputs.append(output)
                fmt = 1
            nxt = idx + 1
            if nxt < len(steps) and steps[nxt]["kind"] == "wait":
                wait_s = float(steps[nxt]["s"])
                nxt += 1
            else:
                wait_s = 0.0
            if nxt >= len(steps):
                await conn.execute("DELETE FROM queue WHERE run_id = $1", run_id)
                await conn.execute(
                    "UPDATE runs SET state = 'succeeded', finished_at = clock_timestamp(),"
                    " outputs = $2, state_format = $3 WHERE run_id = $1",
                    run_id, json.dumps(outputs), fmt)
                await journal("running", "succeeded", "done")
                return "ok"
            dst = "waiting" if wait_s > 0 else "queued"
            await conn.execute(
                "UPDATE queue SET state = $2, step_idx = $3, repeat = $4, lease_until = NULL,"
                " fence = NULL, due_at = clock_timestamp() + make_interval(secs => $5)"
                " WHERE run_id = $1",
                run_id, dst, nxt, steps[nxt].get("repeat", "at_most_once"), wait_s)
            await conn.execute("UPDATE runs SET outputs = $2, state_format = $3, state = 'running'"
                               " WHERE run_id = $1", run_id, json.dumps(outputs), fmt)
            await journal("running", dst, "advanced", nxt)
            return "ok"

    # --- leader background work -------------------------------------------------
    async def reaper(self) -> None:
        assert self.pool is not None
        while True:
            await asyncio.sleep(1.0)
            try:
                async with self.pool.acquire() as conn, conn.transaction():
                    epoch = await self.fence(conn)
                    rows = await conn.fetch(
                        "SELECT run_id, step_idx, repeat, fence, worker FROM queue"
                        " WHERE state = 'running' AND lease_until < clock_timestamp()"
                        " ORDER BY lease_until LIMIT 500 FOR UPDATE SKIP LOCKED")
                    for r in rows:
                        # An at_most_once step needs review only if its worker announced
                        # the call; without a marker for this fence nothing was attempted.
                        started = r["repeat"] == "at_most_once" and await conn.fetchval(
                            "SELECT count(*) FROM attempt_marks WHERE run_id = $1"
                            " AND fence = $2", r["run_id"], r["fence"])
                        dst = "needs_review" if started else "queued"
                        model.check("running", dst)
                        await conn.execute(
                            "UPDATE queue SET state = $2, lease_until = NULL,"
                            " due_at = clock_timestamp() WHERE run_id = $1", r["run_id"], dst)
                        if dst == "needs_review":
                            await conn.execute(
                                "UPDATE runs SET state = 'needs_review' WHERE run_id = $1",
                                r["run_id"])
                        await conn.execute(
                            "INSERT INTO journal (run_id, step_idx, from_state, to_state, fence,"
                            " epoch, worker, note) VALUES ($1, $2, 'running', $3, $4, $5, $6,"
                            " 'lease_expired')",
                            r["run_id"], r["step_idx"], dst, r["fence"], epoch, r["worker"])
            except Fenced:
                return
            except Exception:  # noqa: BLE001 - keep reaping; database may be restarting
                log.exception("reaper")

    async def scheduler(self) -> None:
        """Engine timer: one run per tick of a fixed schedule, created exactly once."""
        assert self.pool is not None
        definition = json.dumps({"steps": [{"kind": "sink", "repeat": "idempotent", "ms": 20}]})
        while True:
            await asyncio.sleep(0.5)
            try:
                async with self.pool.acquire() as conn, conn.transaction():
                    await self.fence(conn)
                    last = await conn.fetchval(
                        "SELECT max(split_part(schedule_key, '@', 2)::float8) FROM runs"
                        " WHERE schedule_key LIKE 's1@%'")
                    now = await conn.fetchval("SELECT extract(epoch FROM clock_timestamp())")
                    tick = (float(now) // SCHEDULE_EVERY_S) * SCHEDULE_EVERY_S
                    start = tick if last is None else float(last) + SCHEDULE_EVERY_S
                    t = start
                    while t <= tick:
                        rid = await conn.fetchval(
                            "SELECT enqueue_run('schedule', $1::jsonb, 0)", definition)
                        await conn.execute(
                            "UPDATE runs SET schedule_key = $2 WHERE run_id = $1",
                            rid, f"s1@{t:.0f}")
                        t += SCHEDULE_EVERY_S
            except Fenced:
                return
            except Exception:  # noqa: BLE001
                log.exception("scheduler")


def build_app(ctl: Control) -> web.Application:
    async def claim(req: web.Request) -> web.Response:
        body = await req.json()
        deadline = asyncio.get_running_loop().time() + float(body.get("wait_s", 5))
        while True:
            if not ctl.leader:
                raise web.HTTPServiceUnavailable(text="standby")
            ctl.wake.clear()
            try:
                tasks = await ctl.claim(body["worker"], int(body["n"]))
            except Fenced:
                raise web.HTTPServiceUnavailable(text="fenced") from None
            except (OSError, asyncpg.PostgresError) as exc:
                raise web.HTTPServiceUnavailable(text=repr(exc)) from None
            if tasks and (req.transport is None or req.transport.is_closing()):
                # The worker went away during the long poll: hand the tasks back.
                await ctl.release(tasks)
                raise web.HTTPServiceUnavailable(text="client gone")
            remaining = deadline - asyncio.get_running_loop().time()
            if tasks or remaining <= 0:
                return web.json_response({"tasks": tasks, "epoch": ctl.epoch})
            try:
                await asyncio.wait_for(ctl.wake.wait(), remaining)
            except TimeoutError:
                pass

    async def heartbeat(req: web.Request) -> web.Response:
        if not ctl.leader:
            raise web.HTTPServiceUnavailable(text="standby")
        body = await req.json()
        try:
            n = await ctl.heartbeat(body["fences"])
        except (Fenced, OSError, asyncpg.PostgresError) as exc:
            raise web.HTTPServiceUnavailable(text=repr(exc)) from None
        return web.json_response({"extended": n})

    async def start(req: web.Request) -> web.Response:
        if not ctl.leader:
            raise web.HTTPServiceUnavailable(text="standby")
        body = await req.json()
        try:
            ok = await ctl.start(int(body["run_id"]), int(body["fence"]))
        except (Fenced, OSError, asyncpg.PostgresError) as exc:
            raise web.HTTPServiceUnavailable(text=repr(exc)) from None
        if not ok:
            raise web.HTTPConflict(text="fenced")
        return web.json_response({"status": "ok"})

    async def complete(req: web.Request) -> web.Response:
        if not ctl.leader:
            raise web.HTTPServiceUnavailable(text="standby")
        body = await req.json()
        try:
            res = await ctl.complete(body)
        except (Fenced, OSError, asyncpg.PostgresError) as exc:
            raise web.HTTPServiceUnavailable(text=repr(exc)) from None
        if res == "fenced":
            raise web.HTTPConflict(text="fenced")
        return web.json_response({"status": res})

    async def status(_req: web.Request) -> web.Response:
        return web.json_response({"instance": ME, "leader": ctl.leader, "epoch": ctl.epoch,
                                  "version": VERSION})

    app = web.Application()
    app.add_routes([web.post("/claim", claim), web.post("/heartbeat", heartbeat),
                    web.post("/start", start),
                    web.post("/complete", complete), web.get("/status", status)])
    return app


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s {ME} %(levelname)s %(message)s")
    ctl = Control()
    while ctl.pool is None:
        try:
            ctl.pool = await asyncpg.create_pool(DSN, min_size=2, max_size=20, timeout=3,
                                                 command_timeout=10)
        except (OSError, asyncpg.PostgresError):
            await asyncio.sleep(1)
    loop_task = asyncio.create_task(ctl.leadership_loop())
    runner = web.AppRunner(build_app(ctl))
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", 8080).start()  # noqa: S104 - container port
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    await stop.wait()
    # Graceful stop releases the leader lock at once (rolling upgrade).
    ctl.stopping = True
    loop_task.cancel()
    await ctl.step_down()
    await runner.cleanup()
    await ctl.pool.close()


if __name__ == "__main__":
    asyncio.run(main())
