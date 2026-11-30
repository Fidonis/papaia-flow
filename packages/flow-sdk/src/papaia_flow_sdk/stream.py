"""Stream bridge of the SDK (delivery ``stream``, AR-52 to AR-55, AR-63, AR-64, GW-56).

:class:`StreamBridge` runs the stream triggers of a :class:`Provider` for one
instance:

* opens the session and keeps the heartbeat as long poll on
  ``GET /subscriptions`` within the interval Flow names;
* starts one source per leased subscription (its stream trigger with the
  subscription's configuration and last confirmed marker) and stops it when
  the lease is gone, the epoch changed or Flow answers ``stale_lease``
  (AR-63); the new owner starts at the last confirmed marker, overlaps are
  caught by deduplication;
* per item: compaction (``filter``), the event id (the item's own id, else
  the subscription's strategy of AR-64), the envelope, and the buffer of
  GW-56 (memory, or disk at the network edge). The source is asked for the
  next item only after the event is in the buffer, so a source that
  acknowledges on ``yield`` acknowledges only buffered events;
* a buffer that is full holds the source (GW-56, AR-55);
* delivery from the buffer with ``429`` waited out, the position marker of
  the last buffered item going with the last batch (AR-54).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_sdk import schema as sch
from papaia_flow_sdk.buffer import Buffer, BufferFullError, DiskBuffer
from papaia_flow_sdk.client import FlowClient, StaleLeaseError
from papaia_flow_sdk.compaction import Compactor
from papaia_flow_sdk.event_ids import strategy
from papaia_flow_sdk.provider import Item, Provider, Subscription, TriggerSpec, envelope

log = logging.getLogger("flow.provider.stream")

# Configuration keys the SDK reads itself; the trigger's own type never sees them.
SDK_KEYS = frozenset({"filter", "value_path", "event_id", "event_id_field"})


@dataclass
class _Running:
    sub: dict[str, Any]
    buffer: Buffer | DiskBuffer
    tasks: list[asyncio.Task[None]]
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    position: str | None = None
    stale: bool = False


class StreamBridge:
    """One instance's stream triggers. ``buffer_dir`` set: disk buffers of
    the network edge (one file per subscription), else memory buffers."""

    def __init__(
        self,
        provider: Provider,
        client: FlowClient,
        *,
        buffer_dir: Path | None = None,
        max_wait_s: float = 12.0,
        flush_interval_s: float = 0.05,
        hold_s: float = 0.2,
    ) -> None:
        self.provider = provider
        self.client = client
        self.buffer_dir = buffer_dir
        self.max_wait_s = max_wait_s
        self.flush_interval_s = flush_interval_s
        self.hold_s = hold_s
        self.revision: str | None = None
        self.interval_s = max_wait_s
        self.running: dict[str, _Running] = {}
        self.errors: dict[str, str] = {}

    def _buffer(self, sub_id: str) -> Buffer | DiskBuffer:
        if self.buffer_dir is None:
            return Buffer()
        safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in sub_id)
        return DiskBuffer(self.buffer_dir / f"{safe}.sqlite")

    async def heartbeat(self, wait_s: float = 0.0) -> None:
        listing = await self.client.subscriptions(wait_s=wait_s, revision=self.revision)
        self.revision = str(listing["revision"])
        self.interval_s = float(listing.get("heartbeat_interval_s", self.max_wait_s))
        await self._reconcile(listing["subscriptions"])

    async def _reconcile(self, subs: list[dict[str, Any]]) -> None:
        wanted = {
            s["id"]: s
            for s in subs
            if s.get("trigger") in self.provider.triggers
            and self.provider.triggers[s["trigger"]].delivery == "stream"
        }
        for sub_id, run in list(self.running.items()):
            fresh = wanted.get(sub_id)
            if run.stale or fresh is None or fresh["epoch"] != run.sub["epoch"]:
                await self._stop(sub_id, drop=True)
        for sub_id, sub in wanted.items():
            if sub_id not in self.running:
                self._start(sub)

    def _start(self, sub: dict[str, Any]) -> None:
        trig = self.provider.triggers[sub["trigger"]]
        raw = dict(sub.get("config") or {})
        try:
            sch.check(trig.entry["config_schema"], raw, "config")
            subscription: Subscription[Any] = Subscription(
                id=sub["id"],
                config=sch.to_value(
                    trig.config_type, {k: v for k, v in raw.items() if k not in SDK_KEYS}
                ),
                raw_config=raw,
                source=sub["source"],
                position=sub.get("position"),
                epoch=int(sub["epoch"]),
            )
            compactor = (
                Compactor.from_config(raw.get("filter"), raw.get("value_path"))
                if trig.compaction
                else None
            )
            ids = strategy(raw)
        except (ValueError, TypeError) as exc:
            self.errors[sub["id"]] = str(exc)
            return
        run = _Running(sub, self._buffer(sub["id"]), [], position=sub.get("position"))
        self.running[sub["id"]] = run
        run.tasks = [
            asyncio.create_task(self._source(run, trig, subscription, compactor, ids)),
            asyncio.create_task(self._flusher(run)),
        ]

    async def _stop(self, sub_id: str, *, drop: bool) -> None:
        run = self.running.pop(sub_id)
        for task in run.tasks:
            task.cancel()
        for task in run.tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if drop:
            # The lease moved: the new owner reads from the last confirmed marker.
            run.buffer.confirm(len(run.buffer))
        if isinstance(run.buffer, DiskBuffer):
            run.buffer.close()

    async def _source(
        self,
        run: _Running,
        trig: TriggerSpec,
        sub: Subscription[Any],
        compactor: Compactor | None,
        ids: Callable[[str, Any], str],
    ) -> None:
        async for item in trig.handler(sub):
            if not isinstance(item, Item):
                raise TypeError(f"stream trigger {trig.name} yields Item, not {type(item)}")
            if compactor is not None and not compactor.admit(item.key, sch.to_json(item.data)):
                if item.position is not None:
                    run.position = item.position
                continue
            if not item.id:
                item.id = ids(item.key, sch.to_json(item.data))
            event = envelope(trig.event_type, sub.source, item)
            while True:
                try:
                    run.buffer.add(event)
                    break
                except BufferFullError:
                    run.wake.set()
                    await asyncio.sleep(self.hold_s)  # GW-56: hold the source
            if item.position is not None:
                run.position = item.position
            run.wake.set()

    async def _flusher(self, run: _Running) -> None:
        sub = run.sub
        delivered_position = sub.get("position")
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(run.wake.wait(), self.max_wait_s)
            run.wake.clear()
            position = run.position
            try:
                if len(run.buffer):
                    await self.client.flush(sub["id"], sub["epoch"], run.buffer, position)
                    delivered_position = position
                elif position is not None and position != delivered_position:
                    await self.client.deliver(sub["id"], sub["epoch"], [], position)
                    delivered_position = position
            except StaleLeaseError:
                run.stale = True
                return
            except (httpx.HTTPError, TimeoutError) as exc:
                log.warning("delivery for %s deferred: %s", sub["id"], type(exc).__name__)
                await asyncio.sleep(1.0)
                run.wake.set()
            await asyncio.sleep(self.flush_interval_s)

    async def run(self, stop: asyncio.Event) -> None:
        """Session, heartbeat and sources until ``stop`` is set."""
        await self.client.open()
        try:
            while not stop.is_set():
                await self.heartbeat(wait_s=min(self.interval_s * 0.5, self.max_wait_s))
                if any(r.stale for r in self.running.values()):
                    await self._reconcile([r.sub for r in self.running.values() if not r.stale])
        finally:
            for sub_id in list(self.running):
                await self._stop(sub_id, drop=False)
