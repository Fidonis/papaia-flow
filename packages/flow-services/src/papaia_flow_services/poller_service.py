"""``flow-poller``: pull polling without database access (GW-57, ADR 0038).

``flow-control`` holds the database connection and therefore stays out of
every provider network. ``flow-poller`` sits in the worker network and in the
provider networks of ``pull`` providers. It authenticates to ``flow-control``
with a worker certificate of pool ``poller``, claims due pull jobs, polls the
provider over mTLS and hands each page back over the worker protocol, fenced
by the epoch of the claim.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from papaia_flow_contract.ingress import DeliveryResult, EventResult, Instance
from papaia_flow_contract.poller import Poller
from papaia_flow_contract.registry import PollJob
from papaia_flow_contract.tls import client_context
from papaia_flow_services import security_profile
from papaia_flow_services.observability import Telemetry
from papaia_flow_services.worker import ControlClient, ControlError

log = logging.getLogger("flow.poller")

POLL_EVERY_S = 1.0


@dataclass
class ControlSink:
    """Delivers a polled page to ``flow-control`` (``polls/deliver``)."""

    control: ControlClient

    async def deliver(
        self,
        instance: Instance | None,
        subscription: str,
        epoch: int,
        events: list[Any],
        position: str | None = None,
    ) -> DeliveryResult:
        if instance is not None:
            raise ValueError("a pull job has no provider instance")
        body = await self.control.post(
            "polls/deliver",
            {"subscription": subscription, "epoch": epoch, "events": events, "position": position},
        )
        return DeliveryResult(
            tuple(
                EventResult(str(r["id"]), str(r["status"]), r.get("reason"), r.get("sequence"))
                for r in body["results"]
            ),
            bool(body["position_stored"]),
        )


def _job(raw: dict[str, Any]) -> PollJob:
    return PollJob(
        subscription=str(raw["subscription"]),
        provider=str(raw["provider"]),
        endpoint=raw.get("endpoint"),
        trigger=str(raw["trigger"]),
        config=dict(raw.get("config") or {}),
        source=str(raw["source"]),
        position=raw.get("position"),
        epoch=int(raw["epoch"]),
        connection=dict(raw["connection"]) if isinstance(raw.get("connection"), dict) else None,
    )


@dataclass
class RemotePoller:
    control: ControlClient
    poller: Poller
    # Polls by outcome (OP-27); None: not counted.
    telemetry: Telemetry | None = None

    def __post_init__(self) -> None:
        if self.telemetry is not None:
            self._polls = self.telemetry.registry.counter(
                "flow_polls_total", "Pull polls of this poller, by outcome.", ["outcome"]
            )

    def _count(self, outcome: str) -> None:
        if self.telemetry is not None:
            self._polls.inc(outcome=outcome)

    async def round(self) -> int:
        """Claim due jobs and run each; returns the number of accepted events."""
        body = await self.control.post("polls/claim", {})
        accepted = 0
        for raw in body["jobs"]:
            job = _job(raw)
            try:
                accepted += await self.poller.run(job)
            except Exception as exc:  # noqa: BLE001 - one provider must not stop the others
                log.warning("poll of %s failed: %s", job.subscription, type(exc).__name__)
                self._count("failed")
            else:
                self._count("ok")
        return accepted

    async def run(self, stop: asyncio.Event, every_s: float = POLL_EVERY_S) -> None:
        while not stop.is_set():
            try:
                await self.round()
            except (ControlError, httpx.HTTPError) as exc:
                log.warning("poll round failed: %s", exc)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), every_s)


def _ssl(env: dict[str, str], ca_key: str) -> ssl.SSLContext:
    return client_context(
        Path(env["FLOW_POLLER_CERT"]), Path(env["FLOW_POLLER_KEY"]), Path(env[ca_key])
    )


async def serve(env: dict[str, str]) -> None:  # pragma: no cover - process entry point
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    async with (
        httpx.AsyncClient(
            base_url=env["FLOW_CONTROL_URL"], verify=_ssl(env, "FLOW_SERVICE_CA")
        ) as ctl,
        httpx.AsyncClient(verify=_ssl(env, "FLOW_PROVIDER_CA")) as providers,
    ):
        control = ControlClient(ctl)
        telemetry = Telemetry.from_env(env, "flow-poller")
        poller = RemotePoller(control, Poller(ControlSink(control), providers), telemetry=telemetry)
        async with telemetry.running():
            await poller.run(stop, float(env.get("FLOW_POLL_EVERY_S", str(POLL_EVERY_S))))


def main() -> None:  # pragma: no cover - process entry point
    logging.basicConfig(level=logging.INFO, format='{"level":"%(levelname)s","msg":"%(message)s"}')
    security_profile.enforce(os.environ)
    asyncio.run(serve(dict(os.environ)))
