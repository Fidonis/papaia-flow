"""Data-subject requests (DS-09, T-59, T-60; ADR 0087).

The data protection officer files a request through the API; flow-control
records it in ``flow_api.subject_requests`` and executes it:

* ``access`` (Art. 15): finds the runs the person started or whose payload
  carries one of the person's identifiers (exact string value at any depth),
  and lists them in the answer by id only. The export
  (:meth:`SubjectRights.export`) is built when it is fetched and is never
  stored: run payloads with journal, approval tasks and votes, approval
  evidence (plain or pseudonymised), delegations, hand-overs, bindings,
  designations, the access log (by pseudonym), governance entries naming
  the person, state entries, the bucket of the rate limit and earlier
  requests;
* ``erasure`` (Art. 17): erases the payload of the named finished runs with
  their chunk and subflow runs and their artifacts (ADR 0097), deletes
  named state entries and
  pseudonymises the person's approval evidence unless the installation
  keeps a retention duty for it, and drops the person's bucket of the rate
  limit. Each erased run and state entry leaves a
  governance entry without the person (``run.erased``, ``state.erased`` with
  the hash of the key); the block protocol copies them, so a restore erases
  them again (SE-66);
* ``restriction`` and ``lift_restriction`` (Art. 18): restrict the named
  runs in the engine; their payload is withheld from every view and they
  are not retried.

What stays and why is part of every erasure answer (``retained``).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

import asyncpg
from papaia_kit.erasure import Kind

from papaia_flow_engine.interface import (
    ExecutionLayer,
    InvalidTransitionError,
    RunNotFoundError,
)
from papaia_flow_services import (
    directory,
    erasure,
    erasure_journal,
    governance,
    limits,
    notifications,
    person_data,
    person_settings,
    retention,
    trace_debug,
    workflow_requests,
)
from papaia_flow_services import evidence as evidence_lifecycle

KINDS = ("access", "erasure", "restriction", "lift_restriction")
IDENTIFIERS_MAX = 20
RUNS_MAX = 500
STATE_MAX = 100
TEXT_MAX = 200
LIST_MAX = 1000
# Rows per part of the export for the officer; a longer part is named in it.
EXPORT_MAX = 10_000
EXPORT_FORMAT = "papaia-flow-subject-export/1"
# Texts of the own rows the self-service export leaves out (ADR 0124): they
# were written for a run or by others, under rights of that time, and may
# speak of other persons. The rows and their counts stay.
SELF_WITHHELD = {
    "approval_tasks": ("title",),
    "delegations": ("reason",),
    "handovers": ("reason",),
}
REQUEST_YEARS = 3  # records of handled requests (Art. 5 (2) GDPR); ADR 0087

# Why data stays after an erasure (Art. 17 (3) GDPR); shown with every answer.
RETAINED = {
    "governance_chain": (
        "Art. 17 (3) (b), (e): record of governance changes (who changed or approved"
        " what), hash-chained and kept for P-22; it holds no run data"
    ),
    "approval_evidence": (
        "SE-57: kept for GW-33 without content; the person stays in plain text only"
        " while the installation registers a retention duty, then pseudonymised"
    ),
    "access_log": (
        "security log per step with the person's pseudonym and no payload; folded into"
        " daily counts without persons after 90 days (P-20)"
    ),
    "run_audit": "operator actions on runs (who, why), append-only (AR-48), no payload",
    "approval_assignments": (
        "assignees and decisions of approval tasks are the deciders' record; forms and"
        " titles are erased with the run"
    ),
    "access_control": (
        "bindings, designations, delegations and hand-overs end with themselves; they"
        " are records of the access control"
    ),
    "request_record": (
        "this request with its search terms, kept for 3 years to show how it was handled"
        " (Art. 5 (2), Art. 12 GDPR)"
    ),
}


class SubjectRequestError(Exception):
    def __init__(self, code: str, detail: str = "", **extra: Any) -> None:
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.extra = code, detail, extra


def _invalid(detail: str) -> SubjectRequestError:
    return SubjectRequestError("FLOW-API-INVALID-REQUEST", detail)


@dataclass(frozen=True)
class Request:
    kind: str
    reference: str
    person_id: str = ""
    identifiers: tuple[str, ...] = ()
    run_ids: tuple[int, ...] = ()
    state_entries: tuple[tuple[str, str], ...] = ()
    # Erase what has ended and name the rest, instead of refusing all of it.
    skip_active: bool = False

    @property
    def values(self) -> tuple[str, ...]:
        """What is looked for in payloads: the identifiers and the person id."""
        return tuple(dict.fromkeys((*self.identifiers, *filter(None, [self.person_id]))))

    def plain(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "reference": self.reference,
            "person_id": self.person_id,
            "identifiers": list(self.identifiers),
            "run_ids": list(self.run_ids),
            "state_entries": [{"workflow": w, "key": k} for w, k in self.state_entries],
        }


def _text(value: Any, name: str, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or not 1 <= len(value) <= TEXT_MAX:
        raise _invalid(f"{name} is a string of 1 to {TEXT_MAX} characters")
    return value


def _list(value: Any, name: str, most: int) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > most:
        raise _invalid(f"{name} is a list of at most {most} entries")
    return value


def parse(body: Mapping[str, Any]) -> Request:
    """A request from the body of the API; refused when incomplete."""
    kind = body.get("kind")
    if kind not in KINDS:
        raise _invalid("kind is one of " + ", ".join(KINDS))
    person = _text(body.get("person_id"), "person_id")
    identifiers = tuple(
        _text(v, "identifiers[]")
        for v in _list(body.get("identifiers"), "identifiers", IDENTIFIERS_MAX)
    )
    runs = _list(body.get("run_ids"), "run_ids", RUNS_MAX)
    if not all(isinstance(r, int) and not isinstance(r, bool) and r > 0 for r in runs):
        raise _invalid("run_ids are positive integers")
    entries = []
    for entry in _list(body.get("state_entries"), "state_entries", STATE_MAX):
        if not isinstance(entry, dict):
            raise _invalid("state_entries are objects with workflow and key")
        entries.append(
            (_text(entry.get("workflow"), "workflow", True), _text(entry.get("key"), "key", True))
        )
    skip = body.get("skip_active", False)
    if not isinstance(skip, bool) or (skip and kind != "erasure"):
        raise _invalid("skip_active is true or false, for an erasure")
    req = Request(
        kind,
        _text(body.get("reference"), "reference", True),
        person,
        tuple(dict.fromkeys(identifiers)),
        tuple(dict.fromkeys(runs)),
        tuple(dict.fromkeys(entries)),
        skip,
    )
    if kind == "access" and not req.values:
        raise _invalid("an access request names the person or an identifier")
    if kind == "erasure" and not (req.run_ids or req.state_entries or req.person_id):
        raise _invalid("an erasure names runs, state entries or the person")
    if kind in ("restriction", "lift_restriction") and not req.run_ids:
        raise _invalid("a restriction names the runs")
    return req


def key_hash(key: str) -> str:
    return "sha256:" + hashlib.sha256(key.encode()).hexdigest()


def _plain(value: Any) -> Any:
    """JSON-ready form: dataclasses, timestamps and records."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)
    elif isinstance(value, asyncpg.Record):
        value = dict(value)
    return json.loads(json.dumps(value, default=str))


