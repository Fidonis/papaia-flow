"""Releases with approval on PostgreSQL (M2 WP5, ADR 0048).

flow-control writes releases, decisions and the approval evidence; flow-api
reads them. Each decision locks its release row, checks the separation of
duties (:func:`papaia_flow_release.approval.refusal`) and the designation of
the slot in the same transaction, writes the decision, the evidence row
(SE-57) and the governance entry (SE-60) and moves the state.

Who decides follows the four-eyes setting of the platform (E-18, ADR 0151,
ADR 0205): while it is off an author may fill a slot of the own version and
one person may fill several slots; the designation of each slot is checked
either way, and the chain flags such a decision ``selbstfreigabe: true``.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import asyncpg

from papaia_flow_access.model import CHECK_FOLDER, definition_folder, within
from papaia_flow_definition.compliance import Codetermination, route
from papaia_flow_definition.strict_yaml import load
from papaia_flow_definition.validator import ValidatorSettings, validate_text
from papaia_flow_interpreter.planner import Interpreter
from papaia_flow_release.approval import (
    Decision,
    Version,
    change_class,
    outcome,
    parameter_hash,
    refusal,
    review_due,
    second_person,
    self_review,
)
from papaia_flow_release.environment import Environment
from papaia_flow_release.explain import explain
from papaia_flow_release.lock import pinned_env
from papaia_flow_release.registry import Registry
from papaia_flow_release.risk import Assessment, classify
from papaia_flow_release.rules import SELF, Entry, entry_of, entry_slots, no_approval
from papaia_flow_services import (
    approval_rules,
    evaluation_gate,
    governance,
    service_accounts,
    workflows,
)
from papaia_flow_services.access_store import AccessStore
from papaia_flow_services.api_store import Deployments
from papaia_flow_services.four_eyes import Setting
from papaia_flow_services.llm_control import LlmControl, verdicts
from papaia_flow_services.service_accounts import ServiceAccountRights

_COLUMNS = (
    "id, workflow, folder, environment, definition_digest, behaviour_digest,"
    " deployment_digest, capabilities, diff, risk_level, risk_reasons, slots, change_class,"
    " author_ceiling, submitter, authors, state, created_at, decided_at, activated_at,"
    " express, review_due, blocked_at, promoted_from, change_note, untrusted_origin,"
    " rules_version, approvers,"
    " ARRAY(SELECT x.slot FROM flow_api.release_escalations x"
    " WHERE x.release_id = flow_api.releases.id ORDER BY x.slot) AS escalations"
)

log = logging.getLogger(__name__)

# Slots filled by a designated person (ADR 0048, ADR 0073).
DESIGNATED = frozenset({"data_owner", "dpo", "works_council"})

# Longest reason of a review decision (FLO-07-A5); the table checks it too.
REASON_MAX = 1000

# Working days after submission before an open slot without a deputy is
# escalated to flow-admin (ADR 0059, FLOW_RELEASE_ESCALATION_DAYS).
ESCALATION_WORKING_DAYS = 3


# Reasons of papaia_flow_release.approval.refusal and their error codes.
REFUSALS = {
    "person_required": "FLOW-RELEASE-PERSON-REQUIRED",
    "own_work": "FLOW-ACCESS-OWN-WORK",
    "slot_unknown": "FLOW-RELEASE-SLOT-UNKNOWN",
    "slot_taken": "FLOW-RELEASE-SLOT-TAKEN",
    "same_person": "FLOW-RELEASE-SAME-PERSON",
    "not_designated": "FLOW-RELEASE-NOT-DESIGNATED",
    "review_self": "FLOW-REVIEW-SELF",
}


def review_needs(release: dict[str, Any], *, four_eyes: bool) -> list[str]:
    """Why a decision on ``release`` by one of its authors needs a second
    person (empty: it does not): the four-eyes setting only (ADR 0205)."""
    del release  # the version no longer adds a reason of its own
    return second_person(four_eyes=four_eyes)


def checked_reason(reason: str) -> str:
    """The reason of a decision, trimmed; at most ``REASON_MAX`` characters."""
    reason = reason.strip()
    if len(reason) > REASON_MAX:
        raise ReleaseError("FLOW-API-INVALID-REQUEST", f"reason above {REASON_MAX} characters")
    return reason


def authors_of(release: dict[str, Any]) -> set[str]:
    """The submitter and every author in the diff (SE-12 a)."""
    return {*release["authors"], release["submitter"]} - {""}


class ReleaseError(Exception):
    """A refused release operation; ``code`` names no object."""

    def __init__(
        self, code: str, detail: str = "", issues: list[dict[str, Any]] | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.issues = issues


def _json(value: Any) -> Any:
    if isinstance(value, str):
        raise TypeError("jsonb document stored as a JSON string")
    return value


def _release(row: asyncpg.Record) -> dict[str, Any]:
    out = dict(row)
    for key in (
        "capabilities",
        "diff",
        "risk_reasons",
        "slots",
        "author_ceiling",
        "authors",
        "promoted_from",
        "approvers",
    ):
        out[key] = _json(out[key])
    for key in ("created_at", "decided_at", "activated_at", "review_due", "blocked_at"):
        out[key] = out[key].isoformat() if out[key] is not None else None
    return out


def explained(text: str | None, release: dict[str, Any]) -> dict[str, Any]:
    """Compliance fields of the definition and the fixed-sentence explanation
    for approvers (review panel item 7); derived on read, never stored."""
    if not text:
        return {"compliance": {}, "explanation": {}}
    data = load(text).data
    spec = data.get("spec") or {}
    compliance = spec.get("compliance") if isinstance(spec.get("compliance"), dict) else {}
    return {
        "compliance": compliance,
        "explanation": explain(
            data,
            risk_level=str(release.get("risk_level", "")),
            risk_reasons=release.get("risk_reasons") or [],
            capabilities=release.get("capabilities") or [],
        ),
    }


def business_key(release_id: int, workflow: str) -> str:
    return f"release/{workflow}/{release_id}"


def access_folder(folder: str) -> str:
    return definition_folder(folder)


@dataclass
class Releases:
    pool: asyncpg.Pool
    access: AccessStore
    # Public holidays of the installation for the review period (P-23).
    holidays: frozenset[dt.date] = frozenset()
    # Escalation period of an open slot without a deputy (ADR 0059).
    escalation_days: int = ESCALATION_WORKING_DAYS
    # Release gate of language-model steps (ADR 0083); None in flow-api,
    # which only reads.
    llm: LlmControl | None = None
    # The four-eyes setting flow-control follows (E-18, ADR 0151).
    four_eyes: Setting = field(default_factory=Setting)

    # -- reading --------------------------------------------------------------------

    async def get(self, release_id: int) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            f"SELECT {_COLUMNS} FROM flow_api.releases WHERE id = $1",  # noqa: S608 - constant
            release_id,
        )
        if row is None:
            return None
        out = _release(row)
        authors = authors_of(out)
        # A decision by an author, or by a person who decided another slot
        # too, is a self-approval ("selbst geprüft", E-18, ADR 0205).
        decisions = await self.decisions(release_id)
        persons = [d["person"] for d in decisions]
        out["decisions"] = [
            {**d, "selbstfreigabe": d["person"] in authors or persons.count(d["person"]) > 1}
            for d in decisions
        ]
        out.update(explained(await self.definition(release_id), out))
        return out

    async def definition(self, release_id: int) -> str | None:
        text: str | None = await self.pool.fetchval(
            "SELECT definition FROM flow_api.releases WHERE id = $1", release_id
        )
        return text

    async def listing(
        self, workflow: str | None = None, *, overdue: bool = False
    ) -> list[dict[str, Any]]:
        """Releases, newest first. ``overdue`` keeps the due items: express
        releases past their review period (P-23) and submitted releases with
        an escalated slot (ADR 0059)."""
        rows = await self.pool.fetch(
            f"SELECT {_COLUMNS} FROM flow_api.releases"  # noqa: S608 - constant
            " WHERE ($1::text IS NULL OR workflow = $1) AND (NOT $2 OR"
            " (review_due < clock_timestamp() AND blocked_at IS NULL"
            "  AND state IN ('approved', 'active'))"
            " OR (state = 'submitted' AND EXISTS (SELECT 1 FROM flow_api.release_escalations x"
            "  WHERE x.release_id = flow_api.releases.id)))"
            " ORDER BY id DESC LIMIT 200",
            workflow,
            overdue,
        )
        return [_release(r) for r in rows]

    async def escalate_stalled(self, working_days: int | None = None) -> int:
        """The number of new escalations of ``escalate`` (ADR 0059)."""
        return len(await self.escalate(working_days))

    async def escalate(self, working_days: int | None = None) -> list[dict[str, Any]]:
        """Record each open slot of a submitted release that is older than
        ``working_days`` working days and whose holders have no active
        deputy for the folder (ADR 0059). Once per slot; the governance chain
        gets ``release.escalated``. Returns the new escalations: release,
        slot, workflow, folder and submitter of each."""
        working_days = self.escalation_days if working_days is None else working_days
        now = dt.datetime.now(dt.UTC)
        new: list[dict[str, Any]] = []
        rows = await self.pool.fetch(
            "SELECT r.id, r.workflow, r.folder, r.environment, r.slots, r.created_at, r.submitter,"
            " ARRAY(SELECT d.slot FROM flow_api.release_decisions d WHERE d.release_id = r.id)"
            " AS decided,"
            " ARRAY(SELECT x.slot FROM flow_api.release_escalations x WHERE x.release_id = r.id)"
            " AS escalated"
            " FROM flow_api.releases r WHERE r.state = 'submitted' ORDER BY r.id"
        )
        for row in rows:
            due = review_due(row["created_at"], working_days, holidays=self.holidays)
            if due > now:
                continue
            folder = access_folder(row["folder"])
            done = set(row["decided"]) | set(row["escalated"])
            for slot in [s for s in _json(row["slots"]) if s not in done]:
                if await self._deputised(slot, folder, row["environment"]):
                    continue
                async with self.pool.acquire() as con, con.transaction():
                    added = await con.fetchval(
                        "INSERT INTO flow_api.release_escalations (release_id, slot)"
                        " VALUES ($1, $2) ON CONFLICT DO NOTHING RETURNING release_id",
                        row["id"],
                        slot,
                    )
                    if added is None:
                        continue
                    await governance.append(
                        con,
                        "release.escalated",
                        object_kind="workflow",
                        object_id=row["workflow"],
                        actor="flow-control",
                        detail={"release": row["id"], "slot": slot, "working_days": working_days},
                    )
                    new.append(
                        {
                            "release": row["id"],
                            "slot": slot,
                            "workflow": row["workflow"],
                            "folder": row["folder"],
                            "submitter": row["submitter"],
                        }
                    )
        return new

    async def _deputised(self, slot: str, folder: str, environment: str) -> bool:
        """Whether a designated holder of ``slot`` for ``folder`` has an
        active deputy there. The reviewer slot has no designated holders: any
        reviewer of the folder may decide, so it is never deputised."""
        if slot not in DESIGNATED:
            return False
        holders = {
            r["person"]
            for r in await self.pool.fetch(
                "SELECT person, folder FROM flow_access.designations"
                " WHERE kind = $1 AND revoked_at IS NULL",
                slot,
            )
            if within(folder, r["folder"])
        }
        if not holders:
            return False
        rows = await self.pool.fetch(
            "SELECT folder FROM flow_access.delegations WHERE ended_at IS NULL"
            " AND until > clock_timestamp() AND valid_from <= clock_timestamp()"
            " AND environment = $1 AND delegator = ANY($2::text[])",
            environment,
            sorted(holders),
        )
        return any(within(folder, r["folder"]) for r in rows)

    async def decisions(self, release_id: int) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT slot, person, decision, decided_at, reason FROM flow_api.release_decisions"
            " WHERE release_id = $1 ORDER BY decided_at",
            release_id,
        )
        return [{**dict(r), "decided_at": r["decided_at"].isoformat()} for r in rows]

    async def approved(
        self, workflow: str, environment: str, deployment_digest: str
    ) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            f"SELECT {_COLUMNS} FROM flow_api.releases"  # noqa: S608 - constant
            " WHERE workflow = $1 AND environment = $2 AND deployment_digest = $3"
            " AND state = 'approved' AND blocked_at IS NULL ORDER BY id DESC LIMIT 1",
            workflow,
            environment,
            deployment_digest,
        )
        return None if row is None else _release(row)

    async def current(self, environment: str, states: Iterable[str]) -> list[dict[str, Any]]:
        """Releases of ``environment`` in ``states`` with their definition,
        newest first (records of processing, works-council feed; ADR 0073)."""
        rows = await self.pool.fetch(
            f"SELECT {_COLUMNS}, definition FROM flow_api.releases"  # noqa: S608 - constant
            " WHERE environment = $1 AND state = ANY($2::text[]) ORDER BY id DESC",
            environment,
            sorted(states),
        )
        out = []
        for row in rows:
            item = _release(row)
            item["definition"] = row["definition"]
            out.append(item)
        return out

    async def pending(self, workflow: str, environment: str) -> bool:
        """Whether a release of ``workflow`` waits for its review here."""
        found: bool = await self.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM flow_api.releases WHERE workflow = $1"
            " AND environment = $2 AND state = 'submitted')",
            workflow,
            environment,
        )
        return found

    async def active(self, workflow: str, environment: str) -> dict[str, Any] | None:
        row = await self.pool.fetchrow(
            f"SELECT {_COLUMNS}, definition, lock FROM flow_api.releases"  # noqa: S608
            " WHERE workflow = $1 AND environment = $2 AND state = 'active'",
            workflow,
            environment,
        )
        if row is None:
            return None
        out = _release(row)
        out["definition"] = row["definition"]
        out["lock"] = _json(row["lock"])
        return out

    async def evidence(
        self, *, release_id: int | None = None, key: str | None = None
    ) -> list[dict[str, Any]]:
        rows = await self.pool.fetch(
            "SELECT seq, business_key, release_id, workflow, folder, environment, slot,"
            " decision, person, deputy, deployment_digest, parameter_hash, risk_level, decided_at,"
            " pseudonymised_at FROM flow_gov.approval_evidence"
            " WHERE ($1::bigint IS NULL OR release_id = $1)"
            " AND ($2::text IS NULL OR business_key = $2) ORDER BY seq",
            release_id,
            key,
        )
        return [
            {
                **dict(r),
                "decided_at": r["decided_at"].isoformat(),
                "pseudonymised_at": r["pseudonymised_at"] and r["pseudonymised_at"].isoformat(),
            }
            for r in rows
        ]

    # -- writing (flow-control) -----------------------------------------------------

    async def submit(
        self,
        release: dict[str, Any],
        *,
        actor: str,
        also: Callable[[asyncpg.Connection, int], Awaitable[dict[str, Any]]] | None = None,
    ) -> dict[str, Any]:
        """Store a submitted release; ``also`` runs in its transaction with
        the new id and adds its answer (the number of a restore)."""
        promoted = release.get("promoted_from")
        added: dict[str, Any] = {}
        async with self.pool.acquire() as con, con.transaction():
            release_id = await self._insert(con, release, "submitted")
            if also is not None:
                added = await also(con, release_id)
            await governance.append(
                con,
                "release.promoted" if promoted else "release.submitted",
                object_kind="workflow",
                object_id=release["workflow"],
                actor=actor,
                detail={
                    "release": release_id,
                    "digest": release["deployment_digest"],
                    "level": release["risk_level"],
                    "class": release["change_class"],
                    # A restore names the version its content comes from (ADR 0170).
                    **(
                        {"restored_from": str(release["restored_from"])}
                        if release.get("restored_from")
                        else {}
                    ),
                    **(
                        {
                            "from_environment": promoted["environment"],
                            "from_digest": promoted["definition_digest"],
                        }
                        if promoted
                        else {}
                    ),
                },
            )
        out = await self.get(release_id)
        assert out is not None  # noqa: S101 - written above
        return out | added

    async def deciders(self, release_id: int) -> tuple[set[str], set[str], set[str]]:
        """Who can decide an open decision of a submitted release, to tell
        them (issue 189): persons, groups, and the persons never told (who
        submitted or wrote the version). A named person or group comes from
        the entries frozen with the version, a designated person from the
        designations of the folder, a reviewer from the bindings of the
        folder, and for the slot of a service account the persons who may
        assign that account (FLO-27-A4)."""
        persons: set[str] = set()
        groups: set[str] = set()
        row = await self.pool.fetchrow(
            "SELECT folder, environment, slots, approvers, submitter, authors,"
            " ARRAY(SELECT d.slot FROM flow_api.release_decisions d WHERE d.release_id = r.id)"
            " AS decided FROM flow_api.releases r WHERE r.id = $1 AND r.state = 'submitted'",
            release_id,
        )
        if row is None:
            return persons, groups, set()
        folder = access_folder(row["folder"])
        roles: set[str] = set()
        for slot in [s for s in _json(row["slots"]) if s not in set(row["decided"])]:
            entry = entry_of(slot, _json(row["approvers"]))
            if slot == service_accounts.SLOT:
                async with self.pool.acquire() as con:
                    account = await self._account(con, release_id)
                persons |= {
                    r["subject"]
                    for r in await self.pool.fetch(
                        "SELECT subject FROM flow_access.service_account_rights"
                        " WHERE revoked_at IS NULL AND \"right\" = 'assign' AND kind = 'person'"
                        " AND account = $1 AND environment = $2",
                        account,
                        row["environment"],
                    )
                }
                continue
            if entry is None:
                roles |= {slot} & (DESIGNATED | {"reviewer"})
                continue
            for a in entry.alternatives:
                if a.kind == "person":
                    persons.add(a.id)
                elif a.kind == "group":
                    groups.add(a.id)
                else:
                    roles.add(a.id)
        for kind in sorted(roles & DESIGNATED):
            persons |= {
                r["person"]
                for r in await self.pool.fetch(
                    "SELECT person, folder FROM flow_access.designations"
                    " WHERE kind = $1 AND revoked_at IS NULL",
                    kind,
                )
                if within(folder, r["folder"])
            }
        if "reviewer" in roles:
            for r in await self.pool.fetch(
                "SELECT kind, subject, folder FROM flow_access.bindings"
                " WHERE role = 'reviewer' AND environment = $1 AND revoked_at IS NULL"
                " AND kind IN ('person', 'group')",
                row["environment"],
            ):
                if within(folder, r["folder"]):
                    (persons if r["kind"] == "person" else groups).add(r["subject"])
        return persons, groups, {row["submitter"], *(_json(row["authors"]) or [])} - {""}

    async def _holds(  # noqa: PLR0913 - the facts of one slot
        self,
        con: asyncpg.Connection,
        row: dict[str, Any],
        slot: str,
        person: str,
        *,
        check_owner: bool,
        reviewer: bool,
        groups: Iterable[str],
    ) -> bool:
        """Whether ``person`` holds ``slot`` of the release by a designation,
        by the right to assign its service account, or by an entry frozen
        with the version (ADR 0218)."""
        folder = access_folder(row["folder"])
        if slot == service_accounts.SLOT:
            # FLO-27-A4: the person who may assign the named account.
            return await ServiceAccountRights.may_assign(
                con, await self._account(con, int(row["id"])), person, row["environment"]
            )
        entry = entry_of(slot, row["approvers"])
        if entry is not None:
            return await self._named(con, entry, person, folder, reviewer=reviewer, groups=groups)
        return slot in DESIGNATED and (
            await self.access.designated(slot, person, folder, con)
            or (check_owner and slot == "data_owner" and folder == CHECK_FOLDER)
        )

    async def _named(
        self,
        con: asyncpg.Connection,
        entry: Entry,
        person: str,
        folder: str,
        *,
        reviewer: bool,
        groups: Iterable[str],
    ) -> bool:
        """Whether ``entry`` names ``person`` today: by id, by one of
        ``groups``, as a designated person of ``folder``, or as a reviewer of
        the folder (groups and reviewer as flow-api found them). A person the
        directory holds as inactive is named by nothing."""
        if not person:
            return False
        active = await con.fetchval(
            "SELECT active FROM flow_directory.persons WHERE person_id = $1", person
        )
        if active is False:
            return False
        roles = {"reviewer"} if reviewer else set()
        for kind in ("data_owner", "dpo"):
            if any(a.kind == "role" and a.id == kind for a in entry.alternatives) and (
                await self.access.designated(kind, person, folder, con)
            ):
                roles.add(kind)
        return entry.names(person=person, groups=groups, roles=roles)

    async def _insert(self, con: asyncpg.Connection, r: dict[str, Any], state: str) -> int:
        release_id: int = await con.fetchval(
            "INSERT INTO flow_api.releases (workflow, folder, environment, definition,"
            " definition_digest, behaviour_digest, deployment_digest, lock, capabilities, diff,"
            " risk_level, risk_reasons, slots, change_class, author_ceiling, submitter, authors,"
            " state, express, promoted_from, change_note, untrusted_origin, rules_version,"
            " approvers)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10,"
            " $11, $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24)"
            " RETURNING id",
            r["workflow"],
            r["folder"],
            r["environment"],
            r["definition"],
            r["definition_digest"],
            r["behaviour_digest"],
            r["deployment_digest"],
            r["lock"],
            r["capabilities"],
            r.get("diff"),
            r["risk_level"],
            r["risk_reasons"],
            r["slots"],
            r["change_class"],
            r["author_ceiling"],
            r["submitter"],
            r["authors"],
            state,
            bool(r.get("express", False)),
            r.get("promoted_from"),
            str(r.get("change_note") or ""),
            bool(r.get("untrusted_origin", False)),
            r.get("rules_version"),
            r.get("approvers"),
        )
        return release_id

    async def _evidence(
        self,
        con: asyncpg.Connection,
        row: dict[str, Any],
        *,
        slot: str,
        decision: str,
        person: str,
        deputy: str = "",
    ) -> None:
        await con.execute(
            "INSERT INTO flow_gov.approval_evidence (business_key, release_id, workflow,"
            " folder, environment, slot, decision, person, deployment_digest, parameter_hash,"
            " risk_level, deputy) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)",
            business_key(row["id"], row["workflow"]),
            row["id"],
            row["workflow"],
            row["folder"],
            row["environment"],
            slot,
            decision,
            person,
            row["deployment_digest"],
            parameter_hash(row),
            row["risk_level"],
            deputy or None,
        )

    async def decide(  # noqa: PLR0913 - the facts of one decision
        self,
        release_id: int,
        *,
        slot: str,
        person: str,
        decision: str,
        actor: str,
        deputy: str = "",
        reason: str = "",
        check_owner: bool = False,
        reviewer: bool = False,
        groups: Iterable[str] = (),
    ) -> dict[str, Any]:
        """``person`` holds the slot; ``deputy`` decides for them (SE-28).
        ``reviewer`` and ``groups``: flow-api found ``person`` a reviewer of
        the folder and in these groups, for an entry that names them (ADR
        0218), as it does for the approval tasks of runs. While
        four eyes are on the deputy must not be an author nor have decided in
        another slot, and the holder must not have decided as someone's
        deputy (ADR 0058); while they are off such a decision is flagged
        ``selbstfreigabe`` (ADR 0205).
        ``reason`` is kept with the decision and shown to the author
        (FLO-07-A5); the chain records only that one was given."""
        if decision not in {"approve", "reject"}:
            raise ReleaseError("FLOW-API-INVALID-REQUEST", "decision must be approve or reject")
        given = checked_reason(reason)
        async with self.pool.acquire() as con, con.transaction():
            raw = await con.fetchrow(
                f"SELECT {_COLUMNS} FROM flow_api.releases WHERE id = $1"  # noqa: S608
                " FOR UPDATE",
                release_id,
            )
            if raw is None:
                raise ReleaseError("FLOW-API-NOT-FOUND")
            row = _release(raw)
            late = (
                row["express"]
                and slot == "data_owner"
                and row["state"] in {"approved", "active"}
                and row["blocked_at"] is None
            )
            if row["state"] != "submitted" and not late:
                raise ReleaseError("FLOW-API-CONFLICT", f"release is {row['state']}")
            taken = [
                Decision(d["slot"], d["person"], d["decision"])
                for d in await con.fetch(
                    "SELECT slot, person, decision FROM flow_api.release_decisions"
                    " WHERE release_id = $1",
                    release_id,
                )
            ]
            designated = await self._holds(
                con,
                row,
                slot,
                person,
                # Check identity C, as flow-api found it, holds the data owner
                # slot of the check folder and nothing else (ADR 0176,
                # addendum); every other rule of the slot stays.
                check_owner=check_owner and not deputy,
                reviewer=reviewer,
                groups=groups,
            )
            authors = authors_of(row)
            four_eyes = self.four_eyes.on()
            own = bool(person) and person in authors
            reason = (
                self_review(slot=slot, deputy=deputy, needs=review_needs(row, four_eyes=four_eyes))
                if own
                else ""
            ) or refusal(
                slots=row["slots"],
                # The author's own review was decided above.
                authors=authors - {person} if own else authors,
                decisions=taken,
                person=person,
                slot=slot,
                designated=designated,
                four_eyes=four_eyes,
            )
            if reason:
                raise ReleaseError(REFUSALS[reason], "" if reason != "review_self" else "four_eyes")
            if decision == "approve":
                await self._llm_gate(con, release_id)
            repeated = any(d.person == person for d in taken)
            if deputy or taken:
                deputies = {
                    d["deputy"]
                    for d in await con.fetch(
                        "SELECT deputy FROM flow_api.release_decisions"
                        " WHERE release_id = $1 AND deputy IS NOT NULL",
                        release_id,
                    )
                }
                deputy_own = bool(deputy) and deputy in {*row["authors"], row["submitter"]}
                twice = (bool(deputy) and deputy in {d.person for d in taken} | deputies) or (
                    person in deputies
                )
                if four_eyes and deputy_own:
                    raise ReleaseError(REFUSALS["own_work"])
                if four_eyes and twice:
                    raise ReleaseError(REFUSALS["same_person"])
                repeated = repeated or deputy_own or twice
            await con.execute(
                "INSERT INTO flow_api.release_decisions (release_id, slot, person, decision,"
                " deputy, reason) VALUES ($1, $2, $3, $4, $5, $6)",
                release_id,
                slot,
                person,
                decision,
                deputy or None,
                given or None,
            )
            await self._evidence(
                con, row, slot=slot, decision=decision, person=person, deputy=deputy
            )
            state = row["state"]
            if late:
                # The data owner's review of an express release (SE-56 d): an
                # approval ends the review period, a rejection blocks.
                await _reviewed_late(con, row, refused=decision == "reject")
            else:
                state = outcome(
                    row["slots"], [*taken, Decision(slot, person, decision)], express=row["express"]
                )
                if state != "submitted":
                    pending = row["express"] and state == "approved" and slot == "reviewer"
                    due = review_due(dt.datetime.now(dt.UTC), holidays=self.holidays)
                    await con.execute(
                        "UPDATE flow_api.releases SET state = $2, decided_at = clock_timestamp(),"
                        " review_due = $3 WHERE id = $1",
                        release_id,
                        state,
                        due if pending else None,
                    )
            await governance.append(
                con,
                "release.decided",
                object_kind="workflow",
                object_id=row["workflow"],
                actor=actor,
                detail={
                    "release": release_id,
                    "slot": slot,
                    "decision": decision,
                    "state": state,
                    "express": bool(row["express"]),
                    "four_eyes": four_eyes,
                    "selbstfreigabe": own or repeated,
                    "reason_given": bool(given),
                    **({"deputy_for": person} if deputy else {}),
                },
            )
        out = await self.get(release_id)
        assert out is not None  # noqa: S101 - locked above
        return out

    async def may_assign(self, release_id: int, person: str) -> bool:
        """Whether ``person`` may fill the slot ``service_account`` of the
        release (FLO-27-A4): the right ``assign`` for its account."""
        async with self.pool.acquire() as con:
            environment = await con.fetchval(
                "SELECT environment FROM flow_api.releases WHERE id = $1", release_id
            )
            account = await self._account(con, release_id)
            return bool(environment) and await ServiceAccountRights.may_assign(
                con, account, person, str(environment)
            )

    async def assigners(self, release_id: int) -> tuple[str, list[str]]:
        """The service account of the release and the persons who hold
        ``assign`` for it in the release's environment and can still sign
        in (FLO-27-A4)."""
        async with self.pool.acquire() as con:
            environment = await con.fetchval(
                "SELECT environment FROM flow_api.releases WHERE id = $1", release_id
            )
            account = await self._account(con, release_id)
            if not account or not environment:
                return account, []
            # A person the directory knows as inactive or locked cannot sign
            # in to decide; one it does not know is kept, as ``may_assign`` does.
            rows = await con.fetch(
                "SELECT r.subject FROM flow_access.service_account_rights r"
                " LEFT JOIN flow_directory.persons p ON p.person_id = r.subject"
                " WHERE r.revoked_at IS NULL AND r.\"right\" = 'assign' AND r.kind = 'person'"
                " AND r.account = $1 AND r.environment = $2"
                " AND (p.person_id IS NULL OR (p.active AND p.locked_at IS NULL))"
                " ORDER BY r.subject",
                account,
                str(environment),
            )
            return account, [str(r["subject"]) for r in rows]

    @staticmethod
    async def _account(con: asyncpg.Connection, release_id: int) -> str:
        """The service account the definition of the release acts as."""
        text = await con.fetchval(
            "SELECT definition FROM flow_api.releases WHERE id = $1", release_id
        )
        return service_accounts.declared_account(load(str(text or "")).data) or ""

    async def _llm_gate(self, con: asyncpg.Connection, release_id: int, lock: Any = None) -> None:
        """ADR 0083: no approval and no activation of a release with a
        language-model step without a passed test-set run of its pins."""
        if self.llm is None:
            return
        if lock is None:
            lock = await con.fetchval(
                "SELECT lock FROM flow_api.releases WHERE id = $1", release_id
            )
        code = await self.llm.gate(lock, con)
        if code:
            raise ReleaseError(code)

    async def overdue(self) -> list[dict[str, Any]]:
        """Express releases whose data owner review is overdue (P-23)."""
        rows = await self.pool.fetch(
            f"SELECT {_COLUMNS} FROM flow_api.releases"  # noqa: S608 - constant
            " WHERE review_due < clock_timestamp() AND blocked_at IS NULL"
            " AND state IN ('approved', 'active') ORDER BY id"
        )
        return [_release(r) for r in rows]

    async def block(self, release_id: int, *, reason: str) -> bool:
        """Mark an express release as blocked; False when it was already."""
        async with self.pool.acquire() as con, con.transaction():
            workflow = await con.fetchval(
                "UPDATE flow_api.releases SET blocked_at = clock_timestamp()"
                " WHERE id = $1 AND blocked_at IS NULL RETURNING workflow",
                release_id,
            )
            if workflow is None:
                return False
            await _block_unreviewed(
                con,
                await con.fetchrow(
                    "SELECT id, workflow, environment FROM flow_api.releases WHERE id = $1",
                    release_id,
                ),
            )
            await governance.append(
                con,
                "release.blocked",
                object_kind="workflow",
                object_id=workflow,
                actor="flow-control",
                detail={"release": release_id, "reason": reason},
            )
            return True

    async def activate(
        self,
        con: asyncpg.Connection,
        release: dict[str, Any],
        *,
        actor: str,
        slot: str = "",
        person: str = "",
    ) -> int:
        """Make a release active in its environment; the previous active one
        is superseded. ``slot`` ``self`` (level G) or ``adopt`` (cosmetic
        change) records a release that needs no separate decision; it is
        written here with its decision and evidence. Runs in the caller's
        transaction, so the deployment and the release move together."""
        if slot:
            await self._llm_gate(con, 0, release.get("lock") or {})
            release_id = await self._insert(con, release, "approved")
            await con.execute(
                "INSERT INTO flow_api.release_decisions (release_id, slot, person, decision)"
                " VALUES ($1, $2, $3, 'approve')",
                release_id,
                slot,
                person,
            )
            await self._evidence(
                con,
                {**release, "id": release_id},
                slot=slot,
                decision="self" if slot == "self" else "adopt",
                person=person,
            )
        else:
            release_id = int(release["id"])
            locked = await con.fetchrow(
                "SELECT state, blocked_at FROM flow_api.releases WHERE id = $1 FOR UPDATE",
                release_id,
            )
            if locked is None or locked["state"] != "approved" or locked["blocked_at"]:
                raise ReleaseError("FLOW-API-CONFLICT", "release is not approved")
            await self._llm_gate(con, release_id)
        # SE-56 d: the review an express release still owes does not end with
        # it. A cosmetic change adopted on top runs the same behaviour, and a
        # further express release has no review of its own yet, so the debt
        # passes to the successor with its first due time: the data owner
        # decides on the version that runs, and an overdue review blocks it.
        owed = await con.fetchrow(
            "SELECT id, review_due FROM flow_api.releases"
            " WHERE workflow = $1 AND environment = $2 AND state = 'active'"
            " AND review_due IS NOT NULL AND blocked_at IS NULL AND id <> $3"
            " ORDER BY id DESC LIMIT 1",
            release["workflow"],
            release["environment"],
            release_id,
        )
        await con.execute(
            "UPDATE flow_api.releases SET state = 'superseded'"
            " WHERE workflow = $1 AND environment = $2 AND state = 'active'",
            release["workflow"],
            release["environment"],
        )
        await con.execute(
            "UPDATE flow_api.releases SET state = 'active', activated_at = clock_timestamp(),"
            " decided_at = coalesce(decided_at, clock_timestamp()) WHERE id = $1",
            release_id,
        )
        passed_on = None
        if owed is not None:
            passed_on = await con.fetchval(
                "UPDATE flow_api.releases SET express = true,"
                " review_due = LEAST(coalesce(review_due, $2), $2)"
                " WHERE id = $1 AND ($3 OR review_due IS NOT NULL) RETURNING id",
                release_id,
                owed["review_due"],
                slot == "adopt",
            )
        await governance.append(
            con,
            "release.activated",
            object_kind="workflow",
            object_id=release["workflow"],
            actor=actor,
            detail={
                "release": release_id,
                "slot": slot or "approved",
                **({"review_owed_from": owed["id"]} if owed and passed_on else {}),
            },
            # The activation is one action with one row: the one of the
            # deployment stored with it (workflow.activated, FLO-52-A1).
            forward=False,
        )
        return release_id

    async def earlier(
        self, workflow: str, environment: str, deployment_digest: str
    ) -> dict[str, Any] | None:
        """The release that was active with ``deployment_digest`` before (a
        target of a rollback, AR-38), with its definition; None if there is
        none or it is blocked."""
        row = await self.pool.fetchrow(
            f"SELECT {_COLUMNS}, definition FROM flow_api.releases"  # noqa: S608 - constant
            " WHERE workflow = $1 AND environment = $2 AND deployment_digest = $3"
            " AND state IN ('active', 'superseded') AND activated_at IS NOT NULL"
            " AND blocked_at IS NULL ORDER BY id DESC LIMIT 1",
            workflow,
            environment,
            deployment_digest,
        )
        if row is None:
            return None
        out = _release(row)
        out["definition"] = row["definition"]
        return out

    async def reactivate(
        self, con: asyncpg.Connection, release: dict[str, Any], *, actor: str
    ) -> int:
        """Rollback (AR-38): make a superseded release active again; the
        current one is superseded. Runs in the caller's transaction with the
        deployment; the chain entry ``release.rolled_back`` is the audit."""
        release_id = int(release["id"])
        locked = await con.fetchrow(
            "SELECT state, blocked_at FROM flow_api.releases WHERE id = $1 FOR UPDATE",
            release_id,
        )
        if locked is None or locked["state"] != "superseded" or locked["blocked_at"]:
            raise ReleaseError("FLOW-API-CONFLICT", "release is not a superseded one")
        await con.execute(
            "UPDATE flow_api.releases SET state = 'superseded'"
            " WHERE workflow = $1 AND environment = $2 AND state = 'active'",
            release["workflow"],
            release["environment"],
        )
        await con.execute(
            "UPDATE flow_api.releases SET state = 'active', activated_at = clock_timestamp()"
            " WHERE id = $1",
            release_id,
        )
        await governance.append(
            con,
            "release.rolled_back",
            object_kind="workflow",
            object_id=release["workflow"],
            actor=actor,
            detail={"release": release_id, "digest": release["deployment_digest"]},
        )
        return release_id


async def _reviewed_late(con: asyncpg.Connection, release: Any, *, refused: bool) -> None:
    """The data owner's late decision on an express release: the review
    period ends; a refusal blocks it and the versions it came from."""
    await con.execute(
        "UPDATE flow_api.releases SET review_due = NULL,"
        " blocked_at = CASE WHEN $2 THEN clock_timestamp() END WHERE id = $1",
        release["id"],
        refused,
    )
    if refused:
        await _block_unreviewed(con, release)


async def _block_unreviewed(con: asyncpg.Connection, release: Any) -> None:
    """With a release whose review was refused or ran out, block every
    earlier version of the workflow that went live and still owes that
    review: the debt came from them, and a rollback must not make what was
    refused run again (SE-56 d)."""
    await con.execute(
        "UPDATE flow_api.releases SET blocked_at = clock_timestamp()"
        " WHERE workflow = $1 AND environment = $2 AND id < $3"
        " AND review_due IS NOT NULL AND blocked_at IS NULL AND activated_at IS NOT NULL",
        release["workflow"],
        release["environment"],
        release["id"],
    )


async def _reviewed_base(
    pool: asyncpg.Pool, workflow: str, environment: str
) -> tuple[bool, str | None]:
    """Whether the active release of ``workflow`` still owes a review, and
    then the definition of the last release that went live and owes none
    (None when every version so far owes one)."""
    owed = await pool.fetchval(
        "SELECT review_due IS NOT NULL FROM flow_api.releases"
        " WHERE workflow = $1 AND environment = $2 AND state = 'active'"
        " ORDER BY id DESC LIMIT 1",
        workflow,
        environment,
    )
    if not owed:
        return False, None
    base: str | None = await pool.fetchval(
        "SELECT definition FROM flow_api.releases"
        " WHERE workflow = $1 AND environment = $2 AND state = 'superseded'"
        " AND activated_at IS NOT NULL AND review_due IS NULL AND blocked_at IS NULL"
        " ORDER BY id DESC LIMIT 1",
        workflow,
        environment,
    )
    return True, base


async def blocked_capabilities(
    pool: asyncpg.Pool, capabilities: list[str], switches: list[str]
) -> list[str]:
    """What the current policy blocks of ``capabilities`` (AR-38): kill
    switches that are on (``switches`` from the execution layer: global, per
    provider, per capability) and providers that are not accepted (suspended,
    only proposed, or no longer registered)."""
    providers = sorted({p for c in capabilities if (p := provider_of(c))})
    scopes = {
        "global",
        *(f"capability:{c}" for c in capabilities),
        *(f"provider:{p}" for p in providers),
    }
    states = {
        r["name"]: r["state"]
        for r in await pool.fetch(
            "SELECT name, state FROM flow_providers.providers WHERE name = ANY($1::text[])",
            providers,
        )
    }
    out = [s for s in switches if s in scopes]
    out += [
        f"provider:{p}:{states.get(p, 'unregistered')}"
        for p in providers
        if states.get(p) != "accepted"
    ]
    return sorted(out)


def provider_of(capability: str) -> str | None:
    """``tool:<provider>/<action>:<effect>`` names its provider; the other
    kinds (connection, llm, state) are checked through the environment."""
    kind, _, rest = capability.partition(":")
    if kind != "tool":
        return None
    provider, slash, _ = rest.partition("/")
    return provider if slash else None


@dataclass(frozen=True)
class Prepared:
    """A definition planned for a release in one environment."""

    planned: dict[str, Any]
    release: dict[str, Any]
    assessment: Assessment
    change: str
    # ADR 0218: the rules of the installation ask for no approval of this
    # version although its level is above G.
    no_approval: bool = False

    @property
    def alone(self) -> bool:
        """The level needs no approval: G, or a level the rules of the
        installation leave without one. ``second_person`` still overrides."""
        return self.assessment.level == "G" or self.no_approval

    @property
    def second_person(self) -> bool:
        """ADR 0114: a draft that came from a bundle without a trusted
        signature is never activated by one person alone, whatever its level
        or change class; its first activation takes an approved release.
        ADR 0152: neither is a change of behaviour that names a service
        account (FLO-27-A4)."""
        return bool(self.release.get("untrusted_origin")) or (
            service_accounts.SLOT in self.release["slots"] and self.change != "cosmetic"
        )


async def prepare(  # noqa: PLR0913 - the facts a release is built from
    text: str,
    *,
    registry: Registry,
    environment: Environment,
    deployments: Deployments,
    access: AccessStore,
    submitter: str,
    use_rights: frozenset[str] = frozenset(),
    codetermination: Codetermination | None = None,
    planner: Interpreter | None = None,
) -> Prepared:
    """Plan ``text`` and derive risk level (SE-13), author ceiling (SE-14),
    change class against the active deployment (SE-56), the authors in the
    diff (SE-12 a) and the capability diff. flow-api uses it to choose the
    path, flow-control computes it again before it writes anything.

    A service account in ``run_as`` adds the slot of a person who may
    assign it (FLO-27-A4, ADR 0152); whether the proposing person may name
    it at all is :func:`papaia_flow_services.service_accounts.selectable`."""
    policy = codetermination or Codetermination()
    planned = workflows.plan(text, registry, environment, ValidatorSettings(codetermination=policy))
    if not planned["ok"]:
        raise ReleaseError("FLOW-API-DEFINITION-INVALID", "see issues")
    gate(text, policy)
    data = load(text).data
    account = service_accounts.declared_account(data)
    meta = workflows.metadata(text)
    lock = planned["lock"] or {}
    ceiling = sorted(set(lock.get("connections", {})) - set(use_rights))
    private = await access.private(access_folder(meta["folder"]), environment.name)
    assessment = codetermined(
        classify(data, planned["capabilities"], private_folder=private, beyond_ceiling=ceiling),
        data,
        planned["capabilities"],
        policy,
    )
    new = Version(planned["behaviour_digest"], lock, tuple(planned["capabilities"]))
    active = await deployments.active(meta["name"])
    old = None
    diff = None
    if active is not None:
        report = validate_text(active["definition"])
        old = Version(
            report.behaviour_digest, active.get("lock") or {}, tuple(active["capabilities"])
        )
        # The diff is what a reviewer reads. While the version that runs
        # still owes a review (an express release, or a change adopted on top
        # of one), a diff against it would leave out what nobody reviewed:
        # compare with the last version that met its requirement instead, or
        # show the whole workflow as new when there is none (SE-56 d).
        owed, base = await _reviewed_base(deployments.pool, meta["name"], environment.name)
        if not owed:
            diff = workflows.diff(active["definition"], text, registry, environment)
        elif base is not None:
            diff = workflows.diff(base, text, registry, environment)
        if environment.evaluation_gate:
            known = await verdicts(deployments.pool, meta["name"])
            await _evaluated(planner, active, text, lock, known)
    authors = set(await deployments.draft_authors(meta["name"]))
    if submitter:
        authors.add(submitter)
    untrusted = await deployments.draft_untrusted(meta["name"])
    slots = service_accounts.release_slots(assessment.slots, account)
    if untrusted:
        # No self approval: a reviewer who is none of the authors (the
        # importer is one) decides, also at level G.
        slots = [s for s in slots if s != "self"]
        if "reviewer" not in slots:
            slots.insert(0, "reviewer")
    # ADR 0218: the rules of the installation may leave a team workflow
    # without an approval. The version then carries the slot of level G, the
    # author's own, and the rules it was prepared with.
    rules = await approval_rules.in_force(deployments.pool)
    free = no_approval(
        rules,
        level=assessment.level,
        slots=slots,
        untrusted_origin=bool(untrusted),
        service_account=account is not None,
    )
    if free:
        slots = [SELF]
    # ADR 0218: the entries of the level take the place of the reviewers and
    # are frozen with the version.
    named = () if free else rules.of(assessment.level)
    with_entries = entry_slots(slots, named)
    approvers = [e.plain() for e in named] if with_entries != slots else None
    slots = with_entries
    release = {
        "workflow": meta["name"],
        "folder": meta["folder"],
        "environment": environment.name,
        "definition": text,
        "definition_digest": planned["definition_digest"],
        "behaviour_digest": planned["behaviour_digest"],
        "deployment_digest": planned["deployment_digest"],
        "lock": lock,
        "capabilities": planned["capabilities"],
        "diff": diff,
        "risk_level": assessment.level,
        "risk_reasons": list(assessment.reasons),
        "slots": slots,
        "change_class": change_class(old, new),
        "author_ceiling": ceiling,
        "submitter": submitter,
        "authors": sorted(authors),
        "untrusted_origin": untrusted,
        "rules_version": rules.version or None,
        "approvers": approvers,
    }
    return Prepared(planned, release, assessment, release["change_class"], no_approval=free)


async def _evaluated(
    planner: Interpreter | None,
    active: dict[str, Any],
    text: str,
    lock: dict[str, Any],
    known: Mapping[str, bool],
) -> None:
    """ADR 0191: no case of the evaluation got worse than on the active version."""
    if planner is None:
        raise ReleaseError("FLOW-REL-EVALUATION-WORSE", "no planner to replay the cases")
    worse = await evaluation_gate.worse(
        planner,
        (str(active["definition"]), pinned_env(active.get("lock")) or {}),
        (text, pinned_env(lock) or {}),
        known,
    )
    if worse:
        raise ReleaseError("FLOW-REL-EVALUATION-WORSE", ", ".join(worse[:10]))


def gate(text: str, policy: Codetermination) -> None:
    """ADR 0073: every missing compliance statement is an error at release.
    No path into an environment skips it (submission, self approval,
    adoption and promotion all prepare the definition)."""
    report = validate_text(text, ValidatorSettings(codetermination=policy, release=True))
    missing = [i for i in report.issues if i.code.startswith("FLOW-COMPLIANCE-")]
    if missing:
        raise ReleaseError(
            "FLOW-REL-COMPLIANCE-INCOMPLETE",
            ", ".join(sorted({i.code for i in missing})),
            issues=[i.to_dict() for i in missing],
        )


def codetermined(
    assessment: Assessment,
    data: dict[str, Any],
    capabilities: Iterable[str],
    policy: Codetermination,
) -> Assessment:
    """The works-council route of Studio (ADR 0073 point 4): ``approval``
    adds the slot ``works_council``; ``info`` and ``approval`` are named in
    the reasons, so the release, its explanation and the feed show them."""
    llm = any(c.startswith("llm:") and c.endswith(":data") for c in capabilities)
    way = route(data.get("spec", {}), policy, llm=llm)
    if way not in {"info", "approval"}:
        return assessment
    extra = ("works_council",) if way == "approval" else ()
    return Assessment(
        assessment.level,
        (*assessment.reasons, f"codetermination:{way}"),
        (*assessment.extra_slots, *extra),
    )


def escalation_days(text: str | None) -> int:
    """``FLOW_RELEASE_ESCALATION_DAYS``: working days from 1 to 30, default 3.
    Anything else is refused, so a typo cannot turn the escalation off."""
    if text is None or not text.strip():
        return ESCALATION_WORKING_DAYS
    value = int(text.strip())
    if not 1 <= value <= 30:  # noqa: PLR2004 - documented bound
        raise ValueError("FLOW_RELEASE_ESCALATION_DAYS must be between 1 and 30")
    return value


async def escalate_and_remind(releases: Releases, notifications: Any) -> int:
    """Escalate what waited too long (ADR 0059) and remind who can decide it
    and the administrators it went to (issue 189). The escalation stands
    when nobody is reached: a failure of the reminder is logged."""
    new = await releases.escalate()
    for one in new if notifications is not None else ():
        try:
            persons, groups, never = await releases.deciders(int(one["release"]))
            async with releases.pool.acquire() as con, con.transaction():
                await notifications.release_waiting(
                    con,
                    release=int(one["release"]),
                    slot=str(one["slot"]),
                    workflow=str(one["workflow"]),
                    folder=str(one["folder"]),
                    submitter=str(one["submitter"] or ""),
                    persons=persons,
                    groups=groups,
                    roles=("flow-admin",),
                    exclude=never,
                )
        except Exception as exc:  # noqa: BLE001 - the escalation stands without the reminder
            log.warning("release %s: reminder not sent (%s)", one["release"], type(exc).__name__)
    return len(new)


async def block_overdue(releases: Releases, layer: Any) -> int:
    """SE-56 d: block every express release whose data owner review is
    overdue; an active one stops through the kill switch of its workflow."""
    count = 0
    for release in await releases.overdue():
        if await releases.block(release["id"], reason="express review overdue (P-23)"):
            count += 1
            if release["state"] == "active":
                await layer.set_kill_switch(
                    f"workflow:{release['workflow']}",
                    True,
                    reason="express review overdue (P-23)",
                    actor="flow-control",
                )
    return count
