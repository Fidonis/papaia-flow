"""HTTP binding of the Flow side of the contract (``/provider/v1``).

Follows ``documents/flow-side.v1alpha.yaml``, including the back channel
(``/actions``, ``/actions/{id}/result``, AR-61) and the callbacks of
asynchronous actions (``/callbacks/{id}``, AR-57, P-29; ADR 0035).

:func:`create_secured_app` is what the services serve (SE-91, ADR 0034): the
peer must present a provider certificate of the Flow CA (checked per request
by :class:`~papaia_flow_contract.tls.RequirePeer`), every request with a body
must carry a valid signature after the Standard Webhooks profile with a
delivery id not seen within 24 h, and the provider of a session or callback
must be the provider of the certificate. :func:`create_app` alone has none
of this and is only for tests inside one process; callbacks need the peer
identity and are refused there.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from papaia_flow_contract import answer as limits_answer
from papaia_flow_contract import ingress as ing
from papaia_flow_contract import limits
from papaia_flow_contract.actions import PgActions
from papaia_flow_contract.answers import AnswerWaits
from papaia_flow_contract.load_shed import LoadGate, LoadShed
from papaia_flow_contract.metrics import LabelRefusedError, Registry
from papaia_flow_contract.signing import SignatureError, verify
from papaia_flow_contract.tls import Peer, RequirePeer, Revocations

PREFIX = "/provider/v1"
# Envelope of a delivery around the batch: subscription, epoch and marker.
_DELIVERY_OVERHEAD = 8 * 1024


def _problem(status: int, reason: str, detail: str = "", **headers: str) -> JSONResponse:
    body: dict[str, Any] = {"reason": reason}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, headers=headers or None)


def _bearer(request: Request) -> str:
    value = request.headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ing.UnauthorizedError("missing_token")
    return token.strip()


async def _json(request: Request, max_bytes: int) -> Any:
    raw = await _body(request, max_bytes)
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ing.BadRequestError("invalid_json") from exc


async def _body(request: Request, max_bytes: int) -> bytes:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > max_bytes:
        raise ing.TooLargeError("body_too_large", f"more than {max_bytes} bytes")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > max_bytes:
            raise ing.TooLargeError("body_too_large", f"more than {max_bytes} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _peer(request: Request) -> Peer | None:
    peer = request.scope.get("state", {}).get("peer")
    return peer if isinstance(peer, Peer) else None


async def _instance(ingress: ing.PgIngress, request: Request) -> ing.Instance:
    """Session of the bearer token; with mTLS bound to the provider of the certificate."""
    instance = await ingress.authenticate(_bearer(request))
    peer = _peer(request)
    if peer is not None and peer.id != instance.provider:
        raise ing.ForbiddenError("wrong_identity", "session of another provider")
    return instance


# Relay of a secret redemption to flow-control (ADR 0053): provider
# certificate (PEM) and signed request in, status and answer out. The answer
# is sealed to the provider; flow-ingress passes it on and keeps nothing.
Relay = Callable[[str, Any], Awaitable[tuple[int, Any]]]
REDEMPTION_MAX_BYTES = 4 * 1024


def _client_certificate(request: Request) -> str:
    chain = (request.scope.get("extensions", {}).get("tls") or {}).get("client_cert_chain") or []
    if not chain or not isinstance(chain[0], str):
        raise ing.ForbiddenError("mtls_required", "a redemption needs the provider certificate")
    return chain[0]


def create_app(  # noqa: PLR0915 - one closure per route
    ingress: ing.PgIngress,
    actions: PgActions | None = None,
    relay: Relay | None = None,
    registry: Registry | None = None,
    answers: AnswerWaits | None = None,
) -> Starlette:
    actions = actions or PgActions(ingress.pool)
    # Answers to the callers of webhooks (ADR 0121).
    waits = answers or AnswerWaits(ingress.pool, registry=registry)
    # OP-27: delivered, duplicate, rejected and throttled events per provider.
    events_total = (registry or Registry()).counter(
        "flow_ingress_events_total",
        "Events offered by providers, by provider and outcome.",
        ["provider", "outcome"],
    )

    def _count(provider: str, outcome: str, n: int = 1) -> None:
        with contextlib.suppress(LabelRefusedError):
            events_total.inc(n, provider=provider, outcome=outcome)

    async def sessions(request: Request) -> Response:
        body = await _json(request, 16 * 1024)
        if not isinstance(body, dict):
            raise ing.BadRequestError("invalid_request")
        try:
            provider = str(body["provider"])
            instance = str(body["instance"])
            digest = str(body["manifest_digest"])
            contract = [str(v) for v in body["contract"]]
        except (KeyError, TypeError) as exc:
            raise ing.BadRequestError("invalid_request", str(exc)) from exc
        peer = _peer(request)
        if peer is not None and peer.id != provider:
            raise ing.ForbiddenError("wrong_identity", "certificate of another provider")
        session = await ingress.open_session(provider, instance, digest, contract)
        return JSONResponse(
            {
                "session": session.session,
                "token": session.token,
                "contract": session.contract,
                "heartbeat_interval_s": session.heartbeat_interval_s,
                "lease_s": session.lease_s,
            },
            status_code=201,
        )

    async def subscriptions(request: Request) -> Response:
        instance = await _instance(ingress, request)
        try:
            wait = float(request.query_params.get("wait", "0"))
        except ValueError as exc:
            raise ing.BadRequestError("invalid_wait") from exc
        listing = await ingress.subscriptions(
            instance, wait_s=wait, revision=request.query_params.get("revision")
        )
        return JSONResponse(
            {
                "revision": listing.revision,
                "heartbeat_interval_s": listing.heartbeat_interval_s,
                "lease_s": listing.lease_s,
                "subscriptions": [
                    {
                        "id": s.id,
                        "trigger": s.trigger,
                        "trigger_version": s.trigger_version,
                        "config": s.config,
                        "source": s.source,
                        "position": s.position,
                        "epoch": s.epoch,
                        "lease_until": s.lease_until.isoformat(),
                        **({"connection": s.connection} if s.connection else {}),
                    }
                    for s in listing.subscriptions
                ],
            }
        )

    async def events(request: Request) -> Response:
        instance = await _instance(ingress, request)
        body = await _json(request, limits.BATCH_MAX_BYTES + _DELIVERY_OVERHEAD)
        if not isinstance(body, dict) or not isinstance(body.get("events"), list):
            raise ing.BadRequestError("invalid_request")
        subscription = body.get("subscription")
        epoch = body.get("epoch")
        position = body.get("position")
        if not isinstance(subscription, str) or not isinstance(epoch, int):
            raise ing.BadRequestError("invalid_request", "subscription and epoch are required")
        if position is not None and not isinstance(position, str):
            raise ing.BadRequestError("invalid_request", "position is a string")
        try:
            result = await ingress.deliver(instance, subscription, epoch, body["events"], position)
        except ing.BackpressureError:
            _count(instance.provider, "throttled", max(1, len(body["events"])))
            raise
        for r in result.results:
            _count(instance.provider, r.status)
        return JSONResponse(
            {
                "results": [
                    {
                        k: v
                        for k, v in {
                            "id": r.id,
                            "status": r.status,
                            "reason": r.reason,
                            "sequence": r.sequence,
                        }.items()
                        if v is not None
                    }
                    for r in result.results
                ],
                "position_stored": result.position_stored,
            }
        )

    async def await_answer(request: Request) -> Response:
        instance = await _instance(ingress, request)
        query = request.query_params
        subscription, event_id = query.get("subscription"), query.get("event")
        if not subscription or not event_id:
            raise ing.BadRequestError("invalid_request", "subscription and event are required")
        try:
            wait = float(query.get("wait", "0"))
        except ValueError as exc:
            raise ing.BadRequestError("invalid_wait") from exc
        if not 0 <= wait <= limits_answer.TIMEOUT_MAX_S:
            raise ing.BadRequestError("invalid_wait")
        state = await waits.wait(instance, subscription, event_id, wait)
        return JSONResponse(state, headers={"cache-control": "no-store"})

    async def upload(request: Request) -> Response:
        instance = await _instance(ingress, request)
        checksum = request.headers.get("x-flow-checksum", "")
        data = await _body(request, limits.ARTIFACT_MAX_BYTES)
        art = await ingress.put_artifact(
            instance,
            data,
            checksum,
            request.headers.get("content-type", "application/octet-stream"),
            subscription=request.query_params.get("subscription"),
            execution=request.query_params.get("execution"),
        )
        return JSONResponse(
            {
                "ref": art.ref,
                "size": art.size,
                "sha256": art.sha256,
                "media_type": art.media_type,
                "expires_at": art.expires_at.isoformat(),
            },
            status_code=201,
        )

    async def fetch(request: Request) -> Response:
        data, media_type = await ingress.get_artifact(request.path_params["ref"], _bearer(request))
        return Response(data, media_type=media_type)

    async def fetch_jobs(request: Request) -> Response:
        instance = await _instance(ingress, request)
        try:
            max_jobs = int(request.query_params.get("max", "1"))
            wait = float(request.query_params.get("wait", "0"))
        except ValueError as exc:
            raise ing.BadRequestError("invalid_query") from exc
        jobs = await actions.fetch(instance, max_jobs, wait)
        return JSONResponse(
            {"jobs": [{"id": j.id, "action": j.action, "call": j.call} for j in jobs]}
        )

    async def job_result(request: Request) -> Response:
        instance = await _instance(ingress, request)
        answer = await _json(request, limits.ENVELOPE_MAX_BYTES * 16)
        await actions.answer(instance, request.path_params["id"], answer)
        return Response(status_code=204)

    async def callback(request: Request) -> Response:
        peer = _peer(request)
        if peer is None:
            raise ing.ForbiddenError("mtls_required", "callbacks need the provider certificate")
        answer = await _json(request, limits.ENVELOPE_MAX_BYTES * 16)
        await actions.callback(request.path_params["id"], _bearer(request), peer.id, answer)
        return Response(status_code=204)

    async def redeem(request: Request) -> Response:
        """SE-93, P-41: relayed to flow-control, which checks certificate,
        signature and reference itself; nothing is cached here."""
        if _peer(request) is None:
            raise ing.ForbiddenError("mtls_required", "a redemption needs the provider certificate")
        certificate = _client_certificate(request)
        body = await _json(request, REDEMPTION_MAX_BYTES)
        if relay is None:
            raise ing.NotFoundError("not_found", "secret redemption is not offered")
        status, answer = await relay(certificate, body)
        return JSONResponse(answer, status_code=status, headers={"cache-control": "no-store"})

    async def on_error(request: Request, exc: Exception) -> Response:
        if not isinstance(exc, ing.ContractError):  # pragma: no cover - registered for it
            raise exc
        if isinstance(exc, ing.BackpressureError):
            return _problem(429, exc.reason, exc.detail, **{"Retry-After": str(exc.retry_after_s)})
        return _problem(exc.status, exc.reason, exc.detail)

    return Starlette(
        routes=[
            Route(PREFIX + "/sessions", sessions, methods=["POST"]),
            Route(PREFIX + "/subscriptions", subscriptions, methods=["GET"]),
            Route(PREFIX + "/events", events, methods=["POST"]),
            Route(PREFIX + "/answers", await_answer, methods=["GET"]),
            Route(PREFIX + "/artifacts", upload, methods=["POST"]),
            Route(PREFIX + "/artifacts/{ref}", fetch, methods=["GET"]),
            Route(PREFIX + "/actions", fetch_jobs, methods=["GET"]),
            Route(PREFIX + "/actions/{id}/result", job_result, methods=["POST"]),
            Route(PREFIX + "/callbacks/{id}", callback, methods=["POST"]),
            Route(PREFIX + "/secret-redemptions", redeem, methods=["POST"]),
        ],
        exception_handlers={ing.ContractError: on_error},
    )


@dataclass(frozen=True)
class Security:
    """mTLS and signed delivery of the Flow side (SE-91)."""

    revocations: Revocations
    secrets_of: Callable[[str], Iterable[bytes]] | None = None
    clock: Callable[[], float] = field(default=time.time)


class SignedDelivery:
    """ASGI middleware: signature, time window and replay lock (SE-91 (c), P-28)."""

    def __init__(self, app: ASGIApp, ingress: ing.PgIngress, security: Security) -> None:
        self.app = app
        self.ingress = ingress
        self.security = security

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD"):
            await self.app(scope, receive, send)
            return
        limit = limits.ARTIFACT_MAX_BYTES + _DELIVERY_OVERHEAD
        chunks: list[bytes] = []
        size = 0
        more = True
        while more:
            message = await receive()
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > limit:
                await _send_problem(send, 413, "body_too_large")
                return
            chunks.append(chunk)
            more = message.get("more_body", False)
        body = b"".join(chunks)
        peer: Peer = scope["state"]["peer"]
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        try:
            keys = await self.ingress.signing_keys(peer.id, self.security.secrets_of)
            msg_id = verify(headers, body, keys, now=self.security.clock())
            if not await self.ingress.first_delivery(peer.id, msg_id):
                await _send_problem(send, 409, "replayed_delivery")
                return
        except SignatureError as exc:
            await _send_problem(send, 401, "invalid_signature", exc.reason)
            return
        except ing.ContractError as exc:
            await _send_problem(send, exc.status, exc.reason, exc.detail)
            return
        sent = False

        async def replay() -> Message:
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        await self.app(scope, replay, send)


async def _send_problem(send: Send, status: int, reason: str, detail: str = "") -> None:
    response = _problem(status, reason, detail)
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": response.body})


def create_secured_app(
    ingress: ing.PgIngress,
    security: Security,
    actions: PgActions | None = None,
    relay: Relay | None = None,
    registry: Registry | None = None,
    *,
    gate: LoadGate | None = None,
    answers: AnswerWaits | None = None,
) -> ASGIApp:
    """The Flow side as the services serve it: mTLS identity, then load
    shedding (ADR 0110), then signature."""
    inner: ASGIApp = SignedDelivery(
        create_app(ingress, actions, relay, registry, answers), ingress, security
    )
    if gate is not None:
        inner = LoadShed(inner, gate, registry=registry)
    return RequirePeer(inner, "provider", security.revocations, clock=security.clock)
