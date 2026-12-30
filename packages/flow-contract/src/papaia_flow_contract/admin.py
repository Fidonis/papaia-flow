"""Read and operator views of providers, subscriptions and events (FA-19).

The REST API and the CLI use this module; the tables stay private to the
contract package. Writes are audited in ``flow_providers.audit``:

* ``reset_position`` sets the position marker of a subscription and raises its
  epoch, so the current lease holder delivers into a stale lease (AR-63) and
  the next holder starts from the new marker;
* ``replay_start`` builds the start of a new run for an accepted event; it
  carries no event sequence, so the engine does not return the first run. Its
  start key names the event (:func:`replayed_event`), so that the run knows it
  from its first step on (ADR 0230).
"""

from __future__ import annotations

import datetime as dt
import re
import secrets
from dataclasses import dataclass
from typing import Any

import asyncpg

from papaia_flow_contract import artifact_holds, spec
from papaia_flow_contract.consumer import Identify
from papaia_flow_engine.interface import RunStart

LIST_MAX = 500
POSITION_MAX_BYTES = 4096
_REPLAY_KEY = re.compile(r"replay:([1-9][0-9]{0,18}):[0-9a-f]{16}")


def replayed_event(start_key: str | None) -> int | None:
    """The sequence of the event a replay started a run for, from the start
    key of the run; None for every other run."""
    found = _REPLAY_KEY.fullmatch(start_key or "")
    return int(found.group(1)) if found else None


class NotFoundError(LookupError):
    pass


class ErasedError(LookupError):
    """The payload of the event was erased (GW-34, ADR 0106)."""


