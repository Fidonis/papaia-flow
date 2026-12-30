"""Registry of providers and subscriptions (part of ``flow-control``).

* :meth:`Registry.register` stores a validated manifest (AR-34, AR-56).
* :meth:`Registry.assign_leases` runs in the leader every
  :data:`~papaia_flow_contract.limits.ASSIGN_LOOP_S`: instances without a
  heartbeat for three intervals are disturbed (GW-58); a subscription whose
  lease expired goes to a live instance of its provider with the epoch raised
  by one (AR-63, OP-06). The new holder starts at the last confirmed marker.
* :meth:`Registry.claim_poll` plans pull jobs (GW-57). A claim raises the epoch
  of the subscription, so that only the latest poll job can store events and
  marker (MP-f proposal 7).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_contract import artifact_holds, limits, spec
from papaia_flow_contract.publisher import Publisher, verify_image_signature
from papaia_flow_contract.signing import SigningKeys

__all__ = ["Binding", "MaintenanceError", "PollJob", "Registry", "build_free"]


@dataclass(frozen=True)
class Binding:
    """A trigger of a deployed workflow bound to a provider trigger."""

    id: str
    provider: str
    trigger: str
    workflow: str
    folder: str
    deployment_digest: str
    config: dict[str, Any]
    source: str
    trigger_version: int = 1
    overflow: str = "block"
    overlap: str = "allow"
    rate_per_s: float = limits.RATE_PER_S
    rate_burst: int = limits.RATE_BURST
    # The approved connection the trigger names (ADR 0089); None without one.
    connection: str | None = None

    def __post_init__(self) -> None:
        if self.overflow not in limits.OVERFLOW_RULES:
            raise ValueError(f"overflow must be one of {limits.OVERFLOW_RULES}")
        if self.overlap not in ("allow", "queue", "skip"):
            raise ValueError("overlap must be allow, queue or skip")


@dataclass(frozen=True)
class PollJob:
    subscription: str
    provider: str
    endpoint: str | None
    trigger: str
    config: dict[str, Any]
    source: str
    position: str | None
    epoch: int
    # Name of the trigger's connection; flow-control adds settings and a
    # one-time secret reference before the job leaves it (ADR 0089).
    connection: dict[str, Any] | None = None


TRUST_LEVELS = ("platform", "operator", "external")
_IMAGE_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")


class DecisionError(ValueError):
    """A decision on a registration that is not allowed: ``not_proposed``
    (nothing to decide) or ``same_person`` (the registering person while
    four eyes are on)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MaintenanceError(ValueError):
    """A maintenance change that Flow does not take from one administrator
    (ADR 0100): ``not_accepted`` (no approved registration in force, or a
    proposal is pending), ``not_signed_image`` (trust level ``platform`` or
    ``external``: the release signature or the endpoint identity stands for
    the image) or ``no_publisher`` (the approved registration names none)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# Fields of a manifest that describe the build, not the capabilities: a
# maintenance change may change only these (F6 a, SE-96 a).
BUILD_FIELDS = (("metadata", "version"), ("spec", "conformance"))


def build_free(manifest: dict[str, Any]) -> bytes:
    """Canonical form of ``manifest`` without its build fields."""
    copy = {k: dict(v) if isinstance(v, dict) else v for k, v in manifest.items()}
    for section, key in BUILD_FIELDS:
        part = copy.get(section)
        if isinstance(part, dict):
            part.pop(key, None)
    return spec.canonical(copy)


REACH = ("direct", "back_channel")


@dataclass(frozen=True)
class Target:
    provider: str
    endpoint: str | None
    reach: str
    trust: str
    state: str
    async_actions: tuple[str, ...] = ()
    # Effect class per action from the manifest (read, write, send).
    effects: tuple[tuple[str, str], ...] = ()
    # The approved manifest Flow calls with, and the manifest of a pending
    # registration (equal to it when nothing is pending; ADR 0066).
    approved_manifest: dict[str, Any] | None = field(default=None, compare=False)
    manifest: dict[str, Any] | None = field(default=None, compare=False)
    # A pending registration changes the trust level: every capability halts.
    trust_pending: bool = False

    @property
    def run_context(self) -> bool:
        """The approved registration declares that the provider needs the
        context of the run (ADR 0230); a pending one changes nothing."""
        return spec.declares_run_context(self.approved_manifest)

    def effect(self, action: str) -> str:
        """Effect class of ``action``; an undeclared one counts as ``write`` (SE-70)."""
        return dict(self.effects).get(action, "write")

    @property
    def usable(self) -> bool:
        """Flow calls the provider: accepted, or a change of an accepted
        registration is pending (the approved one stays in force, T-40)."""
        if self.state == "accepted":
            return True
        return self.state == "proposed" and self.approved_manifest is not None


@dataclass
class Registry:
    pool: asyncpg.Pool
    lease_s: float = limits.LEASE_S

    async def register(
        self,
        manifest: dict[str, Any],
        *,
        state: str = "accepted",
        endpoint: str | None = None,
        trust: str = "operator",
        signing_keys: tuple[str, ...] = (),
        registered_by: str = "",
        publisher: Publisher | None = None,
        image_digest: str | None = None,
    ) -> str:
        """Register or update a provider.

        ``signing_keys`` are ed25519 public keys (v1a, SE-91 (c)); a provider
        of trust level ``external`` needs at least one, because it may sign
        only asymmetrically. ``publisher`` and ``image_digest`` are the
        image repository with its signing keys and the declared image
        (SE-96, ADR 0100); they are approved with the registration.
        """
        errors = spec.manifest_errors(manifest)
        if errors:
            raise ValueError("invalid manifest: " + "; ".join(errors[:5]))
        if trust not in TRUST_LEVELS:
            raise ValueError(f"unknown trust level {trust!r}")
        SigningKeys(public_keys=signing_keys)  # checks the key format
        if trust == "external" and not signing_keys:
            raise ValueError("an external provider needs an ed25519 signing key (SE-91)")
        if image_digest is not None and not _IMAGE_DIGEST.match(image_digest):
            raise ValueError("image digest must be sha256:<64 hex>")
        async with self.pool.acquire() as con:
            return await self._upsert(
                con,
                manifest,
                state=state,
                endpoint=endpoint,
                trust=trust,
                signing_keys=signing_keys,
                registered_by=registered_by,
                publisher=publisher,
                image_digest=image_digest,
            )

    @staticmethod
    async def _upsert(
        con: asyncpg.Connection,
        manifest: dict[str, Any],
        *,
        state: str,
        endpoint: str | None,
        trust: str,
        signing_keys: tuple[str, ...],
        registered_by: str,
        publisher: Publisher | None,
        image_digest: str | None,
    ) -> str:
        digest = spec.manifest_digest(manifest)
        await con.execute(
            "INSERT INTO flow_providers.providers"
            " (name, manifest, manifest_digest, state, endpoint, trust, signing_keys,"
            " registered_by, publisher, image_digest, approved_manifest, approved_endpoint,"
            " approved_trust, approved_publisher, approved_image_digest)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,"
            "  CASE WHEN $4 = 'accepted' THEN $2::jsonb END,"
            "  CASE WHEN $4 = 'accepted' THEN $5 END,"
            "  CASE WHEN $4 = 'accepted' THEN $6 END,"
            "  CASE WHEN $4 = 'accepted' THEN $9::jsonb END,"
            "  CASE WHEN $4 = 'accepted' THEN $10 END)"
            " ON CONFLICT (name) DO UPDATE SET manifest = $2, manifest_digest = $3, state = $4,"
            " endpoint = $5, trust = $6, signing_keys = $7, registered_by = $8,"
            " publisher = $9, image_digest = $10,"
            " registered_at = clock_timestamp(), decided_by = NULL, decided_at = NULL,"
            " decision_reason = NULL,"
            # An accepted registration is the approved one; a proposal leaves
            # the approved registration in force until it is decided (T-40).
            " approved_manifest = CASE WHEN $4 = 'accepted' THEN $2::jsonb"
            "  ELSE flow_providers.providers.approved_manifest END,"
            " approved_endpoint = CASE WHEN $4 = 'accepted' THEN $5"
            "  ELSE flow_providers.providers.approved_endpoint END,"
            " approved_trust = CASE WHEN $4 = 'accepted' THEN $6"
            "  ELSE flow_providers.providers.approved_trust END,"
            " approved_publisher = CASE WHEN $4 = 'accepted' THEN $9::jsonb"
            "  ELSE flow_providers.providers.approved_publisher END,"
            " approved_image_digest = CASE WHEN $4 = 'accepted' THEN $10"
            "  ELSE flow_providers.providers.approved_image_digest END",
            manifest["metadata"]["name"],
            manifest,
            digest,
            state,
            endpoint,
            trust,
            list(signing_keys),
            registered_by,
            publisher.to_json() if publisher is not None else None,
            image_digest,
        )
        return digest

    async def maintain(
        self,
        manifest: dict[str, Any],
        *,
        image_digest: str,
        payload: str,
        signature: str,
        actor: str,
    ) -> tuple[str, str]:
        """A new image of an accepted provider (SE-96 a, T-70; ADR 0100).

        The signature must come from the approved publisher, or nothing
        changes (:class:`~papaia_flow_contract.publisher.SignatureRefusedError`).
        If the manifest differs from the approved one only in its build
        fields, the change is a maintenance change: it is accepted at once,
        with ``actor`` as the one administrator. Anything else is a
        capability change and is registered as ``proposed`` for a second
        person (SE-96 b). Returns the new state and the manifest digest.
        """
        errors = spec.manifest_errors(manifest)
        if errors:
            raise ValueError("invalid manifest: " + "; ".join(errors[:5]))
        name = manifest["metadata"]["name"]
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, trust, endpoint, signing_keys, approved_manifest,"
                " approved_publisher FROM flow_providers.providers WHERE name = $1 FOR UPDATE",
                name,
            )
            if row is None:
                raise LookupError(f"unknown provider {name}")
            if row["state"] != "accepted" or row["approved_manifest"] is None:
                raise MaintenanceError("not_accepted")
            if row["trust"] != "operator":
                raise MaintenanceError("not_signed_image")
            if row["approved_publisher"] is None:
                raise MaintenanceError("no_publisher")
            publisher = Publisher.parse(row["approved_publisher"])
            verify_image_signature(publisher, image_digest, payload, signature)
            maintenance = build_free(manifest) == build_free(row["approved_manifest"])
            state = "accepted" if maintenance else "proposed"
            digest = await self._upsert(
                con,
                manifest,
                state=state,
                endpoint=row["endpoint"],
                trust=row["trust"],
                signing_keys=tuple(row["signing_keys"] or ()),
                registered_by=actor,
                publisher=publisher,
                image_digest=image_digest,
            )
            if maintenance:
                await con.execute(
                    "UPDATE flow_providers.providers SET decided_by = $2,"
                    " decided_at = clock_timestamp(), decision_reason = $3 WHERE name = $1",
                    name,
                    actor,
                    f"maintenance change: image {image_digest} signed by {publisher.image}",
                )
            return state, digest

    async def decide(
        self, provider: str, *, approve: bool, actor: str, reason: str, four_eyes: bool = True
    ) -> str:
        """Approve or reject a proposed registration. Returns the new state;
        see :meth:`decision`."""
        state, _ = await self.decision(
            provider, approve=approve, actor=actor, reason=reason, four_eyes=four_eyes
        )
        return state

    async def decision(
        self, provider: str, *, approve: bool, actor: str, reason: str, four_eyes: bool = True
    ) -> tuple[str, bool]:
        """Approve or reject a proposed registration: the new state, and
        whether the registering person decided it. That person decides only
        while ``four_eyes`` (the setting of the platform, E-18) is off; the
        decision is then a self-approval (ADR 0205)."""
        async with self.pool.acquire() as con, con.transaction():
            row = await con.fetchrow(
                "SELECT state, registered_by FROM flow_providers.providers"
                " WHERE name = $1 FOR UPDATE",
                provider,
            )
            if row is None:
                raise LookupError(f"unknown provider {provider}")
            if row["state"] != "proposed":
                raise DecisionError("not_proposed")
            own = actor == row["registered_by"]
            if not actor or (own and four_eyes):
                raise DecisionError("same_person")
            state = "accepted" if approve else "rejected"
            # An approval makes the proposal the registration Flow calls with;
            # a rejection keeps the approved one on record, but the provider
            # gets no call while it is rejected (ADR 0050, ADR 0066).
            await con.execute(
                "UPDATE flow_providers.providers SET state = $2, decided_by = $3,"
                " decided_at = clock_timestamp(), decision_reason = $4,"
                " approved_manifest = CASE WHEN $2 = 'accepted' THEN manifest"
                "  ELSE approved_manifest END,"
                " approved_endpoint = CASE WHEN $2 = 'accepted' THEN endpoint"
                "  ELSE approved_endpoint END,"
                " approved_trust = CASE WHEN $2 = 'accepted' THEN trust ELSE approved_trust END,"
                " approved_publisher = CASE WHEN $2 = 'accepted' THEN publisher"
                "  ELSE approved_publisher END,"
                " approved_image_digest = CASE WHEN $2 = 'accepted' THEN image_digest"
                "  ELSE approved_image_digest END"
                " WHERE name = $1",
                provider,
                state,
                actor,
                reason,
            )
            return state, own

    async def set_reach(self, provider: str, reach: str) -> None:
        """Direct call or back channel (AR-61: decided in the registry)."""
        if reach not in REACH:
            raise ValueError(f"unknown reach {reach!r}")
        await self.pool.execute(
            "UPDATE flow_providers.providers SET reach = $2 WHERE name = $1", provider, reach
        )

    async def target(self, provider: str) -> Target:
        """How a worker reaches ``provider``: endpoint, reach and trust of the
        approved registration; a pending one does not change them (T-40)."""
        row = await self.pool.fetchrow(
            "SELECT endpoint, reach, trust, state, manifest, approved_manifest,"
            " approved_endpoint, approved_trust FROM flow_providers.providers WHERE name = $1",
            provider,
        )
        if row is None:
            raise LookupError(f"unknown provider {provider}")
        if row["state"] == "proposed":
            # A pending change: the approved registration stays in force.
            approved = row["approved_manifest"]
            endpoint, trust = row["approved_endpoint"], row["approved_trust"] or row["trust"]
        elif row["state"] == "accepted":
            approved, endpoint, trust = row["manifest"], row["endpoint"], row["trust"]
        else:
            approved, endpoint, trust = None, row["endpoint"], row["trust"]
        actions = (approved or row["manifest"])["spec"].get("actions", [])
        return Target(
            provider,
            endpoint,
            row["reach"],
            trust,
            row["state"],
            tuple(a["name"] for a in actions if a.get("async")),
            tuple((a["name"], str(a["effect"])) for a in actions if a.get("effect")),
            approved_manifest=approved,
            manifest=row["manifest"],
            trust_pending=approved is not None and trust != row["trust"],
        )

    async def starting_event(self, run_id: int, seq: int | None) -> dict[str, str | None] | None:
        """Origin, provider, type, subscription and id of the accepted event ``seq``,
        or of the event whose replay started ``run_id`` when no ``seq`` is
        known; None when there is none (ADR 0230). Origin and provider are
        those of its acceptance, None for an event from before they were kept."""
        row = await self.pool.fetchrow(
            "SELECT origin, provider, envelope ->> 'type' AS type, subscription, event_id AS id"
            " FROM flow_providers.events WHERE seq = coalesce("
            "$2::bigint, (SELECT seq FROM flow_providers.replays WHERE run_id = $1))",
            run_id,
            seq,
        )
        return None if row is None else dict(row)

    async def set_state(self, provider: str, state: str) -> None:
        await self.pool.execute(
            "UPDATE flow_providers.providers SET state = $2 WHERE name = $1", provider, state
        )

    async def bind(self, binding: Binding) -> None:
        async with self.pool.acquire() as con:
            await self._insert(con, binding)

    async def _check(self, con: asyncpg.Connection, binding: Binding) -> None:
        manifest = await con.fetchval(
            "SELECT manifest FROM flow_providers.providers WHERE name = $1", binding.provider
        )
        if manifest is None:
            raise ValueError(f"unknown provider {binding.provider}")
        triggers = {t["name"]: t for t in manifest["spec"].get("triggers", [])}
        if binding.trigger not in triggers:
            raise ValueError(f"provider {binding.provider} has no trigger {binding.trigger}")

    async def _insert(self, con: asyncpg.Connection, binding: Binding) -> None:
        await self._check(con, binding)
        await con.execute(
            "INSERT INTO flow_providers.subscriptions (id, provider, trigger, trigger_version,"
            " config, source, workflow, folder, deployment_digest, overflow, overlap, rate_per_s,"
            " rate_burst, connection)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)",
            binding.id,
            binding.provider,
            binding.trigger,
            binding.trigger_version,
            binding.config,
            binding.source,
            binding.workflow,
            binding.folder,
            binding.deployment_digest,
            binding.overflow,
            binding.overlap,
            binding.rate_per_s,
            binding.rate_burst,
            binding.connection,
        )

    async def sync_workflow(self, workflow: str, bindings: list[Binding]) -> list[str]:
        """Make ``bindings`` the active subscriptions of ``workflow`` (activation
        of a deployment). A binding with an existing id is moved to the new
        deployment; its position is kept unless provider or trigger changed.
        Subscriptions of the workflow that are not in ``bindings`` are
        deactivated, not deleted (their events stay readable)."""
        for b in bindings:
            if b.workflow != workflow:
                raise ValueError(f"binding {b.id} belongs to {b.workflow}, not {workflow}")
        async with self.pool.acquire() as con, con.transaction():
            for b in bindings:
                await self._check(con, b)
                old = await con.fetchrow(
                    "SELECT provider, trigger FROM flow_providers.subscriptions"
                    " WHERE id = $1 FOR UPDATE",
                    b.id,
                )
                if old is None:
                    await self._insert(con, b)
                    continue
                moved = (old["provider"], old["trigger"]) != (b.provider, b.trigger)
                await con.execute(
                    "UPDATE flow_providers.subscriptions SET provider = $2, trigger = $3,"
                    " trigger_version = $4, config = $5, source = $6, workflow = $7,"
                    " folder = $8, deployment_digest = $9, active = true, connection = $11,"
                    " position = CASE WHEN $10 THEN NULL ELSE position END,"
                    " epoch = epoch + 1, lease_instance = NULL, lease_until = NULL"
                    " WHERE id = $1",
                    b.id,
                    b.provider,
                    b.trigger,
                    b.trigger_version,
                    b.config,
                    b.source,
                    b.workflow,
                    b.folder,
                    b.deployment_digest,
                    moved,
                    b.connection,
                )
            rows = await con.fetch(
                "UPDATE flow_providers.subscriptions SET active = false,"
                " lease_instance = NULL, lease_until = NULL"
                " WHERE workflow = $1 AND active AND NOT (id = ANY($2::text[])) RETURNING id",
                workflow,
                [b.id for b in bindings],
            )
        return sorted(r["id"] for r in rows)

    async def delivery_mode(self, subscription: str) -> str:
        row = await self.pool.fetchrow(
            "SELECT s.trigger, p.manifest FROM flow_providers.subscriptions s"
            " JOIN flow_providers.providers p ON p.name = s.provider WHERE s.id = $1",
            subscription,
        )
        if row is None:
            raise ValueError(f"unknown subscription {subscription}")
        for t in row["manifest"]["spec"].get("triggers", []):
            if t["name"] == row["trigger"]:
                return str(t["delivery"])
        raise ValueError(f"trigger {row['trigger']} not in the manifest")

    async def assign_leases(self) -> list[tuple[str, int | None, int]]:
        """One pass of the assignment loop; returns (subscription, instance, epoch)
        for every lease handed out or withdrawn."""
        changes: list[tuple[str, int | None, int]] = []
        async with self.pool.acquire() as con, con.transaction():
            await con.execute(
                "UPDATE flow_providers.instances SET disturbed = true"
                " WHERE NOT closed AND NOT disturbed"
                " AND last_heartbeat < clock_timestamp() - make_interval(secs => $1)",
                float(limits.HEARTBEAT_INTERVAL_S * limits.HEARTBEAT_MISSES),
            )
            # Pull subscriptions are polled by Flow itself (claim_poll); only
            # push and stream subscriptions are leased to instances.
            rows = await con.fetch(
                "SELECT s.id, s.provider, s.trigger, s.lease_instance, s.epoch, p.manifest"
                " FROM flow_providers.subscriptions s"
                " JOIN flow_providers.providers p ON p.name = s.provider"
                " WHERE s.active AND p.state = 'accepted'"
                " AND (s.lease_until IS NULL OR s.lease_until < clock_timestamp()"
                "  OR s.lease_instance IN (SELECT id FROM flow_providers.instances"
                "   WHERE closed OR disturbed))"
                " ORDER BY s.id FOR UPDATE OF s SKIP LOCKED"
            )
            for row in rows:
                if _delivery(row["manifest"], row["trigger"]) == "pull":
                    continue
                target = await con.fetchval(
                    "SELECT i.id FROM flow_providers.instances i"
                    " WHERE i.provider = $1 AND NOT i.closed AND NOT i.disturbed"
                    " AND i.last_heartbeat > clock_timestamp() - make_interval(secs => $2)"
                    " ORDER BY (SELECT count(*) FROM flow_providers.subscriptions s"
                    "  WHERE s.lease_instance = i.id AND s.lease_until > clock_timestamp()),"
                    " i.last_heartbeat DESC LIMIT 1",
                    row["provider"],
                    self.lease_s,
                )
                if target is None and row["lease_instance"] is None:
                    continue
                epoch = row["epoch"] + 1
                await con.execute(
                    "UPDATE flow_providers.subscriptions SET lease_instance = $2, epoch = $3,"
                    " lease_until = CASE WHEN $2::bigint IS NULL THEN NULL"
                    "  ELSE clock_timestamp() + make_interval(secs => $4) END WHERE id = $1",
                    row["id"],
                    target,
                    epoch,
                    self.lease_s,
                )
                await con.execute(
                    "INSERT INTO flow_providers.audit (subscription, instance, action, detail)"
                    " VALUES ($1, $2, 'lease', $3)",
                    row["id"],
                    target,
                    {"epoch": epoch, "previous": row["lease_instance"]},
                )
                changes.append((row["id"], target, epoch))
        return changes

    async def claim_poll(
        self, interval_s: float = limits.POLL_INTERVAL_S, limit: int = 10
    ) -> list[PollJob]:
        """Due pull jobs; each claim raises the epoch (fencing)."""
        interval_s = max(limits.POLL_INTERVAL_MIN_S, interval_s)
        jobs: list[PollJob] = []
        async with self.pool.acquire() as con, con.transaction():
            rows = await con.fetch(
                "SELECT s.id, s.provider, s.trigger, s.config, s.source, s.position, s.epoch,"
                " s.connection, p.manifest, p.endpoint FROM flow_providers.subscriptions s"
                " JOIN flow_providers.providers p ON p.name = s.provider"
                " WHERE s.active AND p.state = 'accepted'"
                " AND (s.poll_due IS NULL OR s.poll_due <= clock_timestamp())"
                " ORDER BY s.poll_due NULLS FIRST, s.id FOR UPDATE OF s SKIP LOCKED"
            )
            for row in rows:
                if len(jobs) >= limit:
                    break
                if _delivery(row["manifest"], row["trigger"]) != "pull":
                    continue
                epoch = row["epoch"] + 1
                await con.execute(
                    "UPDATE flow_providers.subscriptions SET epoch = $2, lease_instance = NULL,"
                    " poll_due = clock_timestamp() + make_interval(secs => $3) WHERE id = $1",
                    row["id"],
                    epoch,
                    interval_s,
                )
                jobs.append(
                    PollJob(
                        row["id"],
                        row["provider"],
                        row["endpoint"],
                        row["trigger"],
                        row["config"],
                        row["source"],
                        row["position"],
                        epoch,
                        {"name": row["connection"]} if row["connection"] else None,
                    )
                )
        return jobs

    async def expire(self) -> tuple[int, int]:
        """Delete unreferenced artifacts after their expiry (AR-62), artifacts
        no event holds any more (ADR 0097), event payloads past GW-34
        (ADR 0106, counted with the artifacts) and deduplication keys older
        than GW-26; returns both counts."""
        artifacts = await self.pool.fetchval(
            "WITH d AS (DELETE FROM flow_providers.artifacts WHERE NOT referenced"
            " AND expires_at < clock_timestamp() RETURNING 1) SELECT count(*) FROM d"
        )
        artifacts += await artifact_holds.sweep(self.pool)
        # GW-34: event payloads past their retention (ADR 0106).
        artifacts += await artifact_holds.erase_due(self.pool)
        keys = await self.pool.fetchval(
            "WITH d AS (DELETE FROM flow_providers.event_keys"
            " WHERE received_at < clock_timestamp() - make_interval(secs => $1)"
            " RETURNING 1) SELECT count(*) FROM d",
            float(limits.DEDUP_WINDOW_S),
        )
        return int(artifacts), int(keys)


def _delivery(manifest: dict[str, Any], trigger: str) -> str:
    for t in manifest["spec"].get("triggers", []):
        if t["name"] == trigger:
            return str(t["delivery"])
    return "unknown"
