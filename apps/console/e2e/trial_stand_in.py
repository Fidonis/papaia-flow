"""Test runs with reads under the person, for the browser tests (FLO-06; ADR 0180).

flow-control as far as a test run goes: the custody of the silent sign-in
(redeemed at the test issuer with the key of ``flow-engine``), the reads of
test runs with their worker protocol, and one worker that claims them and
calls the stand-in target ``paperless`` directly. The target records every
call with the person and audience of its context assertion and keeps every
document a write would create, so the browser test sees that the reading
step was read as Anna and that nothing was filed. The walk of the test run is
flow-api's own (:mod:`papaia_flow_services.trial`); the exchange of the held
token for the step's audience is a stand-in of the identity provider.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from types import MethodType, SimpleNamespace
from typing import Any

import httpx
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from papaia_flow_contract.context import ContextAssertions, ContextVerifier
from papaia_flow_contract.registry import Target
from papaia_flow_contract.tls import Peer
from papaia_flow_interpreter.evaluator import Evaluator
from papaia_flow_release.environment import Environment
from papaia_flow_sdk.app import ActionFailure, provider_app
from papaia_flow_services import trial
from papaia_flow_services.api import FlowApi
from papaia_flow_services.control_api import WorkerProtocol
from papaia_flow_services.exchange import ExchangeError, KeycloakExchange, StepAuth, StepToken
from papaia_flow_services.oidc import Jwks
from papaia_flow_services.problems import ApiError
from papaia_flow_services.tokens import LeaseProofs
from papaia_flow_services.trial_reads import TrialReads
from papaia_flow_services.trial_sign_in import TrialCommands, TrialCustody
from papaia_flow_services.wiring import with_delegation
from papaia_flow_services.worker import ControlClient, ProviderCaller, RemoteWorker

ENGINE_KEY = ec.generate_private_key(ec.SECP256R1())
ENGINE_KID = "flow-engine-e2e"
CONTEXT_KEY = ec.generate_private_key(ec.SECP256R1())
AUDIENCE = "mcp-paperless"
WORKFLOW = "antrag-probe"
ENDPOINT = "https://paperless.provider.flow.internal"
# RA1 in short: read the application as the person, approve it, file it in K1.
DEFINITION = """\
apiVersion: flow.papaia/v1beta1
kind: Workflow
metadata: {name: antrag-probe, folder: demo}
spec:
  data_class: internal
  run_as: {mode: caller, identity: svc-flow-ra1}
  triggers:
    - {id: start, type: manual@1}
  steps:
    - id: lesen
      type: paperless/search@1
      timeout: 30s
      input: {query: "${trigger.data.nummer}"}
    - id: entscheiden
      type: block@1
      as: service
      steps:
        - id: pruefen
          type: approval@1
          title: "Antrag ${trigger.data.nummer}"
          assignees: {groups: [accounting]}
          outcomes: [approve, reject]
        - id: ablegen
          type: paperless/store@1
          input: {title: "${steps.lesen.output.title}", folder: K1}
"""


def _action(name: str, effect: str) -> dict[str, Any]:
    return {
        "name": name,
        "version": 1,
        "title": {"en": name},
        "effect": effect,
        "retry": "safe",
        "input_schema": {"type": "object"},
        "output_schema": {"type": "object"},
        "errors": ["retryable"],
    }


MANIFEST: dict[str, Any] = {
    "apiVersion": "provider.flow.papaia/v1alpha",
    "kind": "Provider",
    "metadata": {
        "name": "paperless",
        "vendor": "fidonis",
        "version": "1.0.0",
        "license": "MIT",
        "contract": "v1alpha",
    },
    "spec": {
        "endpoint": {"base_path": "/v1"},
        "actions": [_action("search", "read"), _action("store", "write")],
    },
}


class Exchange:
    """The identity provider's exchange for the step: one audience, same person."""

    async def for_caller(self, subject_token: str, audience: str, *, subject: str) -> StepToken:
        return StepToken(f"step-{secrets.token_hex(8)}", subject, time.time() + 240)

    async def for_service(self, identity: str, audience: str) -> StepToken:
        raise ExchangeError("refused", "no service account in the browser tests")


class Registry:
    async def target(self, provider: str) -> Target:
        if provider != "paperless":
            raise LookupError(provider)
        return Target(
            "paperless",
            ENDPOINT,
            "direct",
            "platform",
            "accepted",
            effects=(("search", "read"), ("store", "write")),
        )


@dataclass
class Paperless:
    """The stand-in target: who called what, and the documents of K1."""

    calls: list[dict[str, Any]] = field(default_factory=list)
    documents: list[Any] = field(default_factory=list)

    def app(self) -> Any:
        async def search(data: Any, call: dict[str, Any]) -> Any:
            context = call.get("context") or {}
            self.calls.append(
                {"action": "search", "sub": context.get("sub"), "aud": context.get("aud")}
            )
            if data.get("query") == "R-0":
                raise ActionFailure("permanent", "no such application")
            return {"title": f"Antrag {data.get('query')}", "seiten": 2}

        async def store(data: Any, call: dict[str, Any]) -> Any:
            self.calls.append({"action": "store"})
            self.documents.append(data)
            return {"stored": True}

        verifier = ContextVerifier("urn:flow:e2e", AUDIENCE, {"ctx": CONTEXT_KEY.public_key()})
        return provider_app(MANIFEST, actions={"search": search, "store": store}, context=verifier)


class _Peer:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        scope.setdefault("state", {})["peer"] = Peer("worker", "e2e", "default", 1, 4e9)
        await self.app(scope, receive, send)