def _iso(value: dt.datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _json(value: Any) -> Any:
    """A jsonb document as decoded by the pool codec (never a JSON string)."""
    if isinstance(value, str):
        raise TypeError("jsonb document stored as a JSON string")
    return value


def _limit(limit: int) -> int:
    return max(1, min(limit, LIST_MAX))


@dataclass
class Catalog:
    pool: asyncpg.Pool

    # -- providers ------------------------------------------------------------------

    async def providers(self) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT name, state, manifest_digest, endpoint, trust, reach, registered_at, manifest"
            " FROM flow_providers.providers ORDER BY name"
        )
        return [self._provider(r) for r in rows]

    async def provider(self, name: str) -> dict[str, Any]:
        row = await self.pool.fetchrow(
            "SELECT name, state, manifest_digest, endpoint, trust, reach, registered_at, manifest,"
            " registered_by, decided_by, decided_at, decision_reason, image_digest,"
            " approved_image_digest, approved_publisher"
            " FROM flow_providers.providers WHERE name = $1",
            name,
        )
        if row is None:
            raise NotFoundError(name)
        out = self._provider(row)
        out["manifest"] = _json(row["manifest"])
        out["decision"] = (
            None
            if row["decided_at"] is None
            else {
                "by": row["decided_by"],
                "at": _iso(row["decided_at"]),
                "reason": row["decision_reason"],
            }
        )
        out["registered_by"] = row["registered_by"]
        # The declared image and the approved publisher (SE-96, ADR 0100).
        publisher = row["approved_publisher"]
        out["image_digest"] = row["image_digest"]
        out["approved_image_digest"] = row["approved_image_digest"]
        out["publisher"] = (
            None
            if publisher is None
            else {"image": publisher["image"], "keys": len(publisher["keys"])}
        )
        return out

    @staticmethod
    def _provider(row: asyncpg.Record) -> dict[str, Any]:
        manifest = _json(row["manifest"])
        return {
            "name": row["name"],
            "version": manifest.get("metadata", {}).get("version"),
            "state": row["state"],
            "manifest_digest": row["manifest_digest"],
            "endpoint": row["endpoint"],
            "trust": row["trust"],
            "reach": row["reach"],
            "registered_at": _iso(row["registered_at"]),
        }

    async def verify_provider(self, name: str) -> dict[str, Any]:
        """Check the stored manifest against the contract and its digest."""
        provider = await self.provider(name)
        manifest = provider["manifest"]
        findings = [
            {"code": "manifest_invalid", "detail": e} for e in spec.manifest_errors(manifest)
        ]
        if not findings and spec.manifest_digest(manifest) != provider["manifest_digest"]:
            findings.append({"code": "manifest_digest_mismatch", "detail": name})
        if provider["state"] != "accepted":
            findings.append({"code": "provider_not_accepted", "detail": provider["state"]})
        return {"provider": name, "ok": not findings, "findings": findings}

    # -- subscriptions --------------------------------------------------------------

    _SUB = (
        "SELECT id, provider, trigger, trigger_version, source, workflow, folder,"
        " deployment_digest, overflow, overlap, active, position, epoch, lease_instance,"
        " lease_until, dropped FROM flow_providers.subscriptions"
    )

    @staticmethod
    def _subscription(row: asyncpg.Record) -> dict[str, Any]:
        return {
            "id": row["id"],
            "provider": row["provider"],
            "trigger": f"{row['trigger']}@{row['trigger_version']}",
            "source": row["source"],
            "workflow": row["workflow"],
            "folder": row["folder"],
            "deployment_digest": row["deployment_digest"],
            "overflow": row["overflow"],
            "overlap": row["overlap"],
            "active": row["active"],
            "position": row["position"],
            "epoch": row["epoch"],
            "leased": row["lease_instance"] is not None,
            "lease_until": _iso(row["lease_until"]),
            "dropped": row["dropped"],
        }

    async def subscriptions(self, provider: str | None = None) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            self._SUB + " WHERE ($1::text IS NULL OR provider = $1) ORDER BY id", provider
        )
        return [self._subscription(r) for r in rows]

    async def subscription(self, sub_id: str) -> dict[str, Any]:
        row = await self.pool.fetchrow(self._SUB + " WHERE id = $1", sub_id)
        if row is None:
            raise NotFoundError(sub_id)
        return self._subscription(row)

    async def reset_position(
        self, sub_id: str, position: str | None, actor: str | None = None
    ) -> dict[str, Any]:
        if position is not None and len(position.encode()) > POSITION_MAX_BYTES:
            raise ValueError(f"a position has at most {POSITION_MAX_BYTES} bytes")
        async with self.pool.acquire() as con, con.transaction():
            old = await con.fetchrow(
                "SELECT position, epoch FROM flow_providers.subscriptions WHERE id = $1 FOR UPDATE",
                sub_id,
            )
            if old is None:
                raise NotFoundError(sub_id)
            await con.execute(
                "UPDATE flow_providers.subscriptions SET position = $2, epoch = epoch + 1,"
                " lease_instance = NULL, lease_until = NULL, poll_due = clock_timestamp()"
                " WHERE id = $1",
                sub_id,
                position,
            )
            await con.execute(
                "INSERT INTO flow_providers.audit (subscription, action, detail)"
                " VALUES ($1, 'position_reset', $2)",
                sub_id,
                {"from": old["position"], "to": position, "actor": actor},
            )
        return await self.subscription(sub_id)

    # -- events ---------------------------------------------------------------------

    _EVT = (
        "SELECT seq, subscription, source, event_id, received_at, consumed, dropped, run_id,"
        " envelope FROM flow_providers.events"
    )

    @staticmethod
    def _event(row: asyncpg.Record) -> dict[str, Any]:
        return {
            "sequence": row["seq"],
            "subscription": row["subscription"],
            "source": row["source"],
            "id": row["event_id"],
            "type": _json(row["envelope"]).get("type"),
            "received_at": _iso(row["received_at"]),
            "consumed": row["consumed"],
            "dropped": row["dropped"],
            "run_id": row["run_id"],
        }

    async def events(
        self, subscription: str | None = None, before: int | None = None, limit: int = 50
    ) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            self._EVT + " WHERE ($1::text IS NULL OR subscription = $1)"
            " AND ($2::bigint IS NULL OR seq < $2) ORDER BY seq DESC LIMIT $3",
            subscription,
            before,
            _limit(limit),
        )
        return [self._event(r) for r in rows]

    async def event(self, seq: int) -> dict[str, Any]:
        row = await self.pool.fetchrow(
            self._EVT + " WHERE seq = $1",
            seq,
        )
        if row is None:
            raise NotFoundError(str(seq))
        out = self._event(row)
        out["envelope"] = _json(row["envelope"])
        return out

    async def replay_start(
        self, seq: int, actor: str | None = None, identify: Identify | None = None
    ) -> RunStart:
        """The start of a new run for event ``seq``. The run acts under the
        identity ``identify`` names for the subscription (FL-14, D-06); the
        execution layer refuses a start without one."""
        row = await self.pool.fetchrow(
            "SELECT e.envelope, e.dropped, s.id AS subscription, s.workflow, s.folder,"
            " s.deployment_digest FROM flow_providers.events e"
            " JOIN flow_providers.subscriptions s ON s.id = e.subscription WHERE e.seq = $1",
            seq,
        )
        if row is None:
            raise NotFoundError(str(seq))
        if artifact_holds.erased(_json(row["envelope"])):
            raise ErasedError(f"the payload of event {seq} was erased (GW-34)")
        await self.pool.execute(
            "INSERT INTO flow_providers.audit (subscription, action, detail)"
            " VALUES ($1, 'event_replayed', $2)",
            row["subscription"],
            {"sequence": seq, "actor": actor},
        )
        identity = (
            await identify(row["subscription"], row["deployment_digest"]) if identify else None
        )
        # A workflow in mode 'owner' acts as its owner in a replay as well (ADR 0214).
        owner = identity is not None and identity.identity_kind == "person"
        return RunStart(
            workflow=row["workflow"],
            folder=row["folder"],
            deployment_digest=row["deployment_digest"],
            input=_json(row["envelope"]),
            identity=identity,
            run_mode="owner" if owner else "service",
            started_by=identity.subject if owner and identity is not None else "",
            # New for every replay: it names the event and deduplicates nothing.
            start_key=f"replay:{seq}:{secrets.token_hex(8)}",
        )

    async def record_replay(self, seq: int, run_id: int) -> None:
        """The replayed run holds the artifacts of the event (ADR 0097)."""
        await artifact_holds.record_replay(self.pool, seq, run_id)