@dataclass
class SubjectRights:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    pseudonyms: governance.Pseudonyms
    evidence_retention: evidence_lifecycle.Retention = field(
        default_factory=evidence_lifecycle.Retention
    )
    run_retention: retention.RunRetention = field(default_factory=retention.RunRetention)

    # -- requests -----------------------------------------------------------------------

    async def handle(self, body: Mapping[str, Any], actor: str) -> dict[str, Any]:
        """Record and execute a request; the answer names no payload."""
        req = parse(body)
        if req.kind == "access":
            runs = await self.layer.find_runs(
                started_by=req.person_id or None, values=req.values, limit=RUNS_MAX
            )
            result: dict[str, Any] = {"runs": len(runs), "truncated": len(runs) >= RUNS_MAX}
            request_id = await self._record(req, actor, result)
            return {
                "id": request_id,
                "kind": req.kind,
                "runs": [r.run_id for r in runs],
                "result": result,
            }
        if req.kind == "erasure":
            ids, waiting = await self._ended(req)
            request_id = await self._record(req, actor, {})
            result = await self._erase(req, ids, request_id, actor)
            result["not_ended"] = waiting
        else:
            on = req.kind == "restriction"
            await self._check_restrictable(req.run_ids, on)
            request_id = await self._record(req, actor, {})
            for run_id in req.run_ids:
                await self.layer.restrict_run(
                    run_id, on, actor=actor, reason=f"subject request {request_id}"
                )
            result = {"runs": list(req.run_ids)}
        await self.pool.execute(
            "UPDATE flow_api.subject_requests SET result = $2, done_at = clock_timestamp()"
            " WHERE id = $1",
            request_id,
            result,
        )
        return {"id": request_id, "kind": req.kind, "result": result}

    async def _record(self, req: Request, actor: str, result: dict[str, Any]) -> int:
        request_id: int = await self.pool.fetchval(
            "INSERT INTO flow_api.subject_requests (kind, reference, person_id, identifiers,"
            " run_ids, state_entries, requested_by, result)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING id",
            req.kind,
            req.reference,
            req.person_id,
            list(req.identifiers),
            list(req.run_ids),
            req.plain()["state_entries"],
            actor,
            result,
        )
        return request_id

    async def _view(self, run_id: int) -> Any:
        try:
            return await self.layer.run(run_id)
        except RunNotFoundError as exc:
            raise SubjectRequestError("FLOW-API-NOT-FOUND", f"run {run_id}") from exc

    async def _ended(self, req: Request) -> tuple[list[int], list[int]]:
        """The runs to erase, and with ``skip_active`` the named ones that
        have not ended or whose chunk or subflow run has not."""
        if not req.skip_active:
            return await self._finished_with_descendants(req.run_ids), []
        ids: list[int] = []
        waiting: list[int] = []
        for run_id in req.run_ids:
            try:
                ids += await self._finished_with_descendants((run_id,))
            except SubjectRequestError as exc:
                if exc.code == "FLOW-SUBJECT-RUN-ACTIVE":
                    waiting.append(run_id)
                elif exc.code != "FLOW-API-NOT-FOUND":
                    raise
                # Else gone since it was found, with its retention.
        return list(dict.fromkeys(ids)), waiting

    async def _finished_with_descendants(self, run_ids: tuple[int, ...]) -> list[int]:
        """The named runs and their chunk and subflow runs; all must have
        ended. A chunk or subflow run that is gone with its own retention is
        passed over; a named run that is gone is not found."""
        seen: list[int] = []
        ended: dict[int, bool] = {}
        todo = list(run_ids)
        while todo:
            run_id = todo.pop(0)
            if run_id in seen:
                continue
            try:
                ended[run_id] = (await self._view(run_id)).finished
            except SubjectRequestError:
                if run_id in run_ids:
                    raise
                continue
            seen.append(run_id)
            rows = await self.pool.fetch(
                "SELECT c.child_run FROM flow_api.batch_chunks c JOIN flow_api.batches b"
                " ON b.id = c.batch_id WHERE b.run_id = $1 AND c.child_run IS NOT NULL"
                " UNION SELECT child_run FROM flow_api.subflows"
                " WHERE parent_run = $1 AND child_run IS NOT NULL",
                run_id,
            )
            todo.extend(int(r["child_run"]) for r in rows)
        active = [r for r in seen if not ended[r]]
        if active:
            raise SubjectRequestError(
                "FLOW-SUBJECT-RUN-ACTIVE", f"runs {active} have not ended", runs=active
            )
        return seen

    async def _check_restrictable(self, run_ids: tuple[int, ...], on: bool) -> None:
        refused = []
        for run_id in run_ids:
            view = await self._view(run_id)
            if on and not view.finished and view.state not in ("running", "waiting", "paused"):
                refused.append(run_id)
        if refused:
            raise SubjectRequestError(
                "FLOW-SUBJECT-RUN-STATE", f"runs {refused} are not processed", runs=refused
            )

    async def _erase(
        self, req: Request, runs: list[int], request_id: int, actor: str
    ) -> dict[str, Any]:
        reason = f"subject request {request_id}"
        erased: list[int] = []
        before: list[int] = []
        artifacts = 0
        for run_id in runs:
            async with self.pool.acquire() as con, con.transaction():
                # The line first: a restore erases the run again (RE-06).
                await erasure_journal.record(
                    con,
                    Kind.ERASE,
                    object_ref=erasure_journal.run_ref(run_id),
                    sub=req.person_id or erasure_journal.run_ref(run_id),
                    reason="art17",
                )
            run = await erasure.erase(self.pool, self.layer, run_id, actor=actor, reason=reason)
            (erased if run.payload else before).append(run_id)
            artifacts += run.artifacts
            await governance.append(
                self.pool,
                "run.erased",
                object_kind="run",
                object_id=str(run_id),
                actor=actor,
                detail={"request": request_id, "artifacts": run.artifacts},
            )
        deleted = 0
        for workflow, key in req.state_entries:
            async with self.pool.acquire() as con, con.transaction():
                gone = await con.fetchval(
                    "WITH d AS (DELETE FROM flow_api.state_entries WHERE workflow = $1"
                    " AND key = $2 RETURNING 1) SELECT count(*) FROM d",
                    workflow,
                    key,
                )
                deleted += int(gone)
                await governance.append(
                    con,
                    "state.erased",
                    object_kind="workflow",
                    object_id=workflow,
                    actor=actor,
                    detail={"request": request_id, "key_hash": key_hash(key)},
                )
        done, kept, buckets, drafts = 0, 0, 0, 0
        if req.person_id:
            async with self.pool.acquire() as con, con.transaction():
                await erasure_journal.record(
                    con,
                    Kind.ERASE_SUBJECT,
                    object_ref=erasure_journal.PERSON,
                    sub=req.person_id,
                    reason="art17",
                )
                drafts = await person_data.erase_drafts(con, req.person_id)
                await directory.forget(con, req.person_id)
            # The bucket of the rate limit: when the person called last (ADR 0117).
            buckets = await limits.erase_person(self.pool, req.person_id)
            done, kept = await evidence_lifecycle.pseudonymise_person(
                self.pool, self.pseudonyms, self.evidence_retention, req.person_id
            )
            # Deliveries, address and preferences of the person (ADR 0113).
            await notifications.erase_person(self.pool, req.person_id)
            await person_settings.erase_person(self.pool, req.person_id)
            # Her requests for workflows with their texts (ADR 0235).
            await workflow_requests.erase_person(self.pool, req.person_id)
            # Debug of traces she asked for, released or ended (ADR 0241).
            async with self.pool.acquire() as con, con.transaction():
                await trace_debug.erase_person(con, req.person_id)
        return {
            "erased_runs": erased,
            "erased_before": before,
            "erased_artifacts": artifacts,
            "state_entries": deleted,
            "evidence_pseudonymised": done,
            "evidence_within_duty": kept,
            "rate_limit_rows": buckets,
            "drafts": drafts,
            "retained": RETAINED,
        }

    # -- overview of a person -------------------------------------------------------------

    async def overview(self, request_id: int, before: int | None = None) -> dict[str, Any]:
        """What Flow holds for an access request, counted as it is now: who
        the person is, the runs by id (page by page, ``next_before``), what an
        erasure leaves and for how long. Built on every call, no payload."""
        person, values, _row = await self._access_request(request_id)
        found = await self.layer.find_runs(
            started_by=person or None, values=values, limit=RUNS_MAX, before=before
        )
        out: dict[str, Any] = {
            "request": request_id,
            "runs": [
                {
                    "run_id": r.run_id,
                    "workflow": r.workflow,
                    "state": r.state,
                    "finished": r.finished,
                    # Else another person's run that names this one.
                    "started": bool(person) and r.started_by == person,
                    # Under an account, but started by an event or a schedule:
                    # what it works on can come from somebody else.
                    "by_itself": r.by_itself,
                }
                for r in found
            ],
            "next_before": found[-1].run_id if len(found) >= RUNS_MAX else None,
        }
        if before is not None:
            return out
        if person:
            out["person"] = await person_data.account(self.pool, person)
            out["held"] = await person_data.counts(self.pool, person, self.pseudonyms.of(person))
            out["sole_owner_of"] = await person_data.sole_owner_of(self.pool, person)
        # Values kept between runs: by workflow and key, never the value.
        entries = await self._state_entries(values, EXPORT_MAX + 1)
        out["state_entries_cut"] = len(entries) > EXPORT_MAX
        out["state_entries"] = [
            # Under a value looked for, or under another key that holds it.
            {"workflow": e["workflow"], "key": e["key"], "own": e["key"] in values}
            for e in entries[:EXPORT_MAX]
        ]
        out["periods"] = {
            "run_days": self.run_retention.succeeded_days,
            "failed_run_days": self.run_retention.failed_days,
            "run_record_days": self.run_retention.metadata_days,
            "access_log_days": governance.ACCESS_KEEP_DAYS,
            "evidence_years": self.evidence_retention.plain_years,
            "request_years": REQUEST_YEARS,
        }
        return out

    async def _access_request(self, request_id: int) -> tuple[str, tuple[str, ...], asyncpg.Record]:
        """Person, search values and row of an access request."""
        row = await self.pool.fetchrow(
            "SELECT kind, reference, person_id, identifiers, requested_at"
            " FROM flow_api.subject_requests WHERE id = $1",
            request_id,
        )
        if row is None:
            raise SubjectRequestError("FLOW-API-NOT-FOUND", f"request {request_id}")
        if row["kind"] != "access":
            raise SubjectRequestError("FLOW-API-CONFLICT", "only an access request has an export")
        person = str(row["person_id"])
        values = tuple(dict.fromkeys((*row["identifiers"], *filter(None, [person]))))
        return person, values, row

    # -- export (Art. 15) ---------------------------------------------------------------

    async def export(
        self, request_id: int, *, before: int | None = None, limit: int = RUNS_MAX
    ) -> dict[str, Any]:
        """Everything Flow holds for an access request. Runs come page by page:
        ``next_before`` names the next one, and a page after the first holds
        runs only. ``truncated`` names every other part that is longer than
        :data:`EXPORT_MAX` rows: nothing is cut without saying so."""
        person, values, row = await self._access_request(request_id)
        identifiers = tuple(row["identifiers"])
        limit = max(1, min(limit, RUNS_MAX))
        found = await self.layer.find_runs(
            started_by=person or None, values=values, limit=limit, before=before
        )
        runs = []
        for summary in found:
            try:
                view = await self.layer.run(summary.run_id)
                journal = await self.layer.journal(summary.run_id)
            except RunNotFoundError:
                continue
            entry = _plain(view)
            if entry["own_trace"] is None:
                # Kept only with a collector of traces (ADR 0237).
                del entry["own_trace"]
            entry["journal"] = [_plain(j) for j in journal]
            entry["found_by"] = "started_by" if person and view.started_by == person else "value"
            entry["by_itself"] = summary.by_itself
            runs.append(entry)
        out: dict[str, Any] = {
            "format": EXPORT_FORMAT,
            "request": request_id,
            "reference": row["reference"],
            "person_id": person,
            "identifiers": list(identifiers),
            "runs": runs,
            "next_before": found[-1].run_id if len(found) >= limit else None,
        }
        if before is not None:
            return out
        out |= {
            "state_entries": await self._state_entries(values, EXPORT_MAX + 1),
            # By the person (plain or pseudonymised) or by a business key (DS-09).
            "approval_evidence": await self._rows(
                "SELECT seq, business_key, release_id, workflow, folder, environment, slot,"
                " decision, person, deputy, decided_at, pseudonymised_at"
                " FROM flow_gov.approval_evidence WHERE person = ANY($1::text[])"
                " OR deputy = ANY($1::text[]) OR business_key = ANY($2::text[])"
                " ORDER BY seq LIMIT $3",
                [person, self.pseudonyms.of(person)] if person else [],
                list(identifiers),
                EXPORT_MAX + 1,
            ),
        }
        if person:
            out |= await self._of_person(person, most=EXPORT_MAX + 1)
            out |= {
                key: [_plain(r) for r in rows]
                for key, rows in (await person_data.rows(self.pool, person, EXPORT_MAX + 1)).items()
            }
            # Her requests for workflows (ADR 0235). The own export of the
            # personal area keeps its published schema; she reads them on
            # GET /me/workflow-requests.
            out["workflow_requests"] = await workflow_requests.of_person(
                self.pool, person, EXPORT_MAX + 1
            )
            # Debug of traces she asked for, released or ended (ADR 0241).
            debug = await trace_debug.of_person(self.pool, person, EXPORT_MAX + 1)
            if debug:
                out["trace_debug"] = debug
        # Every list was asked for one row more than it may show.
        long = sorted(k for k, v in out.items() if isinstance(v, list) and len(v) > EXPORT_MAX)
        out |= {k: out[k][:EXPORT_MAX] for k in long if k != "runs"}
        out["truncated"] = [k for k in long if k != "runs"]
        out["retention"] = RETAINED
        return out

    async def self_export(self, person: str) -> dict[str, Any]:
        """What Flow holds about ``person``, for the person themselves
        (ADR 0124). Only rows tied to the person by their identifier: runs
        they started as a listing without payload, and the person's own
        rows. Payloads, state entries, approval evidence found by business
        key and the governance chain may hold data of others; they stay with
        the request through the data protection officer (DS-09), and so do
        the texts of :data:`SELF_WITHHELD`."""
        if not person:
            raise SubjectRequestError("FLOW-API-FORBIDDEN", "a person only")
        runs = [
            {
                "run_id": s.run_id,
                "workflow": s.workflow,
                "folder": s.folder,
                "state": s.state,
                "started_at": s.started_at.isoformat(),
                "finished": s.finished,
            }
            for s in await self.layer.find_runs(started_by=person, limit=RUNS_MAX)
            if s.started_by == person
        ]
        own = await self._of_person(person, chain=False)
        for category, keys in SELF_WITHHELD.items():
            own[category] = [
                {k: v for k, v in row.items() if k not in keys} for row in own.get(category, [])
            ]
        return {
            "runs": runs,
            **own,
            "approval_evidence": await self._rows(
                "SELECT seq, release_id, workflow, folder, environment, slot, decision,"
                " person, deputy, decided_at, pseudonymised_at FROM flow_gov.approval_evidence"
                " WHERE person = ANY($1::text[]) OR deputy = ANY($1::text[])"
                " ORDER BY seq LIMIT $2",
                [person, self.pseudonyms.of(person)],
                LIST_MAX,
            ),
        }

    async def _rows(self, query: str, *args: Any) -> list[Any]:
        return [_plain(r) for r in await self.pool.fetch(query, *args)]

    async def _state_entries(self, values: tuple[str, ...], most: int) -> list[Any]:
        if not values:
            return []
        return await self._rows(
            "SELECT workflow, key, value, version, last_run, updated_at"
            " FROM flow_api.state_entries WHERE key = ANY($1::text[]) OR EXISTS ("
            " SELECT 1 FROM unnest($1::text[]) AS v(value) WHERE jsonb_path_exists("
            " flow_api.state_entries.value, '$.** ? (@ == $v)', jsonb_build_object('v', v.value)))"
            " ORDER BY workflow, key LIMIT $2",
            list(values),
            most,
        )

    async def _chain_of(self, person: str, most: int) -> list[dict[str, Any]]:
        """Governance entries naming ``person`` anywhere. The chain has no
        index by person: a full scan, for the officer's request only."""
        rows = await self.pool.fetch(
            "SELECT seq, body FROM flow_gov.chain WHERE jsonb_path_exists(body::jsonb,"
            " '$.** ? (@ == $v)', jsonb_build_object('v', $1::text)) ORDER BY seq LIMIT $2",
            person,
            most,
        )
        return [{"seq": r["seq"], **json.loads(r["body"])} for r in rows]

    async def _of_person(
        self, person: str, *, chain: bool = True, most: int = LIST_MAX
    ) -> dict[str, Any]:
        """The person's own rows; with ``chain`` also the governance entries
        naming them (the self-service export leaves them out, ADR 0124)."""
        out = {
            # JSON-ready like every other part: timestamps as text.
            **_plain(await notifications.of_person(self.pool, person, most)),
            "rate_limit": await limits.of_person(self.pool, person),
            # The group "Abläufe" of the personal area (ADR 0175).
            "workflow_settings": await person_settings.of_person(self.pool, person),
            "approval_tasks": await self._rows(
                "SELECT id, run_id, step, workflow, folder, title, state, decision, since,"
                " decided_at, started_by = $1 AS started, $1 = ANY(persons) AS assignee"
                " FROM flow_api.approval_tasks WHERE started_by = $1 OR $1 = ANY(persons)"
                " ORDER BY id LIMIT $2",
                person,
                most,
            ),
            "approval_votes": await self._rows(
                "SELECT task_id, person, deputy, outcome, form, comment, decided_at"
                " FROM flow_api.approval_votes WHERE person = $1 OR deputy = $1"
                " ORDER BY task_id LIMIT $2",
                person,
                most,
            ),
            "delegations": await self._rows(
                "SELECT id, delegator, delegate, folder, environment, roles, reason, created_by,"
                " created_at, valid_from, until, ended_at FROM flow_access.delegations"
                " WHERE delegator = $1 OR delegate = $1 ORDER BY id LIMIT $2",
                person,
                most,
            ),
            "handovers": await self._rows(
                "SELECT id, run_id, from_person, to_person, reason, handed_by, handed_at"
                " FROM flow_access.run_handovers"
                " WHERE from_person = $1 OR to_person = $1 OR handed_by = $1 ORDER BY id LIMIT $2",
                person,
                most,
            ),
            "bindings": await self._rows(
                "SELECT id, folder, role, environment, created_at, revoked_at"
                " FROM flow_access.bindings WHERE kind = 'person' AND subject = $1"
                " ORDER BY id LIMIT $2",
                person,
                most,
            ),
            "designations": await self._rows(
                "SELECT id, kind, folder, created_at, revoked_at FROM flow_access.designations"
                " WHERE person = $1 ORDER BY id LIMIT $2",
                person,
                most,
            ),
            "access_log": await self._rows(
                "SELECT at, workflow, run_id, step_id, attempt, run_mode, scope, decision,"
                " outcome FROM flow_gov.access_log WHERE person = $1 ORDER BY id LIMIT $2",
                self.pseudonyms.of(person),
                most,
            ),
            "requests": await self._rows(
                "SELECT id, kind, reference, requested_at, done_at"
                " FROM flow_api.subject_requests WHERE person_id = $1 ORDER BY id LIMIT $2",
                person,
                most,
            ),
        }
        if chain:
            out["governance"] = await self._chain_of(person, most)
        return out