class _ReadsOnly(WorkerProtocol):
    """The worker protocol without runs: only the reads of test runs are due."""

    async def claim(self, request: Request) -> Response:
        return JSONResponse({"claims": []})

    async def compensation_claim(self, request: Request) -> Response:
        return JSONResponse({"compensation": None})


class _Guard:
    # Anna holds no right of use of a service account here (FLO-27-A5).
    principal = SimpleNamespace(service_accounts=frozenset())

    def require(self, *_args: Any) -> None:
        return None

    def decide(self, *_args: Any) -> Any:
        return SimpleNamespace(allowed=True, obligations=frozenset())


class TrialStack:
    """flow-control's side of a test run and the worker that reads for it."""

    def __init__(self, http: httpx.AsyncClient, idp: str, issuer: str) -> None:
        engine = KeycloakExchange(
            token_url=idp + "/token",
            issuer=issuer,
            client_id="flow-engine",
            client_key=ENGINE_KEY,
            kid=ENGINE_KID,
            keys=Jwks(idp + "/jwks", http),
            http=http,
        )
        self.custody = TrialCustody(engine)
        auth = StepAuth(
            resources={"paperless": AUDIENCE},
            exchange=Exchange(),
            assertions=ContextAssertions(CONTEXT_KEY, "ctx", "urn:flow:e2e", "e2e"),
            vault=None,
            trials=self.custody,
        )
        self.reads = TrialReads(auth, Registry())
        self.target = Paperless()
        self.evaluator: Evaluator | None = None

        async def record(**_row: Any) -> None:
            return None

        self._handlers = {
            **TrialCommands(self.custody, record).handlers(),
            **self.reads.handlers(),
        }

    @staticmethod
    def engine_jwks() -> dict[str, Any]:
        return ContextAssertions(ENGINE_KEY, ENGINE_KID, "", "").jwks()

    async def send(self, name: str, args: dict[str, Any], command_id: str) -> Any:
        if name == "record_test_run":
            return {"recorded": True}
        return await self._handlers[name](args)

    def _api(self) -> Any:
        if self.evaluator is None:
            self.evaluator = Evaluator()

        async def manifest(provider: str) -> dict[str, Any]:
            if provider != "paperless":
                raise LookupError(provider)
            return MANIFEST

        async def history(_name: str) -> list[dict[str, Any]]:
            return []

        api = SimpleNamespace(
            interpreter=SimpleNamespace(evaluator=self.evaluator),
            control=self,
            _manifest=manifest,
            _actor=lambda call: call.principal.person_id or call.principal.subject,
            _wf=lambda folder, workflow="": (folder, workflow),
            # flow-api's own type, so a new field of the environment takes the
            # value the wiring sets; this flow-api names no holder of the
            # delegation key (FLOW_DELEGATION_UPSTREAM unset).
            environment=with_delegation({}, Environment("e2e")),
            deployments=SimpleNamespace(history=history),
            declared_accounts=None,
        )
        # The right of use of a service account as flow-api checks it (FLO-27-A5).
        api._account_selectable = MethodType(FlowApi._account_selectable, api)
        api._usable_accounts = MethodType(FlowApi._usable_accounts, api)
        return api

    def routes(self, person: Any) -> list[Route]:
        async def test_run(request: Request) -> Response:
            found = await person(request)
            if isinstance(found, Response):
                return found
            if request.path_params["name"] != WORKFLOW:
                return JSONResponse({"code": "FLOW-API-NOT-FOUND"}, status_code=404)
            body = await request.json()
            if not isinstance(body, dict) or "definition" in body:
                return JSONResponse({"code": "FLOW-API-INVALID-REQUEST"}, status_code=400)
            call = SimpleNamespace(
                body={**body, "definition": DEFINITION},
                principal=found,
                guard=_Guard(),
                command=secrets.token_hex(32),
                params={},
            )
            try:
                status, result = await trial.test_run_definition(self._api(), call)
            except ApiError as exc:
                return JSONResponse({"code": exc.code}, status_code=exc.status)
            return JSONResponse(result, status_code=status)

        async def seen(request: Request) -> Response:
            """What the target saw (the test's view, not a route of flow-api)."""
            found = await person(request)
            if isinstance(found, Response):
                return found
            seen = {"calls": self.target.calls, "documents": len(self.target.documents)}
            return JSONResponse(seen)

        return [
            Route("/api/v1/workflows/{name}/test-run", test_run, methods=["POST"]),
            Route("/api/v1/test/paperless", seen),
        ]

    async def work(self) -> None:
        """One worker that claims the reads of test runs until cancelled."""
        protocol = _ReadsOnly(
            None,  # type: ignore[arg-type] - a test run touches no run
            None,  # type: ignore[arg-type]
            Registry(),  # type: ignore[arg-type]
            None,  # type: ignore[arg-type]
            LeaseProofs(secrets.token_bytes(32)),
            self.reads.auth,
            callback_base="https://control.flow.internal",
            trial_reads=self.reads,
        )
        async with (
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=_Peer(protocol.app())),
                base_url="https://control.flow.internal",
            ) as control_http,
            httpx.AsyncClient(transport=httpx.ASGITransport(app=self.target.app())) as provider,
        ):
            control = ControlClient(control_http)
            worker = RemoteWorker(control, ProviderCaller(control, provider), poll_s=0.05)
            try:
                await worker.run(asyncio.Event())
            finally:
                if self.evaluator is not None:
                    self.evaluator.close()
