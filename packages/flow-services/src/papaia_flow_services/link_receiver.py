"""The receiver for events of add-ons (ADR 0115):
``POST /links/{add-on}/events/{event}``.

An application of an add-on calls it when something happened. The delivery
is signed with the signing secret of the link (HMAC, the profile of
:mod:`papaia_flow_contract.signing`, five minutes of tolerance) over
``<webhook-id>.<webhook-timestamp>.<add-on>/<event>``, a line feed and the
body: a delivery is good for the event it was signed for only. What the
receiver does with a delivery:

* no valid signature, also for an add-on or event name nobody knows:
  ``401``, nothing is stored; the answers do not differ;
* a delivery whose message id already left a row within the tolerance: the
  answer of the first time, nothing new is stored;
* signed, but not what the approved declaration says (foreign source,
  undeclared event, link never approved): ``403`` and one row ``refused``
  without the body, which flow-control puts on the governance chain;
* link suspended: ``410``, the event is kept in quarantine; retired: ``410``,
  nothing is kept;
* the body does not map to an event, or the event data violates the
  declared schema: ``202`` with status ``quarantined``; the body is kept for
  a replay after the declaration was corrected;
* else one CloudEvents envelope per active subscription goes into the
  existing event path (:meth:`PgIngress.deliver`): deduplication by source
  and id, rate limit and backlog as for every provider, ``202``.

A link derived from the platform catalog (ADR 0136) also takes the profile of
the platform's event contract (papaia-kit ``contract/events.md``, add-on API
generation 23), which the core wires and every add-on's sender speaks: the
signature is that of Standard Webhooks over ``<webhook-id>.<webhook-timestamp>.
<body>`` without the target (the core's secret belongs to this one pair of
entry and receiver, so it binds the delivery already), ``source`` is the entry
id and ``type`` is ``<entry id>/<event>@<version>``. Such a link keeps taking
the profile above as well.

The receiver changes no link and approves nothing. It evaluates the ``map``
of a declaration in the sandbox of the expression language; the root is
``input`` with ``body`` and ``headers`` (signature and credentials left
out). Event data stays untrusted content, whoever signed it.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import logging
import secrets as random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

import asyncpg
import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from papaia_flow_contract import limits, link
from papaia_flow_contract.ingress import (
    BackpressureError,
    ContractError,
    PgIngress,
    TooLargeError,
)
from papaia_flow_contract.signing import WINDOW_S, SignatureError, SigningKeys, verify
from papaia_flow_interpreter.evaluator import Evaluator, ExpressionFailedError
from papaia_flow_services import links
from papaia_flow_services.links_api import LINK_SECRETS_PATH

# The route of a delivery; the platform core renders its address up to
# /events (ADR 0204), the sender appends the event.
ROUTE = "/links/{addon}/events/{event}"

log = logging.getLogger("flow.ingress.links")

BODY_MAX_BYTES = limits.ENVELOPE_MAX_BYTES
REPLAY_BATCH = 20
# Headers an expression of a map never sees.
_HIDDEN = ("webhook-signature", "authorization", "cookie", "proxy-authorization")
_ENVELOPE = ("subject", "time")

SecretsOf = Callable[[str], Awaitable[tuple[bytes, ...]]]
RELAY_TIMEOUT_S = 10.0
SECRET_TTL_S = 60.0
# A wrong signature refreshes the kept secret of a link at most this often:
# whoever sends unsigned requests does not make flow-ingress call
# flow-control and its secret store per request.
SECRET_MIN_REFRESH_S = 10.0
# A message id can verify from its first arrival until the tolerance of its
# timestamp is over on both sides.
SEEN_S = 2.0 * WINDOW_S
# Verified against when a link has no secret, so the work is the same.
_NO_SECRET = random.token_bytes(32)


def octets(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` octets of UTF-8 (the tables count
    octets), never inside a character."""
    raw = text.encode("utf-8")
    return text if len(raw) <= limit else raw[:limit].decode("utf-8", "ignore")


