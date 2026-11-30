"""In-memory stand-in of the Flow side (``/provider/v1``) for the conformance suite.

It is not Flow: no database, no mTLS, one subscription, one provider. With
``signing`` set it checks the signature, time window and replay of every
request with a body like Flow does (SE-91, P-28, T-39) and answers ``401``
otherwise; ``signature_failures`` records the reasons. It records what a
provider does so that the levels ``async``, ``back_channel`` and ``stream`` of
``flow-provider-test`` can judge it:

* sessions and heartbeats (``GET /subscriptions`` long poll);
* deliveries with their epoch; ``throttle`` answers the next deliveries with
  ``429`` and ``Retry-After``; ``take_over`` raises the epoch so that the old
  lease is stale (AR-63);
* back-channel jobs (``GET /actions``, ``POST /actions/{id}/result``);
* one-time callbacks (``POST /callbacks/{id}`` with the bearer token);
* artifacts (``POST /artifacts`` with checksum and one binding,
  ``GET /artifacts/{ref}`` with a fetch token of :meth:`FlowStub.artifact_token`).

Bind it to loopback or a test network only.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract_core import limits, spec
from papaia_flow_contract_core.signing import MemoryReplayStore, SignatureError, SigningKeys, verify

PREFIX = "/provider/v1"
SUBSCRIPTION = "conformance"


@dataclass
class Delivery:
    epoch: int
    ids: list[str]
    status: int
    results: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class FlowStub:
    provider: str = ""
    trigger: str | None = None
    trigger_config: dict[str, Any] = field(default_factory=dict)
    heartbeat_interval_s: float = 1.0
    retry_after_s: int = 1
    epoch: int = 1
    throttle: int = 0
    position: str | None = None
    sessions: list[dict[str, Any]] = field(default_factory=list)
    heartbeats: list[float] = field(default_factory=list)
    deliveries: list[Delivery] = field(default_factory=list)
    accepted: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)
    jobs: dict[str, dict[str, Any]] = field(default_factory=dict)
    fetched: set[str] = field(default_factory=set)
    results: dict[str, Any] = field(default_factory=dict)
    callbacks: dict[str, str] = field(default_factory=dict)
    callback_answers: dict[str, list[Any]] = field(default_factory=dict)
    artifacts: dict[str, dict[str, Any]] = field(default_factory=dict)
    signing: SigningKeys | None = None
    signature_failures: list[str] = field(default_factory=list)
    _replay: MemoryReplayStore = field(default_factory=MemoryReplayStore)
    _tokens: set[str] = field(default_factory=set)
    _artifact_tokens: dict[str, tuple[str, str]] = field(default_factory=dict)
    _changed: asyncio.Event = field(default_factory=asyncio.Event)

    # -- control from the suite ----------------------------------------------------

    def take_over(self) -> int:
        """Another instance took the subscription: raise the epoch."""
        self.epoch += 1
        self._changed.set()
        return self.epoch

    def enqueue(self, action: str, call: dict[str, Any]) -> str:
        job_id = "job-" + secrets.token_hex(8)
        self.jobs[job_id] = {"id": job_id, "action": action, "call": call}
        return job_id

    def open_callback(self) -> tuple[str, str]:
        cb_id = "cb-" + secrets.token_hex(8)
        token = secrets.token_urlsafe(24)
        self.callbacks[cb_id] = token
        return cb_id, token

    def artifact_token(self, ref: str, execution: str, *, input_of_run: bool = False) -> str:
        """Fetch token bound to one artifact and one execution (AR-62); an
        input token fetches an artifact of another execution of the run
        (ADR 0096)."""
        token = secrets.token_urlsafe(24)
        self._artifact_tokens[token] = (ref, "" if input_of_run else execution)
        return token

    @staticmethod
    async def until(cond: Any, wait_s: float, step_s: float = 0.02) -> bool:
        loop = asyncio.get_running_loop()
        end = loop.time() + wait_s
        while not cond():
            if loop.time() >= end:
                return False
            await asyncio.sleep(step_s)
        return True

    # -- the Flow side --------------------------------------------------------------

    async def _unsigned(self, request: Request) -> Response | None:
        """``401`` when signing is required and the request fails it."""
        if self.signing is None:
            return None
        now = time.time()
        try:
            msg_id = verify(request.headers, await request.body(), self.signing, now=now)
        except SignatureError as exc:
            reason = exc.reason
        else:
            if self._replay.first(self.provider or "provider", msg_id, now):
                return None
            reason = "replay"
        self.signature_failures.append(reason)
        return JSONResponse({"type": "invalid_signature", "reason": reason}, status_code=401)

    def _authorised(self, request: Request) -> bool:
        auth = request.headers.get("authorization", "")
        return auth.startswith("Bearer ") and auth[7:] in self._tokens

    def _listing(self) -> dict[str, Any]:
        lease_until = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=limits.LEASE_S)
        subs = []
        if self.trigger is not None:
            subs.append(
                {
                    "id": SUBSCRIPTION,
                    "trigger": self.trigger,
                    "trigger_version": 1,
                    "config": self.trigger_config,
                    "source": "urn:conformance",
                    "position": self.position,
                    "epoch": self.epoch,
                    "lease_until": lease_until.isoformat(),
                }
            )
        return {
            "revision": str(self.epoch),
            "heartbeat_interval_s": self.heartbeat_interval_s,
            "lease_s": limits.LEASE_S,
            "subscriptions": subs,
        }

    def app(self) -> Starlette:  # noqa: PLR0915 - one closure per route
        def denied() -> Response:
            return JSONResponse({"type": "unauthorized"}, status_code=401)

        async def sessions(request: Request) -> Response:
            if (failed := await self._unsigned(request)) is not None:
                return failed
            body = await request.json()
            wrong = (
                isinstance(body, dict)
                and bool(self.provider)
                and body.get("provider") != self.provider
            )
            if not isinstance(body, dict) or wrong:
                return JSONResponse({"type": "invalid_request"}, status_code=400)
            token = secrets.token_urlsafe(24)
            self._tokens.add(token)
            self.sessions.append(body)
            return JSONResponse(
                {
                    "session": f"s-{len(self.sessions)}",
                    "token": token,
                    "contract": limits.CONTRACT_VERSION,
                    "heartbeat_interval_s": self.heartbeat_interval_s,
                    "lease_s": limits.LEASE_S,
                },
                status_code=201,
            )

        async def subscriptions(request: Request) -> Response:
            if not self._authorised(request):
                return denied()
            self.heartbeats.append(asyncio.get_running_loop().time())
            wait = min(float(request.query_params.get("wait", "0")), self.heartbeat_interval_s)
            if request.query_params.get("revision") == str(self.epoch) and wait > 0:
                self._changed.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._changed.wait(), wait)
            return JSONResponse(self._listing())

        async def events(request: Request) -> Response:
            if (failed := await self._unsigned(request)) is not None:
                return failed
            if not self._authorised(request):
                return denied()
            body = await request.json()
            batch = body.get("events") if isinstance(body, dict) else None
            if not isinstance(batch, list) or body.get("subscription") != SUBSCRIPTION:
                return JSONResponse({"type": "invalid_request"}, status_code=400)
            ids = [str(e.get("id")) if isinstance(e, dict) else "" for e in batch]
            epoch = body.get("epoch")
            if self.throttle > 0:
                self.throttle -= 1
                self.deliveries.append(Delivery(epoch, ids, 429))
                return JSONResponse(
                    {"type": "rate_limited"},
                    status_code=429,
                    headers={"Retry-After": str(self.retry_after_s)},
                )
            results: list[dict[str, Any]] = []
            for event, eid in zip(batch, ids, strict=True):
                if epoch != self.epoch:
                    results.append({"id": eid, "status": "rejected", "reason": "stale_lease"})
                elif spec.event_errors(event):
                    results.append({"id": eid, "status": "rejected", "reason": "invalid_event"})
                elif eid in self.accepted:
                    results.append({"id": eid, "status": "duplicate"})
                else:
                    self.accepted[eid] = (epoch, event)
                    results.append({"id": eid, "status": "accepted"})
            self.deliveries.append(Delivery(epoch, ids, 200, results))
            if epoch == self.epoch and isinstance(body.get("position"), str):
                self.position = body["position"]
            return JSONResponse({"results": results, "position_stored": epoch == self.epoch})

        async def fetch_jobs(request: Request) -> Response:
            if not self._authorised(request):
                return denied()
            wait = min(float(request.query_params.get("wait", "0")), 30.0)
            limit = int(request.query_params.get("max", "1"))

            def ready() -> list[dict[str, Any]]:
                return [j for k, j in self.jobs.items() if k not in self.fetched][:limit]

            await self.until(lambda: bool(ready()), wait)
            jobs = ready()
            self.fetched.update(j["id"] for j in jobs)
            return JSONResponse({"jobs": jobs})

        async def job_result(request: Request) -> Response:
            if (failed := await self._unsigned(request)) is not None:
                return failed
            if not self._authorised(request):
                return denied()
            job_id = request.path_params["id"]
            if job_id not in self.fetched or job_id in self.results:
                return JSONResponse({"type": "not_found"}, status_code=404)
            self.results[job_id] = await request.json()
            return Response(status_code=204)

        async def callback(request: Request) -> Response:
            if (failed := await self._unsigned(request)) is not None:
                return failed
            cb_id = request.path_params["id"]
            token = self.callbacks.get(cb_id)
            auth = request.headers.get("authorization", "")
            if token is None or not secrets.compare_digest(auth, "Bearer " + token):
                return JSONResponse({"type": "forbidden"}, status_code=403)
            answers = self.callback_answers.setdefault(cb_id, [])
            answers.append(await request.json())
            if len(answers) > 1:
                return JSONResponse({"type": "callback_used"}, status_code=409)
            return Response(status_code=204)

        async def upload(request: Request) -> Response:  # noqa: PLR0911 - one answer per case
            if (failed := await self._unsigned(request)) is not None:
                return failed
            if not self._authorised(request):
                return denied()
            data = await request.body()
            if len(data) > limits.ARTIFACT_MAX_BYTES:
                return JSONResponse({"type": "artifact_too_large"}, status_code=413)
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            if not hmac.compare_digest(digest, request.headers.get("x-flow-checksum", "")):
                return JSONResponse({"type": "checksum_mismatch"}, status_code=400)
            subscription = request.query_params.get("subscription")
            execution = request.query_params.get("execution")
            if (subscription is None) == (execution is None):
                return JSONResponse({"type": "binding"}, status_code=400)
            if subscription is not None and subscription != SUBSCRIPTION:
                return JSONResponse({"type": "unknown_subscription"}, status_code=404)
            ref = "art_" + secrets.token_hex(16)
            expires = dt.datetime.now(dt.UTC) + dt.timedelta(
                seconds=limits.ARTIFACT_UNREFERENCED_TTL_S
            )
            media_type = request.headers.get("content-type", "application/octet-stream")
            self.artifacts[ref] = {
                "data": data,
                "sha256": digest,
                "media_type": media_type,
                "subscription": subscription,
                "execution": execution,
            }
            return JSONResponse(
                {
                    "ref": ref,
                    "size": len(data),
                    "sha256": digest,
                    "media_type": media_type,
                    "expires_at": expires.isoformat(),
                },
                status_code=201,
            )

        async def fetch_artifact(request: Request) -> Response:
            ref = request.path_params["ref"]
            auth = request.headers.get("authorization", "")
            bound = self._artifact_tokens.get(auth[7:]) if auth.startswith("Bearer ") else None
            if bound is None:
                return JSONResponse({"type": "invalid_token"}, status_code=401)
            stored = self.artifacts.get(ref)
            if bound[0] != ref or stored is None or (bound[1] and stored["execution"] != bound[1]):
                return JSONResponse({"type": "forbidden"}, status_code=403)
            return Response(stored["data"], media_type=stored["media_type"])

        return Starlette(
            routes=[
                Route(PREFIX + "/sessions", sessions, methods=["POST"]),
                Route(PREFIX + "/subscriptions", subscriptions, methods=["GET"]),
                Route(PREFIX + "/events", events, methods=["POST"]),
                Route(PREFIX + "/actions", fetch_jobs, methods=["GET"]),
                Route(PREFIX + "/actions/{id}/result", job_result, methods=["POST"]),
                Route(PREFIX + "/callbacks/{id}", callback, methods=["POST"]),
                Route(PREFIX + "/artifacts", upload, methods=["POST"]),
                Route(PREFIX + "/artifacts/{ref}", fetch_artifact, methods=["GET"]),
            ]
        )
