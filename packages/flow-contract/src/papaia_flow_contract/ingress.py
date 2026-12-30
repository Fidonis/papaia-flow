"""Flow side of the provider contract on PostgreSQL (``flow-ingress``).

* Sessions: an instance opens a session and receives a bearer token; only its
  SHA-256 is stored.
* ``GET /subscriptions``: every call is a heartbeat when it arrives and renews
  the leases of the instance (ADR 0008 decision record). The call waits at most
  the heartbeat interval for a change of the answer.
* ``POST /events``: one transaction per delivery. The subscription row is
  locked, the epoch is checked (AR-63), every event is validated (AR-52),
  deduplicated on (source, id) within GW-26, the rate (GW-53) and the backlog
  (GW-54) are checked with the overflow rule of the subscription (OP-104),
  and accepted events and the position marker are committed together (AR-54).
  The answer is given only after the commit (AR-53, GW-55).
* Artifacts: upload with checksum, fetch with a short-lived token bound to one
  execution (AR-62).

The ingress writes only events, markers, heartbeats, lease renewals, artifacts
and audit rows (OP-07 as extended by ADR 0008); assignment of leases is the
registry's job.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import hmac
import json
import math
import secrets
import time
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract import limits, spec
from papaia_flow_contract.signing import REPLAY_S, SigningKeys
from papaia_flow_engine import switches

TOKEN_KEY_MIN_BYTES = 32
MSG_ID_MAX_BYTES = 256


class ContractError(Exception):
    """Error of a contract call with an HTTP status and a machine reason."""

    status = 400

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


class BadRequestError(ContractError):
    status = 400


class UnauthorizedError(ContractError):
    status = 401


class ForbiddenError(ContractError):
    status = 403


class NotFoundError(ContractError):
    status = 404


class ConflictError(ContractError):
    status = 409


class TooLargeError(ContractError):
    status = 413


class BackpressureError(ContractError):
    """429 with ``Retry-After`` (GW-53, GW-54, OP-104)."""

    status = 429

    def __init__(self, reason: str, retry_after_s: int) -> None:
        super().__init__(reason, f"retry after {retry_after_s} s")
        self.retry_after_s = retry_after_s


def retry_after(seconds: float) -> int:
    """Clamp a wait to the 1-60 s range of GW-54."""
    return max(limits.RETRY_AFTER_MIN_S, min(limits.RETRY_AFTER_MAX_S, math.ceil(seconds)))


@dataclass(frozen=True)
class Instance:
    id: int
    provider: str
    name: str


@dataclass(frozen=True)
class Session:
    session: str
    token: str
    contract: str = limits.CONTRACT_VERSION
    heartbeat_interval_s: float = limits.HEARTBEAT_INTERVAL_S
    lease_s: float = limits.LEASE_S


@dataclass(frozen=True)
class Subscription:
    id: str
    trigger: str
    trigger_version: int
    config: dict[str, Any]
    source: str
    position: str | None
    epoch: int
    lease_until: dt.datetime
    # Name of the trigger's connection (ADR 0089); settings and secrets come
    # from a lease redemption, never with the listing.
    connection: str | None = None


@dataclass(frozen=True)
class SubscriptionList:
    revision: str
    subscriptions: tuple[Subscription, ...]
    heartbeat_interval_s: float = limits.HEARTBEAT_INTERVAL_S
    lease_s: float = limits.LEASE_S


@dataclass(frozen=True)
class EventResult:
    id: str
    status: str  # accepted | duplicate | rejected
    reason: str | None = None
    sequence: int | None = None


@dataclass(frozen=True)
class DeliveryResult:
    results: tuple[EventResult, ...]
    position_stored: bool


@dataclass(frozen=True)
class Artifact:
    ref: str
    size: int
    sha256: str
    media_type: str
    expires_at: dt.datetime


def _hash_token(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


@dataclass
class PgIngress:
    """Flow side of the contract; one object per ``flow-ingress`` process.

    ``token_key`` signs artifact fetch tokens; it comes from the secret store
    and is at least 32 bytes long.
    """

    pool: asyncpg.Pool
    token_key: bytes
    lease_s: float = limits.LEASE_S
    long_poll_step_s: float = 0.25

    def __post_init__(self) -> None:
        if len(self.token_key) < TOKEN_KEY_MIN_BYTES:
            raise ValueError("token_key needs at least 32 bytes")

    # -- sessions -------------------------------------------------------------

    async def open_session(
        self, provider: str, instance: str, manifest_digest: str, contract: list[str]
    ) -> Session:
        if limits.CONTRACT_VERSION not in contract:
            raise ConflictError("contract_version", f"Flow speaks {limits.CONTRACT_VERSION}")
        token = secrets.token_urlsafe(32)
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT manifest_digest, state FROM flow_providers.providers WHERE name = $1",
                provider,
            )
            if row is None:
                raise ForbiddenError("unknown_provider", provider)
            if row["state"] != "accepted":
                raise ForbiddenError("provider_" + row["state"], provider)
            if row["manifest_digest"] != manifest_digest:
                # The running code must match the registered manifest (AR-34).
                raise ConflictError("manifest_digest", "differs from the registered manifest")
            await con.execute(
                "UPDATE flow_providers.instances SET closed = true"
                " WHERE provider = $1 AND instance = $2 AND NOT closed",
                provider,
                instance,
            )
            session_id: int = await con.fetchval(
                "INSERT INTO flow_providers.instances (provider, instance, token_hash, contract)"
                " VALUES ($1, $2, $3, $4) RETURNING id",
                provider,
                instance,
                _hash_token(token),
                limits.CONTRACT_VERSION,
            )
        return Session(session=str(session_id), token=token, lease_s=self.lease_s)

    async def first_delivery(self, provider: str, msg_id: str) -> bool:
        """Replay lock of signed deliveries (P-28): True the first time within 24 h."""
        if len(msg_id.encode("utf-8")) > MSG_ID_MAX_BYTES:
            raise BadRequestError("invalid_signature", "webhook-id too long")
        seen = await self.pool.fetchval(
            "INSERT INTO flow_providers.delivery_ids (provider, msg_id) VALUES ($1, $2)"
            " ON CONFLICT (provider, msg_id) DO UPDATE SET seen_at = clock_timestamp()"
            " WHERE flow_providers.delivery_ids.seen_at"
            "  < clock_timestamp() - make_interval(secs => $3)"
            " RETURNING true",
            provider,
            msg_id,
            float(REPLAY_S),
        )
        return bool(seen)

    async def signing_keys(self, provider: str, secrets_of: Any = None) -> SigningKeys:
        """Verification keys of ``provider``; shared secrets come from the key store."""
        row = await self.pool.fetchrow(
            "SELECT trust, signing_keys FROM flow_providers.providers WHERE name = $1", provider
        )
        if row is None:
            raise ForbiddenError("unknown_provider", provider)
        external = row["trust"] == "external"
        shared = () if external or secrets_of is None else tuple(secrets_of(provider))
        return SigningKeys(
            secrets=shared, public_keys=tuple(row["signing_keys"]), asymmetric_only=external
        )

    async def authenticate(self, token: str) -> Instance:
        row = await self.pool.fetchrow(
            "SELECT id, provider, instance FROM flow_providers.instances"
            " WHERE token_hash = $1 AND NOT closed",
            _hash_token(token),
        )
        if row is None:
            raise UnauthorizedError("invalid_session")
        return Instance(row["id"], row["provider"], row["instance"])

    # -- heartbeat and subscriptions -----------------------------------------

    async def subscriptions(
        self, instance: Instance, wait_s: float = 0.0, revision: str | None = None
    ) -> SubscriptionList:
        """Heartbeat on arrival, lease renewal, then wait for a change."""
        wait_s = max(0.0, min(float(limits.HEARTBEAT_INTERVAL_S), wait_s))
        await self._heartbeat(instance)
        deadline = time.monotonic() + wait_s
        while True:
            current = await self._current(instance)
            if revision is None or current.revision != revision or time.monotonic() >= deadline:
                return current
            await asyncio.sleep(min(self.long_poll_step_s, max(0.0, deadline - time.monotonic())))

    async def _heartbeat(self, instance: Instance) -> None:
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "UPDATE flow_providers.instances SET last_heartbeat = clock_timestamp(),"
                " disturbed = false WHERE id = $1",
                instance.id,
            )
            await con.execute(
                "UPDATE flow_providers.subscriptions"
                " SET lease_until = clock_timestamp() + make_interval(secs => $2)"
                " WHERE lease_instance = $1 AND active",
                instance.id,
                self.lease_s,
            )

    async def _current(self, instance: Instance) -> SubscriptionList:
        rows = await self.pool.fetch(
            "SELECT id, trigger, trigger_version, config, source, position, epoch, lease_until,"
            " connection FROM flow_providers.subscriptions"
            " WHERE lease_instance = $1 AND active ORDER BY id",
            instance.id,
        )
        subs = tuple(
            Subscription(
                r["id"],
                r["trigger"],
                r["trigger_version"],
                r["config"],
                r["source"],
                r["position"],
                r["epoch"],
                r["lease_until"],
                r["connection"],
            )
            for r in rows
        )
        # The position marker is not part of the revision: it changes with every
        # delivery and would end the long poll each time.
        basis = [[s.id, s.trigger_version, s.config, s.epoch, s.connection] for s in subs]
        revision = hashlib.sha256(spec.canonical(basis)).hexdigest()[:32]
        return SubscriptionList(revision=revision, subscriptions=subs)

    # -- delivery -------------------------------------------------------------

    async def deliver(
        self,
        instance: Instance | None,
        subscription: str,
        epoch: int,
        events: list[Any],
        position: str | None = None,
        *,
        origin: str | None = None,
    ) -> DeliveryResult:
        """Store a batch of events and the position marker in one transaction.

        ``instance`` is ``None`` for pull jobs run by Flow itself; they are
        fenced by the epoch of their poll claim (MP-f proposal 7). ``origin``
        names the sender when it is not the provider itself: the receiver of
        links states the entry or add-on (ADR 0230).
        """
        if len(events) > limits.BATCH_MAX_EVENTS:
            raise TooLargeError("batch_too_large", f"more than {limits.BATCH_MAX_EVENTS} events")
        if len(spec.canonical(events)) > limits.BATCH_MAX_BYTES:
            raise TooLargeError("batch_too_large", f"more than {limits.BATCH_MAX_BYTES} bytes")
        if position is not None and len(position.encode("utf-8")) > limits.POSITION_MAX_BYTES:
            raise BadRequestError("position_too_large", f"more than {limits.POSITION_MAX_BYTES}")
        async with self.pool.acquire() as con, con.transaction():
            sub = await con.fetchrow(
                "SELECT s.*, p.state AS provider_state FROM flow_providers.subscriptions s"
                " JOIN flow_providers.providers p ON p.name = s.provider"
                " WHERE s.id = $1 FOR UPDATE OF s",
                subscription,
            )
            if sub is None or (instance is not None and sub["provider"] != instance.provider):
                raise NotFoundError("unknown_subscription", subscription)
            await self._check_enabled(con, sub["provider"], sub["provider_state"])
            if not self._holds_lease(sub, instance, epoch):
                return DeliveryResult(
                    tuple(EventResult(_event_id(e), "rejected", "stale_lease") for e in events),
                    position_stored=False,
                )
            results: list[EventResult | None] = [None] * len(events)
            fresh: list[tuple[int, dict[str, Any]]] = []
            for i, event in enumerate(events):
                reason = _check_event(event, sub["source"], subscription) or (
                    await _check_artifacts(con, event, sub["provider"], subscription)
                )
                if reason is not None:
                    results[i] = EventResult(_event_id(event), "rejected", reason)
                    continue
                is_new = await con.fetchval(
                    "INSERT INTO flow_providers.event_keys AS k (source, event_id)"
                    " VALUES ($1, $2) ON CONFLICT (source, event_id) DO UPDATE"
                    " SET received_at = clock_timestamp()"
                    " WHERE k.received_at < clock_timestamp() - make_interval(secs => $3)"
                    " RETURNING true",
                    event["source"],
                    event["id"],
                    float(limits.DEDUP_WINDOW_S),
                )
                if is_new:
                    fresh.append((i, event))
                else:
                    results[i] = EventResult(event["id"], "duplicate")
            fresh = await self._admit(con, sub, fresh, results)
            for i, event in fresh:
                envelope = {
                    **event,
                    "flowsubscription": subscription,
                    "flowtaint": "untrusted",
                }
                seq: int = await con.fetchval(
                    "INSERT INTO flow_providers.events"
                    " (subscription, source, event_id, envelope, provider, origin)"
                    " VALUES ($1, $2, $3, $4, $5, $6) RETURNING seq",
                    subscription,
                    event["source"],
                    event["id"],
                    envelope,
                    sub["provider"],
                    origin or f"provider:{sub['provider']}",
                )
                results[i] = EventResult(event["id"], "accepted", sequence=seq)
                await _keep_artifacts(con, event)
            if position is not None:
                await con.execute(
                    "UPDATE flow_providers.subscriptions SET position = $2 WHERE id = $1",
                    subscription,
                    position,
                )
            if fresh:
                await con.execute("SELECT pg_notify('flow_providers_events', $1)", subscription)
        return DeliveryResult(
            tuple(r for r in results if r is not None), position_stored=position is not None
        )

    @staticmethod
    async def _check_enabled(con: asyncpg.Connection, provider: str, state: str) -> None:
        # OP-100: suspended and kill switch reject deliveries with 403 at once.
        if state != "accepted":
            raise ForbiddenError("provider_" + state, provider)
        killed = await switches.provider_switch(con, provider)
        if killed is not None:
            raise ForbiddenError("kill_switch", killed)

    @staticmethod
    def _holds_lease(sub: asyncpg.Record, instance: Instance | None, epoch: int) -> bool:
        if sub["epoch"] != epoch or not sub["active"]:
            return False
        if instance is None:
            return bool(sub["lease_instance"] is None)
        return bool(sub["lease_instance"] == instance.id)

    async def _admit(
        self,
        con: asyncpg.Connection,
        sub: asyncpg.Record,
        fresh: list[tuple[int, dict[str, Any]]],
        results: list[EventResult | None],
    ) -> list[tuple[int, dict[str, Any]]]:
        """Rate limit (GW-53) and backlog with overflow rule (GW-54, OP-104)."""
        if not fresh:
            return fresh
        n = len(fresh)
        rate = float(sub["rate_per_s"])
        burst = float(sub["rate_burst"])
        now: dt.datetime = await con.fetchval("SELECT clock_timestamp()")
        tokens = burst if sub["bucket_tokens"] is None else float(sub["bucket_tokens"])
        if sub["bucket_at"] is not None:
            tokens = min(burst, tokens + (now - sub["bucket_at"]).total_seconds() * rate)
        if tokens < n:
            # MP-f proposal 6: Retry-After is the time until the bucket holds the batch.
            raise BackpressureError("rate_limited", retry_after((n - tokens) / rate))
        installation: int = await con.fetchval(
            "SELECT count(*) FROM flow_providers.events WHERE NOT consumed"
        )
        if installation + n > limits.BACKLOG_PER_INSTALLATION:
            raise BackpressureError("backlog_installation", retry_after(n / rate))
        backlog: int = await con.fetchval(
            "SELECT count(*) FROM flow_providers.events WHERE subscription = $1 AND NOT consumed",
            sub["id"],
        )
        excess = backlog + n - limits.BACKLOG_PER_SUBSCRIPTION
        if excess > 0:
            rule = sub["overflow"]
            if rule == "block":
                raise BackpressureError("backlog_full", retry_after(excess / rate))
            if rule == "drop_newest":
                dropped = fresh[n - excess :] if excess < n else fresh
                fresh = fresh[: n - excess] if excess < n else []
                for i, event in dropped:
                    results[i] = EventResult(event["id"], "rejected", "dropped_overflow")
                ids = [e["id"] for _, e in dropped]
            else:  # drop_oldest
                rows = await con.fetch(
                    "UPDATE flow_providers.events SET consumed = true, dropped = true"
                    " WHERE seq IN (SELECT seq FROM flow_providers.events"
                    "  WHERE subscription = $1 AND NOT consumed ORDER BY seq LIMIT $2"
                    "  FOR UPDATE SKIP LOCKED) RETURNING event_id",
                    sub["id"],
                    min(excess, backlog),
                )
                ids = [r["event_id"] for r in rows]
            await con.execute(
                "UPDATE flow_providers.subscriptions SET dropped = dropped + $2 WHERE id = $1",
                sub["id"],
                len(ids),
            )
            await con.execute(
                "INSERT INTO flow_providers.audit (subscription, action, detail)"
                " VALUES ($1, 'dropped_overflow', $2)",
                sub["id"],
                {"rule": rule, "count": len(ids), "event_ids": ids[:100]},
            )
        await con.execute(
            "UPDATE flow_providers.subscriptions SET bucket_tokens = $2, bucket_at = $3"
            " WHERE id = $1",
            sub["id"],
            tokens - len(fresh),
            now,
        )
        return fresh

    # -- artifacts ------------------------------------------------------------

    async def put_artifact(
        self,
        instance: Instance,
        data: bytes,
        checksum: str,
        media_type: str,
        *,
        subscription: str | None = None,
        execution: str | None = None,
        ttl_s: float = limits.ARTIFACT_UNREFERENCED_TTL_S,
    ) -> Artifact:
        if len(data) > limits.ARTIFACT_MAX_BYTES:
            raise TooLargeError("artifact_too_large", f"more than {limits.ARTIFACT_MAX_BYTES}")
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(digest, checksum):
            raise BadRequestError("checksum_mismatch")
        if (subscription is None) == (execution is None):
            raise BadRequestError("binding", "bind to exactly one subscription or execution")
        ref = "art_" + secrets.token_hex(16)
        async with self.pool.acquire() as con:
            if subscription is not None:
                owner = await con.fetchval(
                    "SELECT provider FROM flow_providers.subscriptions WHERE id = $1",
                    subscription,
                )
                if owner != instance.provider:
                    raise NotFoundError("unknown_subscription", subscription)
            else:
                # Only the provider the step was handed to, within its time
                # (ADR 0080); an execution id alone proves nothing.
                granted = await con.fetchval(
                    "SELECT provider FROM flow_providers.executions"
                    " WHERE execution = $1 AND expires_at > clock_timestamp()",
                    execution,
                )
                if granted != instance.provider:
                    raise NotFoundError("unknown_execution", str(execution))
            expires: dt.datetime = await con.fetchval(
                "INSERT INTO flow_providers.artifacts (ref, provider, subscription, execution,"
                " data, size, sha256, media_type, expires_at) VALUES ($1, $2, $3, $4, $5, $6,"
                " $7, $8, clock_timestamp() + make_interval(secs => $9)) RETURNING expires_at",
                ref,
                instance.provider,
                subscription,
                execution,
                data,
                len(data),
                digest,
                media_type,
                float(ttl_s),
            )
        return Artifact(ref, len(data), digest, media_type, expires)

    def artifact_token(
        self,
        ref: str,
        execution: str,
        ttl_s: float = limits.ARTIFACT_TOKEN_TTL_S,
        *,
        input_of_run: bool = False,
    ) -> str:
        """Short-lived fetch token bound to one artifact and one execution.
        ``input_of_run``: flow-control hands an artifact of the run to a step
        (ADR 0096) after checking that it belongs to the run; such a token
        fetches it although another execution uploaded it."""
        body: dict[str, Any] = {"ref": ref, "exe": execution, "exp": int(time.time() + ttl_s)}
        if input_of_run:
            body["use"] = "input"
        claims = spec.canonical(body)
        mac = hmac.new(self.token_key, claims, hashlib.sha256).digest()
        return _b64(claims) + "." + _b64(mac)

    def _check_token(self, token: str, ref: str) -> dict[str, Any]:
        try:
            body, mac = token.split(".", 1)
            claims_raw = _unb64(body)
            expected = hmac.new(self.token_key, claims_raw, hashlib.sha256).digest()
            if not hmac.compare_digest(expected, _unb64(mac)):
                raise UnauthorizedError("invalid_token")
            claims = json.loads(claims_raw)
        except (ValueError, json.JSONDecodeError) as exc:
            raise UnauthorizedError("invalid_token") from exc
        if claims.get("ref") != ref:
            raise ForbiddenError("token_for_other_artifact")
        if int(claims.get("exp", 0)) < time.time():
            raise UnauthorizedError("token_expired")
        return dict(claims)

    async def get_artifact(self, ref: str, token: str) -> tuple[bytes, str]:
        claims = self._check_token(token, ref)
        row = await self.pool.fetchrow(
            "SELECT data, media_type, execution, referenced FROM flow_providers.artifacts"
            " WHERE ref = $1 AND (referenced OR expires_at > clock_timestamp())",
            ref,
        )
        if row is None:
            raise NotFoundError("unknown_artifact", ref)
        if claims.get("use") != "input" and row["execution"] != claims.get("exe"):
            raise ForbiddenError("token_for_other_execution")
        return bytes(row["data"]), str(row["media_type"])

    async def reference_artifact(self, ref: str, execution: str | None = None) -> None:
        """Flow marks an artifact as referenced by an event or a step; it no
        longer expires and inherits taint and data class from there (AR-62)."""
        await self.pool.execute(
            "UPDATE flow_providers.artifacts SET referenced = true, expires_at = NULL,"
            " execution = COALESCE($2, execution) WHERE ref = $1",
            ref,
            execution,
        )


def _event_id(event: Any) -> str:
    if isinstance(event, dict) and isinstance(event.get("id"), str):
        return str(event["id"])
    return ""


async def _check_artifacts(
    con: asyncpg.Connection, event: dict[str, Any], provider: str, subscription: str
) -> str | None:
    """Every artifact an event names was uploaded by this provider for this
    subscription and has not expired (AR-62, ADR 0090)."""
    refs = sorted(set(str(event.get("flowartifacts") or "").split()))
    if not refs:
        return None
    found = await con.fetchval(
        "SELECT count(*) FROM flow_providers.artifacts WHERE ref = ANY($1::text[])"
        " AND provider = $2 AND subscription = $3"
        " AND (referenced OR expires_at > clock_timestamp())",
        refs,
        provider,
        subscription,
    )
    return None if found == len(refs) else "unknown_artifact"


async def _keep_artifacts(con: asyncpg.Connection, event: dict[str, Any]) -> None:
    """Claim-check (AR-62, ADR 0090): the artifacts of an accepted event are
    referenced with it and no longer expire."""
    refs = str(event.get("flowartifacts") or "").split()
    if refs:
        await con.execute(
            "UPDATE flow_providers.artifacts SET referenced = true,"
            " expires_at = NULL WHERE ref = ANY($1::text[])",
            refs,
        )


def _check_event(event: Any, source: str, subscription: str) -> str | None:
    errors = spec.event_errors(event)
    if errors:
        return "too_large" if "GW-51" in errors[0] else "invalid_event"
    if event["source"] != source:
        return "wrong_source"
    if event.get("flowsubscription", subscription) != subscription:
        return "invalid_event"
    return None