@dataclass
class SecretRelay:
    """The signing secrets of a link, asked from flow-control over mTLS with
    the service certificate of flow-ingress and kept for a short time in
    memory only. No answer: no secret, so nothing verifies."""

    KEPT_MAX: ClassVar[int] = 1024

    http: httpx.AsyncClient
    base_url: str
    ttl_s: float = SECRET_TTL_S
    min_refresh_s: float = SECRET_MIN_REFRESH_S
    clock: Callable[[], float] = time.monotonic
    # add-on -> (asked at, kept until, secrets)
    _kept: dict[str, tuple[float, float, tuple[bytes, ...]]] = field(default_factory=dict)

    async def __call__(self, addon: str) -> tuple[bytes, ...]:
        now = self.clock()
        kept = self._kept.get(addon)
        if kept is not None and kept[1] > now:
            return kept[2]
        until = now + self.ttl_s
        try:
            resp = await self.http.post(
                self.base_url.rstrip("/") + LINK_SECRETS_PATH,
                json={"addon": addon},
                timeout=RELAY_TIMEOUT_S,
            )
            if resp.status_code != 200:  # noqa: PLR2004
                raise ValueError("no answer")
            secrets = tuple(base64.b64decode(v, validate=True) for v in resp.json()["secrets"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            # No answer is asked for again after the minimum interval only.
            secrets, until = (), now + self.min_refresh_s
        if len(self._kept) >= self.KEPT_MAX:
            self._kept = {k: v for k, v in self._kept.items() if v[1] > now}
        if len(self._kept) >= self.KEPT_MAX:
            self._kept.clear()
        self._kept[addon] = (now, until, secrets)
        return secrets

    def forget(self, addon: str) -> None:
        """Drop the kept answer after a signature did not verify (the secret
        may have been changed), unless it was asked for a moment ago."""
        kept = self._kept.get(addon)
        if kept is not None and self.clock() - kept[0] >= self.min_refresh_s:
            del self._kept[addon]


def _of_catalog(row: asyncpg.Record) -> bool:
    """Whether the link was derived from the platform catalog (ADR 0136)."""
    return str(row["proposed_by"] or "").startswith(links.CATALOG_AUTHOR)


def _entry_of(declaration: dict[str, Any], source: Any) -> str | None:
    """The entry id ``source`` when it names the link of ``declaration`` (the
    link name is the entry id with ``.`` and ``_`` as ``-``), else None."""
    if not isinstance(source, str) or not 0 < len(source) <= 128:  # noqa: PLR2004
        return None
    name = source.replace(".", "-").replace("_", "-")
    return source if declaration["source"] == link.SOURCE_PREFIX + name else None


@dataclass(frozen=True)
class Answer:
    status: int
    body: dict[str, Any]
    retry_after: int | None = None

    @property
    def handed_over(self) -> bool:
        return self.body.get("status") in ("accepted", "duplicate", "ignored")


class _Held(Exception):  # noqa: N818 - an outcome, not an error of the program
    """The delivery is not handed over; ``keep``: its body goes to quarantine."""

    def __init__(self, status: int, reason: str, detail: str = "", *, keep: bool) -> None:
        super().__init__(reason)
        self.status, self.reason, self.detail, self.keep = status, reason, detail, keep


def _quarantined(reason: str, detail: str = "") -> _Held:
    return _Held(202, reason, detail, keep=True)


def _refused(reason: str) -> _Held:
    return _Held(403, reason, keep=False)


@dataclass
class LinkReceiver:
    pool: asyncpg.Pool
    ingress: PgIngress
    evaluator: Evaluator
    # The signing secret of an add-on and the one before it.
    secrets_of: SecretsOf
    clock: Callable[[], float] = time.time
    # Drops a kept secret of an add-on after a signature did not verify.
    forget: Callable[[str], None] = lambda _addon: None

    # -- one delivery -----------------------------------------------------------------

    async def receive(self, addon: str, event: str, headers: dict[str, str], raw: bytes) -> Answer:
        # A name nobody knows gets exactly the answer of a wrong signature:
        # the answer tells who has no secret nothing about what exists.
        named = len(event) <= link.ENTRY_NAME_MAX and link.ENTRY_NAME.fullmatch(event)
        row = await self._link(addon) if named else None
        secrets = await self.secrets_of(addon) if row is not None else ()
        keys = SigningKeys(secrets=secrets or (_NO_SECRET,))
        try:
            try:
                msg_id = verify(
                    headers,
                    raw,
                    keys,
                    now=self.clock(),
                    # Add-on and event are part of what is signed.
                    bound=f"{addon}/{event}",
                )
            except SignatureError:
                if row is None or not _of_catalog(row):
                    raise
                # The platform's event contract: the pair's own secret binds it.
                msg_id = verify(headers, raw, keys, now=self.clock())
            if not secrets:
                raise SignatureError("missing", "the link has no signing secret")
        except SignatureError as exc:
            if row is not None:
                log.info("link %s: signature refused (%s)", addon, exc.reason)
                self.forget(addon)
            return Answer(401, {"reason": "signature"})
        if row is None:  # pragma: no cover - no secret without a link
            return Answer(401, {"reason": "signature"})
        seen = await self._seen(addon, msg_id)
        if seen is not None:
            return seen
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        try:
            if text is None:
                raise _Held(400, "body", "not UTF-8", keep=False)
            return await self._handle(row, event, text, headers)
        except _Held as held:
            await self._keep(addon, event, held, msg_id, text if held.keep else None)
            key = "status" if held.status == 202 else "reason"  # noqa: PLR2004
            value = "quarantined" if held.status == 202 else held.reason  # noqa: PLR2004
            return Answer(held.status, {key: value})
        except BackpressureError as exc:
            return Answer(429, {"reason": exc.reason}, exc.retry_after_s)

    async def _seen(self, addon: str, msg_id: str) -> Answer | None:
        """The answer a delivery with this message id got when it left a row
        (refused or quarantined) within the tolerance; None when it is new.
        What was handed over is recognised by the event path itself."""
        row = await self.pool.fetchrow(
            "SELECT state, reason FROM flow_api.link_events WHERE addon = $1"
            " AND message_id = $2 AND received_at > clock_timestamp() - make_interval(secs => $3)"
            " ORDER BY id DESC LIMIT 1",
            addon,
            octets(msg_id, 256),
            SEEN_S,
        )
        if row is None:
            return None
        if row["state"] == "refused":
            status = 400 if row["reason"] == "body" else 403  # noqa: PLR2004
            return Answer(status, {"reason": row["reason"]})
        if row["reason"] == "suspended":
            return Answer(410, {"reason": "link_suspended"})
        return Answer(202, {"status": "quarantined"})

    async def _link(self, addon: str) -> asyncpg.Record | None:
        if not link.ADDON_NAME.fullmatch(addon):
            return None
        return await self.pool.fetchrow(
            "SELECT addon, provider, state, approved_declaration, proposed_by FROM flow_api.links"
            " WHERE addon = $1",
            addon,
        )

    async def _handle(
        self, row: asyncpg.Record, event: str, text: str, headers: dict[str, str]
    ) -> Answer:
        addon = row["addon"]
        if row["state"] == "retired":
            raise _Held(410, "link_retired", keep=False)
        declaration = row["approved_declaration"]
        if declaration is None:
            raise _refused("link_not_approved")
        declared = next((e for e in declaration.get("events", []) if e["name"] == event), None)
        if declared is None:
            raise _refused("undeclared_event")
        if row["state"] != "active":
            # Suspended (OP-108): kept until the link is back or retired.
            raise _Held(410, "link_suspended", keep=True)
        try:
            body = json.loads(text)
        except ValueError as exc:
            raise _quarantined("format", "not JSON") from exc
        if declared["format"] == "cloudevents":
            envelope = self._cloudevent(declaration, declared, body, kit=_of_catalog(row))
        else:
            envelope = await self._mapped(declared, body, headers)
        schema = declared.get("data_schema")
        if isinstance(schema, dict):
            problem = link.schema_problem(schema, envelope.get("data"))
            if problem is not None:
                raise _quarantined("schema", problem)
        return await self._deliver(
            addon, row["provider"], declared, envelope, self._origin(row, declared, body)
        )

    @staticmethod
    def _origin(row: asyncpg.Record, declared: dict[str, Any], body: Any) -> str:
        """The sender of a checked event by its unreduced name (ADR 0230). The
        link name does not tell entries ``a.b`` and ``a-b`` or an add-on
        ``a-b`` apart; the entry id on the wire and the kind do. A delivery to
        a catalog link that does not state its entry (the profile before the
        platform's event contract) is named by the link only."""
        addon = str(row["addon"])
        if not _of_catalog(row):
            return f"addon:{addon}"
        entry = None
        if declared["format"] == "cloudevents":
            entry = _entry_of(row["approved_declaration"], body.get("source"))
        return f"catalog:{entry}" if entry is not None else f"link:{addon}"

    @staticmethod
    def _cloudevent(
        declaration: dict[str, Any], declared: dict[str, Any], body: Any, *, kit: bool = False
    ) -> dict[str, Any]:
        if not isinstance(body, dict) or body.get("specversion") != "1.0":
            raise _quarantined("format", "no CloudEvents envelope")
        source, kind = body.get("source"), body.get("type")
        entry = _entry_of(declaration, source) if kit else None
        if entry is not None:
            # The platform's event contract: the entry id names the link.
            if kind != f"{entry}/{declared['name']}@{declared['version']}":
                raise _refused("undeclared_event")
        else:
            if source != declaration["source"]:
                raise _refused("wrong_source")
            if kind != declared["name"]:
                raise _refused("undeclared_event")
        if not isinstance(body.get("id"), str) or not body["id"]:
            raise _quarantined("format", "id")
        out = {"id": body["id"], "data": body.get("data")}
        out.update({k: body[k] for k in _ENVELOPE if isinstance(body.get(k), str)})
        return out

    async def _mapped(
        self, declared: dict[str, Any], body: Any, headers: dict[str, str]
    ) -> dict[str, Any]:
        """The envelope fields the declared ``map`` yields for ``body``."""
        shown = {k: v for k, v in headers.items() if k not in _HIDDEN}
        roots = {
            "input": {"body": body, "headers": shown},
            "now": dt.datetime.fromtimestamp(self.clock(), dt.UTC).isoformat(),
        }

        def value(expr: Any) -> Any:
            if isinstance(expr, dict):
                return {str(k): value(v) for k, v in expr.items()}
            return self.evaluator.evaluate(str(expr), roots)

        try:
            mapped = await asyncio.to_thread(value, declared["map"])
        except ExpressionFailedError as exc:
            # The message of the sandbox names the place, never a value.
            raise _quarantined("map", octets(str(exc), 200)) from exc
        if not isinstance(mapped.get("id"), str) or not mapped["id"]:
            raise _quarantined("map", "id")
        out = {"id": mapped["id"], "data": mapped.get("data")}
        out.update({k: mapped[k] for k in _ENVELOPE if isinstance(mapped.get(k), str)})
        return out

    async def _deliver(
        self,
        addon: str,
        provider: str,
        declared: dict[str, Any],
        envelope: dict[str, Any],
        origin: str,
    ) -> Answer:
        """One envelope per active subscription; each has its own source, so
        deduplication, rate limit and backlog stay per subscription."""
        subscriptions = await self.pool.fetch(
            "SELECT id, source, epoch FROM flow_providers.subscriptions"
            " WHERE provider = $1 AND trigger = $2 AND active ORDER BY id",
            provider,
            link.capability_id(declared["name"]),
        )
        seen: set[str] = set()
        for sub in subscriptions:
            event = {
                "specversion": "1.0",
                "type": declared["name"],
                **envelope,
                "source": sub["source"],
                "flowlink": addon,
            }
            try:
                delivery = await self.ingress.deliver(
                    None, sub["id"], sub["epoch"], [event], origin=origin
                )
            except TooLargeError as exc:
                raise _quarantined("rejected", exc.reason) from exc
            except BackpressureError:
                raise
            except ContractError as exc:
                # The provider registration of the link is not usable just now.
                raise _Held(410, "link_suspended", exc.reason, keep=True) from exc
            (result,) = delivery.results
            if result.status == "rejected" and result.reason != "stale_lease":
                raise _quarantined("rejected", str(result.reason))
            seen.add(result.status)
        status = next((s for s in ("accepted", "duplicate") if s in seen), "ignored")
        return Answer(
            202, {"status": status, "id": envelope["id"], "subscriptions": len(subscriptions)}
        )

    async def _keep(
        self, addon: str, event: str, held: _Held, msg_id: str, text: str | None
    ) -> None:
        if held.status == 410 and not held.keep:  # noqa: PLR2004 - retired: nothing is kept
            return
        message = octets(msg_id, 256)
        async with self.pool.acquire() as con, con.transaction():
            # Two arrivals of one delivery at the same moment: one row.
            await con.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended('flow_api.link_event:' || $1"
                " || ':' || $2, 0))",
                addon,
                message,
            )
            await con.execute(
                "INSERT INTO flow_api.link_events (addon, event, state, reason, detail,"
                " message_id, body) SELECT $1, $2, $3, $4, $5, $6, $7 WHERE NOT EXISTS"
                " (SELECT 1 FROM flow_api.link_events WHERE addon = $1 AND message_id = $6"
                " AND received_at > clock_timestamp() - make_interval(secs => $8))",
                addon,
                octets(event, 128),
                "quarantined" if held.keep else "refused",
                "suspended" if held.reason == "link_suspended" else octets(held.reason, 64),
                # The place of a schema violation names keys of the event data.
                octets(held.detail, 1024),
                message,
                text if held.keep else None,
                SEEN_S,
            )

    # -- replay -----------------------------------------------------------------------

    async def replay_requested(self) -> int:
        """Handle the quarantined events an administrator asked to replay,
        against the declaration in force now. An event that still does not
        pass goes back to quarantine with the new reason."""
        rows = await self.pool.fetch(
            "SELECT id, addon, event, body FROM flow_api.link_events WHERE state = 'replay'"
            " ORDER BY id LIMIT $1",
            REPLAY_BATCH,
        )
        for row in rows:
            link_row = await self._link(row["addon"])
            state, reason, detail = "replayed", "", ""
            try:
                if link_row is None or row["body"] is None:
                    raise _refused("unknown_link")
                # Headers are not kept; a map that reads them does not replay.
                await self._handle(link_row, row["event"], row["body"], {})
            except _Held as held:
                state = "quarantined"
                reason = "suspended" if held.reason == "link_suspended" else held.reason
                detail = held.detail
            except BackpressureError:
                continue  # stays marked; the next pass tries again
            await self.pool.execute(
                "UPDATE flow_api.link_events SET state = $2,"
                " reason = CASE WHEN $2 = 'replayed' THEN reason ELSE $3 END,"
                " detail = CASE WHEN $2 = 'replayed' THEN detail ELSE $4 END,"
                " body = CASE WHEN $2 = 'replayed' THEN NULL ELSE body END"
                " WHERE id = $1 AND state = 'replay'",
                row["id"],
                state,
                octets(reason, 64),
                octets(detail, 1024),
            )
        return len(rows)

    async def replay_forever(self, stop: asyncio.Event, interval_s: float = 5.0) -> None:
        """Process loop of flow-ingress."""
        while not stop.is_set():
            try:
                await self.replay_requested()
            except (asyncpg.PostgresError, OSError) as exc:
                log.warning("link replay failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), interval_s)
            except TimeoutError:
                continue

    # -- HTTP -------------------------------------------------------------------------

    def app(self) -> Starlette:
        async def endpoint(request: Request) -> Response:
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > BODY_MAX_BYTES:
                return JSONResponse({"reason": "too_large"}, status_code=413)
            raw = b""
            async for chunk in request.stream():
                raw += chunk
                if len(raw) > BODY_MAX_BYTES:
                    return JSONResponse({"reason": "too_large"}, status_code=413)
            answer = await self.receive(
                request.path_params["addon"],
                request.path_params["event"],
                {k.lower(): v for k, v in request.headers.items()},
                raw,
            )
            headers = {"Cache-Control": "no-store"}
            if answer.retry_after is not None:
                headers["Retry-After"] = str(answer.retry_after)
            return JSONResponse(answer.body, status_code=answer.status, headers=headers)

        return Starlette(routes=[Route(ROUTE, endpoint, methods=["POST"])])
