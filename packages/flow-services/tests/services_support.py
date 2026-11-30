"""Rig of the service tests: database, Flow CA, flow-control and providers over mTLS.

Needs ``FLOW_TEST_DSN`` (``make test-db``). Certificates are generated at run
time into the temporary directory of the test.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from api_support import reset_governance
from contract_support import reset_contract
from engine_support import Env, engine
from tls_support import Files, Pki, aserve

from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.ingress import PgIngress
from papaia_flow_contract.registry import Registry
from papaia_flow_contract.tls import Revocations, client_context
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_services.control_api import WorkerProtocol
from papaia_flow_services.exchange import StepAuth
from papaia_flow_services.governance import AccessLog, Pseudonyms
from papaia_flow_services.state_store import StateStore
from papaia_flow_services.tokens import LeaseProofs
from papaia_flow_services.worker import ControlClient, ProviderCaller, RemoteWorker

PROOF_KEY = b"p" * 32
PSEUDONYMS = Pseudonyms(b"n" * 32)


@dataclass
class Rig:
    env: Env
    ca: Pki
    interp: Interpreter
    registry: Registry
    actions: PgActions
    control_url: str
    auth: StepAuth
    stack: AsyncExitStack
    protocol: WorkerProtocol
    clients: list[httpx.AsyncClient] = field(default_factory=list)

    async def provider(self, name: str, app: Any) -> str:
        """Serve a provider app over mTLS (provider certificate, worker CA)."""
        files = self.ca.write(f"srv-{name}", self.ca.provider_ca.issue_provider(name))
        url = await self.stack.enter_async_context(aserve(app, files, self.ca.ca_file("worker")))
        return url.replace("localhost", "127.0.0.1")

    async def client(self, files: Files, ca_role: str, base_url: str = "") -> httpx.AsyncClient:
        ctx = client_context(files.cert, files.key, self.ca.ca_file(ca_role))
        http = httpx.AsyncClient(base_url=base_url, verify=ctx)
        self.clients.append(http)
        return http

    async def worker(self, pool: str = "default", name: str = "w1", **kw: Any) -> RemoteWorker:
        files = self.ca.worker(pool, name)
        control = ControlClient(await self.client(files, "service", self.control_url))
        caller = ProviderCaller(control, await self.client(files, "provider"), callback_wait_s=0.5)
        return RemoteWorker(control, caller, poll_s=0.05, heartbeat_s=0.2, **kw)

    async def start(
        self, text: str, event: Any = None, capabilities: dict[str, str] | None = None
    ) -> int:
        """Start a run; ``capabilities`` are the hashes of its lock file."""
        workflow = self.interp.load(text, capabilities=capabilities)
        return await self.env.layer.start(
            self.interp.run_start(workflow, event or {"id": "e-1", "data": {}}, trigger="manual")
        )

    async def state(self, run_id: int) -> str:
        return (await self.env.layer.run(run_id)).state

    async def until(
        self, worker: RemoteWorker, run_id: int, states: set[str], rounds: int = 200
    ) -> str:
        for _ in range(rounds):
            state = await self.state(run_id)
            if state in states:
                await worker.idle()
                return await self.state(run_id)
            await worker.round()
            await self.env.layer.wake_due()
            await asyncio.sleep(0.02)
        raise AssertionError(f"run {run_id} still {await self.state(run_id)}")


@asynccontextmanager
async def rig(
    dsn: str,
    tmp_path: Path,
    evaluator: Evaluator,
    connections: Any = None,
    step_auth: StepAuth | None = None,
) -> AsyncIterator[Rig]:
    interp = Interpreter(evaluator)
    async with engine(dsn, planner=interp) as env, AsyncExitStack() as stack:
        await reset_contract(dsn)
        await reset_governance(dsn)
        ca = Pki.create(tmp_path / "pki")
        registry = Registry(env.pool)
        actions = PgActions(env.pool, poll_step_s=0.05)
        auth = step_auth or StepAuth({}, None, None, None)
        protocol = WorkerProtocol(
            env.layer,
            interp,
            registry,
            actions,
            LeaseProofs(PROOF_KEY),
            auth,
            callback_base="https://flow-ingress.example:8443",
            ingress=PgIngress(env.pool, b"k" * 32),
            access_log=AccessLog(env.pool, PSEUDONYMS),
            connections=connections,
            state=StateStore(env.pool),
        )
        url = await stack.enter_async_context(
            aserve(
                protocol.secured_app(Revocations(None)), ca.server("control"), ca.ca_file("worker")
            )
        )
        r = Rig(env, ca, interp, registry, actions, url, auth, stack, protocol)
        try:
            yield r
        finally:
            for http in r.clients:
                await http.aclose()