async def purge_requests(pool: asyncpg.Pool, years: int = REQUEST_YEARS) -> int:
    """Records of requests older than ``years`` (hourly purge)."""
    gone: int = await pool.fetchval(
        "WITH d AS (DELETE FROM flow_api.subject_requests"
        " WHERE requested_at < clock_timestamp() - make_interval(years => $1) RETURNING 1)"
        " SELECT count(*) FROM d",
        years,
    )
    return gone


async def erase_again(
    pool: asyncpg.Pool, layer: ExecutionLayer, entry: Mapping[str, Any], actor: str
) -> None:
    """Apply an erasure of the block protocol after a restore (SE-66). A run
    restored as running is cancelled first (the installation is on hold); a
    run that is gone needs nothing."""
    if entry["action"] == "state.erased":
        await pool.execute(
            "DELETE FROM flow_api.state_entries WHERE workflow = $1"
            " AND 'sha256:' || encode(sha256(convert_to(key, 'UTF8')), 'hex') = $2",
            str(entry["object"]),
            str(entry["detail"]["key_hash"]),
        )
        return
    run_id = int(entry["object"])
    reason = "reapplied after restore"
    try:
        await erasure.erase_run(pool, layer, run_id, actor=actor, reason=reason)
    except RunNotFoundError:
        return
    except InvalidTransitionError:
        try:
            await layer.cancel(run_id, actor=actor, reason=reason)
            await erasure.erase_run(pool, layer, run_id, actor=actor, reason=reason)
        except InvalidTransitionError as exc:
            raise ValueError(f"run {run_id} has not ended; erase it after the hold") from exc
