"""One-time secret references and their redemption (SE-93, P-41, OP-85, B-19; ADR 0053).

At the claim of a step whose connection holds a secret the contract of the
provider declares (``spec.connection.secrets``, FLOW-112), flow-control
issues a reference bound to the step execution (run, step, fence), the
connection and the provider the step calls; the worker passes it on and never sees a value.
The provider redeems it at flow-ingress, which relays the request with the
provider certificate to flow-control. flow-control then checks, itself:

* the certificate: provider CA, validity, not revoked; the provider it names
  is the provider of the reference;
* the request: signed with the certificate's key (``sealing``);
* the reference: known, not redeemed, younger than 30 s (P-41); it is spent
  by the first redemption, also a refused one;
* the connection: still in force and bound to that provider (SE-58);
* the provider: accepted, trust ``platform`` or ``operator``, egress
  enforced through ``flow-egress`` (SE-93);
* the names: only secrets the contract of the provider declares are handed
  out (FLOW-112); a reference of a step whose connection holds none of them
  is refused ``no_secret``;
* the sharing (ADR 0158): the connection is still shared with the identity
  that uses it, the identity of the run for a step, the identity the
  subscribing workflow runs as for a trigger. A delivery of a notification
  was checked as the service identity when its reference was issued.

The values are sealed to the provider's ephemeral key. Every redemption,
delivered or refused, is an entry of the governance chain and a row of the
access log, never with a value.

Triggers (ADR 0089): a poll of a trigger with a connection gets a reference
bound to the subscription and the epoch of the poll claim. A trigger provider
with a standing connection (stream, push) names its lease instead
(``lease.<epoch>.<time>.<subscription>``, signed like any request): it is
answered when the certificate's provider holds the lease of the subscription
at that epoch and the time is within 30 s. Both answers also carry the name
and settings of the connection; a connection without secrets gets its
settings and an empty sealed set.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import asyncpg
from cryptography import x509

from papaia_flow_contract import sealing
from papaia_flow_contract.registry import Registry
from papaia_flow_contract.tls import Revocations
from papaia_flow_engine.interface import RunNotFoundError, RunView
from papaia_flow_release.environment import ConnectionBinding
from papaia_flow_services import declared_secrets, governance, platform_audit
from papaia_flow_services.connection_use import ConnectionUseRule
from papaia_flow_services.governance import AccessLog, AccessRecord, argument_hash
from papaia_flow_services.secret_store import Secret, SecretError, one_redemption

# Only these trust levels ever receive a secret (SE-93).
TRUSTED = frozenset({"platform", "operator"})
# Step ids of notification deliveries (``notify:<delivery>.<round>``); a step
# id of a definition never holds a colon.
DELIVERY_PREFIX = "notify:"
KEEP_S = 24 * 3600


class RedemptionRefusedError(Exception):
    """A redemption that delivers nothing; ``reason`` is safe to show the provider."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SecretSource(Protocol):
    async def names(self, connection: str) -> list[dict[str, Any]]: ...

    async def read(self, connection: str, name: str) -> Secret: ...


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@dataclass
class SecretReferences:
    pool: asyncpg.Pool
    secrets: SecretSource
    issuers: Sequence[x509.Certificate]
    connections: Callable[[], Awaitable[dict[str, ConnectionBinding]]]
    registry: Registry
    # Providers behind flow-egress (from its configuration); others get no secret.
    egress_enforced: frozenset[str]
    revocations: Revocations
    access_log: AccessLog | None = None
    runs: Callable[[int], Awaitable[RunView]] | None = None
    # Settings of an approved connection (ADR 0089); None: none are handed out.
    config_of: Callable[[str], Awaitable[dict[str, Any]]] | None = None
    ttl_s: float = sealing.REFERENCE_TTL_S
    clock: Callable[[], dt.datetime] = field(default=_now)
    # Whether the connection is still shared with the identity that uses it
    # (ADR 0158); None: not asked (tests of other parts).
    use: ConnectionUseRule | None = None
    # ``(identity_kind, subject)`` of the runs a subscription starts; None:
    # a trigger names no identity and gets no stored secret.
    subscriber: Callable[[str], Awaitable[tuple[str | None, str | None]]] | None = None

    def eligible(self, provider: str, trust: str) -> bool:
        return trust in TRUSTED and provider in self.egress_enforced

    async def _names(self, connection: str) -> list[str]:
        try:
            return [str(n["name"]) for n in await self.secrets.names(connection)]
        except SecretError:
            return []

    async def issue(  # noqa: PLR0913 - the binding of one reference
        self,
        *,
        run_id: int,
        step_id: str,
        fence: int,
        connection: str,
        provider: str,
        trust: str,
        has_secrets: bool | None = None,
    ) -> str | None:
        """A reference for one step execution, or None when the connection
        holds no secret the contract of the provider declares (FLOW-112) or
        the provider may not receive one. ``has_secrets`` is the answer of
        the claim's check (ADR 0158): False, nothing is asked again."""
        if not self.eligible(provider, trust) or has_secrets is False:
            return None
        declaration = await declared_secrets.of_provider(self.registry, provider)
        if not declared_secrets.usable(await self._names(connection), declaration, step=True):
            return None
        reference = sealing.new_reference()
        await self.pool.execute(
            "WITH gone AS (DELETE FROM flow_secrets.references"
            " WHERE issued_at < clock_timestamp() - make_interval(secs => $7))"
            " INSERT INTO flow_secrets.references"
            " (hash, run_id, step_id, fence, connection, provider, expires_at)"
            " VALUES ($1, $2, $3, $4, $5, $6,"
            " clock_timestamp() + make_interval(secs => $8))",
            sealing.reference_hash(reference),
            run_id,
            step_id,
            fence,
            connection,
            provider,
            float(KEEP_S),
            float(self.ttl_s),
        )
        return reference

    async def issue_for_poll(
        self, *, subscription: str, epoch: int, connection: str, provider: str, trust: str
    ) -> str | None:
        """A reference for one poll of a subscription (ADR 0089), or None when
        the connection has no secret, the provider may not receive one, or the
        connection is not shared with the identity of the subscription (ADR
        0158; the redemption would refuse it, and the registry is not asked
        for a hand-over nobody may redeem)."""
        if not self.eligible(provider, trust):
            return None
        bound = {"run_id": None, "step_id": None, "subscription": subscription}
        try:
            await self.sharing({**bound, "connection": connection})
        except RedemptionRefusedError:
            return None
        declaration = await declared_secrets.of_provider(self.registry, provider)
        if not declared_secrets.usable(await self._names(connection), declaration, step=False):
            return None
        reference = sealing.new_reference()
        await self.pool.execute(
            "WITH gone AS (DELETE FROM flow_secrets.references"
            " WHERE issued_at < clock_timestamp() - make_interval(secs => $6))"
            " INSERT INTO flow_secrets.references"
            " (hash, subscription, epoch, connection, provider, expires_at)"
            " VALUES ($1, $2, $3, $4, $5, clock_timestamp() + make_interval(secs => $7))",
            sealing.reference_hash(reference),
            subscription,
            epoch,
            connection,
            provider,
            float(KEEP_S),
            float(self.ttl_s),
        )
        return reference

    async def redeem(self, certificate_pem: str, request: Any) -> dict[str, str]:
        """The sealed values for a valid redemption; else RedemptionRefusedError."""
        sealed: dict[str, str] = (await self.redeem_answer(certificate_pem, request))["sealed"]
        return sealed

    async def redeem_answer(self, certificate_pem: str, request: Any) -> dict[str, Any]:
        """``{"sealed": ...}`` for a valid redemption, with ``connection`` (name
        and settings) for a trigger; else RedemptionRefusedError."""
        provider = "?"
        try:
            provider, cert = sealing.provider_of(certificate_pem, self.issuers, self.clock())
            if self.revocations.revoked(cert.serial_number):
                raise RedemptionRefusedError("certificate_revoked")
            reference, recipient = sealing.verify_request(request, cert)
        except sealing.SealingError as exc:
            await self._refused(provider, None, "invalid_request", exc.reason)
            raise RedemptionRefusedError("invalid_request") from None
        except RedemptionRefusedError as exc:
            await self._refused(provider, None, exc.reason)
            raise
        lease = sealing.parse_lease_reference(reference)
        row = await self._lease(provider, lease) if lease else await self._spend(reference)
        try:
            if row is None:
                raise RedemptionRefusedError("unknown_or_spent")
            if not row["fresh"]:
                raise RedemptionRefusedError("expired")
            if row["provider"] != provider:
                raise RedemptionRefusedError("wrong_provider")
            if row["subscription"] is not None and not row["current"]:
                raise RedemptionRefusedError("stale_lease")
            declaration = await self._still_allowed(row["connection"], provider)
            await self.sharing(row)
            correlation = await self._correlation(row)
            # Names and values of one redemption come from one hand-over of
            # the connection registry, and nothing of it is kept afterwards;
            # the registry journals the use under the correlation id of the run.
            async with one_redemption(correlation):
                names = declared_secrets.usable(
                    await self._names(row["connection"]),
                    declaration,
                    step=row["subscription"] is None,
                )
                if not names and row["subscription"] is None:
                    raise RedemptionRefusedError("no_secret")
                values = {n: (await self.secrets.read(row["connection"], n)).value for n in names}
        except RedemptionRefusedError as exc:
            await self._refused(provider, row, exc.reason)
            raise
        except SecretError:
            await self._refused(provider, row, "secret_unavailable")
            raise RedemptionRefusedError("secret_unavailable") from None
        sealed = sealing.seal(values, recipient, reference, provider)
        detail: dict[str, Any] = {
            "names": names,
            "reference": sealing.reference_hash(reference).hex()[:16],
            **_binding(row),
        }
        # Flow's row of the use carries the same correlation id as the
        # registry's (PLT-19, ADR 0132).
        with platform_audit.request(correlation_id=correlation):
            await governance.append(
                self.pool,
                "secret.delivered",
                object_kind="connection",
                object_id=row["connection"],
                actor=f"provider/{provider}",
                detail=detail,
            )
        await self._access(row, "allow", "", "succeeded")
        answer: dict[str, Any] = {"sealed": sealed}
        if row["subscription"] is not None:
            config = await self.config_of(row["connection"]) if self.config_of else {}
            answer["connection"] = {"name": row["connection"], "config": config}
        return answer

    async def _spend(self, reference: str) -> asyncpg.Record | None:
        """Spend the reference: the first redemption takes it, whatever follows.
        A reference of a poll stays good only while its epoch is the current one."""
        row: asyncpg.Record | None = await self.pool.fetchrow(
            "WITH r AS (UPDATE flow_secrets.references SET redeemed_at = clock_timestamp()"
            " WHERE hash = $1 AND redeemed_at IS NULL"
            " RETURNING run_id, step_id, fence, subscription, epoch, connection, provider,"
            " expires_at > clock_timestamp() AS fresh)"
            " SELECT r.*, (r.subscription IS NULL OR EXISTS (SELECT 1"
            "  FROM flow_providers.subscriptions s WHERE s.id = r.subscription"
            "  AND s.active AND s.epoch = r.epoch)) AS current FROM r",
            sealing.reference_hash(reference),
        )
        return row

    async def _lease(self, provider: str, lease: tuple[str, int, int]) -> asyncpg.Record | None:
        """The subscription behind a lease reference, as a reference row: known
        only when it has a connection; ``current`` when the certificate's
        provider holds the lease at that epoch now."""
        subscription, epoch, stamp = lease
        row: asyncpg.Record | None = await self.pool.fetchrow(
            "SELECT NULL::bigint AS run_id, NULL::text AS step_id, NULL::bigint AS fence,"
            " s.id AS subscription, $2::bigint AS epoch, s.connection, s.provider,"
            " abs(extract(epoch FROM clock_timestamp()) - $3) <= $4 AS fresh,"
            " (s.active AND s.epoch = $2 AND s.lease_until > clock_timestamp()"
            "  AND i.provider = $5 AND NOT i.closed AND NOT i.disturbed) AS current"
            " FROM flow_providers.subscriptions s"
            " LEFT JOIN flow_providers.instances i ON i.id = s.lease_instance"
            " WHERE s.id = $1 AND s.connection IS NOT NULL",
            subscription,
            epoch,
            float(stamp),
            float(self.ttl_s),
            provider,
        )
        return row

    async def _still_allowed(self, connection: str, provider: str) -> frozenset[str] | None:
        """The checks of connection and provider; the secrets the contract
        of the provider declares (FLOW-112)."""
        binding = (await self.connections()).get(connection)
        if binding is None or binding.provider_name() != provider:
            raise RedemptionRefusedError("connection")
        try:
            target = await self.registry.target(provider)
        except LookupError:
            raise RedemptionRefusedError("provider") from None
        if not target.usable or not self.eligible(provider, target.trust):
            raise RedemptionRefusedError("provider")
        return declared_secrets.of_target(target)

    async def sharing(self, row: Mapping[str, Any]) -> None:
        """The connection of ``row`` is still shared with the identity that
        uses it (FLO-33-A2, PLT-53-A4; ADR 0158); else RedemptionRefusedError
        with the reason of the rule."""
        if self.use is None:
            return
        if row["run_id"] is None:
            kind, subject = (
                await self.subscriber(str(row["subscription"]))
                if self.subscriber is not None
                else (None, None)
            )
        elif str(row["step_id"]).startswith(DELIVERY_PREFIX):
            return  # checked as the service identity at the issue (ADR 0158)
        else:
            kind, subject = await self._run_identity(int(row["run_id"]))
        verdict = await self.use.verdict(str(row["connection"]), kind, subject)
        if verdict.reason:
            raise RedemptionRefusedError(verdict.reason)

    async def _correlation(self, row: Mapping[str, Any]) -> str | None:
        """The correlation id of the run a reference of a step serves; None
        for a trigger or a notification (the registry gives its own)."""
        if self.runs is None or row["run_id"] is None:
            return None
        if str(row["step_id"]).startswith(DELIVERY_PREFIX):
            return None
        try:
            return (await self.runs(int(row["run_id"]))).correlation_id
        except RunNotFoundError:
            return None

    async def _run_identity(self, run_id: int) -> tuple[str | None, str | None]:
        if self.runs is None:
            return None, None
        try:
            record = (await self.runs(run_id)).identity
        except RunNotFoundError:
            return None, None
        if record is None:
            return None, None
        return str(record["identity_kind"]), str(record["subject"])

    async def _refused(
        self, provider: str, row: asyncpg.Record | None, reason: str, detail: str = ""
    ) -> None:
        entry: dict[str, Any] = {"reason": reason}
        if detail:
            entry["detail"] = detail[:200]
        if row is not None:
            entry.update(_binding(row))
        await governance.append(
            self.pool,
            "secret.refused",
            object_kind="connection",
            object_id=row["connection"] if row is not None else "?",
            actor=f"provider/{provider}",
            detail=entry,
        )
        if row is not None:
            await self._access(row, "deny", reason, "failed")

    async def _access(self, row: asyncpg.Record, decision: str, reason: str, outcome: str) -> None:
        """SE-61: the redemption as a row of the step's access log."""
        if self.access_log is None or self.runs is None or row["run_id"] is None:
            return
        view = await self.runs(int(row["run_id"]))
        await self.access_log.record(
            AccessRecord(
                person_id=view.started_by,
                workflow=view.workflow,
                digest=view.deployment_digest,
                run_id=int(row["run_id"]),
                step_id=str(row["step_id"]),
                attempt=0,
                run_mode=view.run_mode,
                scope=f"secret:{row['connection']}",
                decision=decision,
                reason_code=reason,
                argument_hash=argument_hash(None),
                outcome=outcome,
            )
        )


def _binding(row: asyncpg.Record) -> dict[str, Any]:
    """What a reference is bound to, for the governance chain."""
    if row["run_id"] is not None:
        return {"run_id": row["run_id"], "step_id": row["step_id"]}
    return {"subscription": row["subscription"], "epoch": row["epoch"]}
