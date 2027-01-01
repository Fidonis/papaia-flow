"""Approval tasks of runs, escalation and the operating calendar (FA-07,
FA-37, SE-18, SE-28, SE-48, SE-57; ADR 0077).

flow-control owns every write here. Each round of its loop:

1. turns each new wait of a run at an ``approval@1`` step into a task:
   assignees, outcomes, quorum, the hash of the parameters shown, and the
   escalation stages with their due times in working time of the folder;
2. sets the due time of waits whose duration is in working time;
3. fires due stages: ``remind`` marks the task, ``add`` adds assignees,
   ``then`` cancels the run or ends the task with the reject outcome;
   a new task, a reminder and added assignees are told through the
   notification outbox (ADR 0113), and open messages of a task that is
   decided or closed are withdrawn;
4. delivers decided tasks to their run and closes tasks whose run no longer
   waits for them;
5. where the installation has a directory, marks an open task that no active
   person can decide any more (every person of its role or group removed or
   locked later): the run view names it in plain text and the persons
   responsible for the workflow are told once; the mark goes when the task
   reaches somebody again.

A decision (``decide``) is accepted only from a person who is an assignee
(by name, through a group, through a role, or as the deputy of one), for the
parameters they saw (T-26); a person who caused the run decides only while
four eyes are off (below).

Person, group and role are three kinds of assignee (FL-16, FLO-30; addendum
to ADR 0077). A group names a group of the directory by its full path or,
without a slash, by the last segment of the path; a role names a role of the
installation by its exact name. A role never matches a group of the same name
and the reverse, so no kind widens who may decide. :func:`assigned_as` is the
one answer to "is this principal an assignee" for the task list, reading a
task, the decision, the deputy check, the escalation and the expansion to
persons for notifications (:mod:`papaia_flow_services.notifications`).
Every vote leaves an immutable evidence row (SE-57). When an outcome reaches
the quorum the run continues with ``{decision, form, decided_by}``.

A vote may carry a comment (FLO-09-A1), for every outcome optional. The comment stays
with the vote, in the data class of the run: the run view shows it to whoever
sees the run's payload, the erasure of the run removes it, and it is never
part of the run's output, so no later step hands it to a model. The audit
chain names its SHA-256 only.

A person whom a fired stage added (``add``) is an escalation person: their
task list shows the task as escalated with its original due time
(FLO-09-A4).

Self-approval follows the four-eyes setting ``approvals.four_eyes`` of the
platform (FL-16, FLO-30, KE-24, E-18; ADR 0205), as every approval of Flow
does. While it is on, and always under the security profile ``kritis``, the
person who started the run, its initiator and the person it acts as never
decide its approvals, neither as administrator nor through a deputy, and a
deputy of such a person inherits the exclusion (``FLOW-APPROVAL-SELF``).
While it is off, such a person decides like any other assignee; the vote
carries ``selbstfreigabe: true`` in the answer and so in the chain entry
``approval.decided`` and the platform audit row. No role lifts or adds to
this rule. A setting that cannot be read counts as on (fail closed). An
approval lends no rights either (RE-58): the run keeps acting as its own
identity.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import asyncpg
from jsonschema.exceptions import SchemaError

from papaia_flow_definition import closed_schema
from papaia_flow_engine.interface import (
    NOBODY_ENTERED,
    ExecutionLayer,
    InvalidTransitionError,
    RunNotFoundError,
    WaitView,
)
from papaia_flow_interpreter.calendar import Calendar, CalendarError, Calendars, is_business
from papaia_flow_services import governance
from papaia_flow_services.check_identity import CHECK_GROUP
from papaia_flow_services.four_eyes import SELF_APPROVAL_FLAG, PersonRule, person_rule
from papaia_flow_services.notifications import NotifyError

if TYPE_CHECKING:
    from papaia_flow_services.notifications import Notifications

log = logging.getLogger(__name__)

ACTOR = "flow-control/approvals"
REJECT_NAMES = ("reject", "rejected")
# The refusal of a decision on the approval of an own run while four eyes
# are on (FL-16, ADR 0205).
SELF = "FLOW-APPROVAL-SELF"
DEFAULT_ZONE = "Europe/Berlin"
# The comment of a vote (FLO-09-A1): bounded plain text, line breaks and tabs kept.
COMMENT_MAX = 1000
_COMMENT_SPACE = frozenset("\n\t")


class ApprovalError(Exception):
    def __init__(self, code: str, detail: str = "", **extra: Any) -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail
        self.extra = extra


def parameter_hash(config: Any) -> str:
    """Hash of the parameters a person sees with the task (SE-48): the
    evaluated configuration of the step, canonical JSON."""
    text = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _persons(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, str) and v]
    return []


@dataclass(frozen=True)
class Assignees:
    """Who an ``assignees`` (or ``add``, ``to``) object names, by kind."""

    persons: list[str]
    groups: list[str]
    roles: list[str]


def assignees_of(spec: Any) -> Assignees:
    """Persons, groups and roles named by an ``assignees`` object.
    ``expression`` is evaluated by the planner to one person id or a list of
    them."""
    spec = spec if isinstance(spec, Mapping) else {}
    persons = _persons(spec.get("persons")) + _persons(spec.get("expression"))
    return Assignees(
        sorted(set(persons)),
        sorted(set(_persons(spec.get("groups")))),
        sorted(set(_persons(spec.get("roles")))),
    )


def in_group(name: str, groups: Iterable[str]) -> bool:
    """An assignee group names a group of the directory: its full path
    (``/sales/clerk``) or, without a slash, the last segment of the path
    (``clerk``)."""
    for path in groups:
        if name.startswith("/"):
            if path == name:
                return True
        elif path.rsplit("/", 1)[-1] == name:
            return True
    return False


def assigned_as(
    named: Mapping[str, Any], *, person: str, groups: Iterable[str], roles: Iterable[str]
) -> str | None:
    """How ``person`` with ``groups`` and ``roles`` is an assignee of what
    ``named`` names (``persons``, ``groups``, ``roles``): ``person``,
    ``group`` or ``role``, the first that holds in this order; None when
    not. A role matches its exact name only and never a group, a group never
    a role. A task stored before roles were kept apart has no ``roles``."""
    if person and person in (named.get("persons") or ()):
        return "person"
    mine = list(groups)
    if any(in_group(g, mine) for g in named.get("groups") or ()):
        return "group"
    held = set(roles)
    if any(r in held for r in named.get("roles") or ()):
        return "role"
    return None


def named_exactly(named: Mapping[str, Any], *, person: str, groups: Iterable[str]) -> bool:
    """Whether ``named`` names this person as exactly one entry of the
    directory: the person by id, or a group of theirs by its full path. A
    group by its last segment and a role match several entries and are no
    such naming."""
    if person and person in (named.get("persons") or ()):
        return True
    mine = set(groups)
    return any(str(g).startswith("/") and g in mine for g in named.get("groups") or ())


def excluded(started_by: str, identity: Mapping[str, Any] | None) -> frozenset[str]:
    """Persons who caused a run: the person who started it, the initiator
    and, for a person run, the subject (D-06). While four eyes are on they
    never decide its approvals; while off, their decision is a
    self-approval (ADR 0205). A service account is nobody to exclude; a run started
    before runs carried an identity is known by its starter only."""
    persons = {started_by}
    if isinstance(identity, Mapping):
        if identity.get("identity_kind") == "person":
            persons.add(str(identity.get("subject") or ""))
        initiator = identity.get("initiator")
        if isinstance(initiator, Mapping):
            persons.add(str(initiator.get("sub") or ""))
    return frozenset(p for p in persons if p)


def judge_decider(  # noqa: PLR0913 - the facts of one decider
    task: Mapping[str, Any],
    *,
    person: str,
    deputy: str,
    groups: Iterable[str],
    excluded: frozenset[str],
    roles: Iterable[str] = (),
    four_eyes: bool = True,
) -> tuple[str, PersonRule]:
    """Refuse a decider of ``task``, else name how they are an assignee and
    the person rule of the decision. ``person`` holds the assignment (the
    delegator when a deputy acts), ``deputy`` is the acting person, ``groups``
    and ``roles`` those of the assignee and ``excluded`` what
    :func:`excluded` gives for the run. Both the holder of the slot and the
    acting deputy follow :func:`person_rule` with the persons who caused the
    run: refused while ``four_eyes`` is on (FL-16, E-18), a self-approval
    while it is off (ADR 0205). No role changes this."""
    kind = assigned_as(task, person=person, groups=groups, roles=roles)
    if kind is None:
        raise ApprovalError("FLOW-APPROVAL-NOT-ASSIGNED", f"task {task['id']}")
    rules = [
        person_rule(four_eyes, earlier=excluded, approver=who) for who in (person, deputy) if who
    ]
    if not all(r.allowed for r in rules):
        raise ApprovalError(SELF, "the run was started by or for this person")
    return kind, PersonRule(allowed=True, self_approval=any(r.self_approval for r in rules))


def check_decider(  # noqa: PLR0913 - the facts of one decider
    task: Mapping[str, Any],
    *,
    person: str,
    deputy: str,
    groups: Iterable[str],
    excluded: frozenset[str],
    roles: Iterable[str] = (),
    four_eyes: bool = True,
) -> str:
    """:func:`judge_decider` without the person rule: how the decider is an
    assignee."""
    kind, _ = judge_decider(
        task,
        person=person,
        deputy=deputy,
        groups=groups,
        excluded=excluded,
        roles=roles,
        four_eyes=four_eyes,
    )
    return kind


async def directory_in_use(con: asyncpg.Connection | asyncpg.Pool) -> bool:
    """Whether the installation keeps a directory of persons (the bundled
    provider or SCIM): then it, not a token, says who exists."""
    return bool(await con.fetchval("SELECT EXISTS (SELECT 1 FROM flow_directory.persons)"))


# The open tasks no active person of the directory can decide, in one query
# per round. A person counts when named, in a group of the task (full path,
# or the last segment of a name without a slash), holding a role of the task,
# or with roles not recorded (NULL, SCIM: the token decides) where the task
# names a role; the starter counts only while four eyes are off ($2; FL-16,
# ADR 0205). A task of the check group
# is reached by the check identities through their token, never through the
# directory (ADR 0176), and so is never unreachable.
_NOBODY = (
    "SELECT t.* FROM flow_api.approval_tasks t WHERE t.state = 'open'"
    " AND NOT ($1 = ANY(coalesce(t.groups, '{}'))) AND NOT EXISTS ("
    "  SELECT 1 FROM flow_directory.persons p WHERE p.active"
    "  AND ($2 OR p.person_id <> coalesce(t.started_by, '')) AND (p.person_id = ANY(t.persons)"
    "   OR EXISTS (SELECT 1 FROM flow_directory.memberships m"
    "    WHERE m.person_id = p.person_id AND (m.group_name = ANY(ARRAY("
    "      SELECT g FROM unnest(t.groups) g WHERE left(g, 1) = '/'))"
    "     OR regexp_replace(m.group_name, '^.*/', '') = ANY(ARRAY("
    "      SELECT g FROM unnest(t.groups) g WHERE left(g, 1) <> '/'))))"
    "   OR (p.roles IS NULL AND cardinality(coalesce(t.roles, '{}')) > 0)"
    "   OR p.roles && coalesce(t.roles, '{}')))"
    " ORDER BY t.id"
)


async def unreachable_tasks(
    con: asyncpg.Connection | asyncpg.Pool, *, four_eyes: bool = True
) -> list[asyncpg.Record]:
    """The open tasks that no active person of the directory can decide
    (every person of their roles and groups removed or locked later); the
    starter counts only while ``four_eyes`` is off."""
    rows: list[asyncpg.Record] = await con.fetch(_NOBODY, CHECK_GROUP, not four_eyes)
    return rows


async def responsible_for(con: asyncpg.Connection, task: Mapping[str, Any]) -> list[str]:
    """The persons responsible for the workflow of ``task``: who submitted
    the release it runs on and the deputy of the workflow (GV-18)."""
    submitter = await con.fetchval(
        "SELECT submitter FROM flow_api.releases WHERE deployment_digest = $1"
        " ORDER BY id DESC LIMIT 1",
        task["deployment_digest"],
    )
    deputy = await con.fetchval(
        "SELECT deputy FROM flow_api.workflow_deputies WHERE workflow = $1", task["workflow"]
    )
    return sorted({submitter or "", deputy or ""} - {""})


def comment_of(value: Any) -> str | None:
    """The checked comment of a vote: trimmed text of at most
    :data:`COMMENT_MAX` characters without control characters other than
    line breaks and tabs; None when empty. Optional for every outcome:
    Studio apps reject without one (FL-24); the console asks for a reason
    in the browser."""
    if value is not None and not isinstance(value, str):
        raise ApprovalError("FLOW-API-INVALID-REQUEST", "comment is text")
    text = (value or "").strip()
    if len(text) > COMMENT_MAX or any(
        not c.isprintable() and c not in _COMMENT_SPACE for c in text
    ):
        raise ApprovalError(
            "FLOW-API-INVALID-REQUEST", f"comment: at most {COMMENT_MAX} characters"
        )
    return text or None


def escalated_for(
    person: str,
    groups: Iterable[str],
    added: Iterable[Mapping[str, Any]],
    roles: Iterable[str] = (),
) -> bool:
    """True when a fired stage added ``person`` (by id, through one of
    ``groups`` or one of ``roles``): the task reached them by escalation.
    ``added`` holds the ``{"persons", "groups", "roles"}`` each fired ``add``
    named."""
    groups, roles = list(groups), list(roles)
    return any(
        assigned_as(stage, person=person, groups=groups, roles=roles) is not None for stage in added
    )


def _always_on() -> bool:
    return True


@dataclass
class Approvals:
    pool: asyncpg.Pool
    layer: ExecutionLayer
    environment: str = "dev"
    default: Calendar = field(default_factory=lambda: Calendar.default(DEFAULT_ZONE))
    # Outbox of notifications (ADR 0113); None: tasks are only listed.
    notifications: Notifications | None = None
    # The four-eyes setting flow-control follows (E-18, ADR 0205); on until
    # flow-control wires the one of the platform.
    four_eyes: Callable[[], bool] = _always_on
    # Up to when a person knew of debug, from the notices on their page (ADR
    # 0246); None: nobody is taken to have been told.
    told_for: Callable[[int, Collection[int]], Awaitable[dt.datetime | None]] | None = None
    calendars: Calendars = field(init=False)

    def __post_init__(self) -> None:
        self.calendars = Calendars(self.default)

    def four_eyes_on(self) -> bool:
        """Whether four eyes are on for the approvals of runs; on when the
        setting cannot be read (fail closed)."""
        try:
            return bool(self.four_eyes())
        except Exception:  # noqa: BLE001 - any failure to read means on
            log.warning("four-eyes setting unreadable; deciding as on")
            return True

    # -- calendars -------------------------------------------------------------------

    async def load_calendars(self) -> Calendars:
        rows = await self.pool.fetch("SELECT folder, spec FROM flow_api.calendars")
        by_folder = {}
        for row in rows:
            try:
                by_folder[row["folder"]] = Calendar.parse(row["spec"])
            except CalendarError:  # stored only after parsing; never expected
                log.warning("calendar of %s is invalid; the default applies", row["folder"])
        self.calendars = Calendars(self.default, by_folder)
        return self.calendars

    async def set_calendar(self, folder: str, spec: Any, actor: str) -> dict[str, Any]:
        try:
            calendar = Calendar.parse(spec)
        except CalendarError as exc:
            raise ApprovalError("FLOW-API-INVALID-REQUEST", str(exc)) from exc
        version = await self.pool.fetchval(
            "INSERT INTO flow_api.calendars (folder, spec, updated_by) VALUES ($1, $2, $3)"
            " ON CONFLICT (folder) DO UPDATE SET spec = $2, updated_by = $3,"
            " version = flow_api.calendars.version + 1, updated_at = clock_timestamp()"
            " RETURNING version",
            folder,
            calendar.plain(),
            actor,
        )
        await self.load_calendars()
        return {"folder": folder, "version": version, "calendar": calendar.plain()}

    # -- the loop --------------------------------------------------------------------

    async def sync(self, now: dt.datetime | None = None) -> dict[str, int]:
        now = now or dt.datetime.now(dt.UTC)
        await self.load_calendars()
        moved = {"tasks": 0, "due_set": 0, "stages": 0, "delivered": 0, "closed": 0}
        waits = await self.layer.waits("approval")
        for wait in waits:
            moved["tasks"] += await self._task(wait)
            moved["due_set"] += await self._due(wait, "due")
        for wait in await self.layer.waits("timer"):
            moved["due_set"] += await self._due(wait, "duration")
        moved["stages"] = await self._fire(now)
        moved["delivered"] = await self._deliver()
        moved["closed"] = await self._close({(w.run_id, w.position, w.since) for w in waits})
        moved["unreachable"] = await self._unreachable(now)
        if self.notifications is not None:
            moved["withdrawn"] = await self.notifications.settle()
        return moved

    async def _tell(self, con: asyncpg.Connection, task_id: int, event: str, **who: Any) -> None:
        if self.notifications is None:
            return
        task = await con.fetchrow("SELECT * FROM flow_api.approval_tasks WHERE id = $1", task_id)
        try:
            # While four eyes are off the starter may decide and is asked too.
            await self.notifications.approval(
                con, task, event, ask_starter=not self.four_eyes_on(), **who
            )
        except NotifyError as exc:
            # Refused before anything was written (too many recipients): the
            # task and its stages go on; the task list still shows the task.
            log.warning("approval task %s not announced: %s", task_id, exc.code)

    async def _closed(self, task_id: int) -> None:
        """``task.closed`` to the receivers that showed the task (ADR 0150);
        the decision is made and recorded before, never by this notice."""
        if self.notifications is None:
            return
        async with self.pool.acquire() as con, con.transaction():
            task = await con.fetchrow(
                "SELECT * FROM flow_api.approval_tasks WHERE id = $1", task_id
            )
            try:
                await self.notifications.task_closed(con, task)
            except NotifyError as exc:
                log.warning("approval task %s: closed notice not recorded: %s", task_id, exc.code)

    async def _due(self, wait: WaitView, key: str) -> int:
        config = wait.config if isinstance(wait.config, Mapping) else {}
        duration = str(config.get(key, ""))
        if wait.due_at is not None or not is_business(duration):
            return 0
        due = self.calendars.for_folder(wait.folder).due(wait.since, duration)
        return int(await self.layer.set_wait_due(wait.run_id, wait.position, due))

    async def _task(self, wait: WaitView) -> int:
        config = wait.config if isinstance(wait.config, Mapping) else {}
        named = assignees_of(config.get("assignees"))
        outcomes = [str(o) for o in config.get("outcomes", []) if isinstance(o, str)]
        if not outcomes:
            return 0
        calendar = self.calendars.for_folder(wait.folder)
        due = calendar.due(wait.since, str(config["due"])) if "due" in config else None
        async with self.pool.acquire() as con, con.transaction():
            task_id = await con.fetchval(
                "INSERT INTO flow_api.approval_tasks (run_id, position, step, workflow, folder,"
                " deployment_digest, started_by, parameter_hash, persons, groups, roles,"
                " outcomes, quorum, title, since, due_at)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15,"
                " $16)"
                " ON CONFLICT (run_id, position, since) DO NOTHING RETURNING id",
                wait.run_id,
                wait.position,
                wait.step_id,
                wait.workflow,
                wait.folder,
                wait.deployment_digest,
                wait.started_by,
                parameter_hash(config),
                named.persons,
                named.groups,
                named.roles,
                outcomes,
                int(config.get("quorum", 1)),
                str(config["title"]) if isinstance(config.get("title"), str) else None,
                wait.since,
                due,
            )
            if task_id is None:
                return 0
            # An earlier wait of the same run is over (T-26: a new task).
            await con.execute(
                "UPDATE flow_api.approval_tasks SET state = 'closed'"
                " WHERE run_id = $1 AND id <> $2 AND state = 'open'",
                wait.run_id,
                task_id,
            )
            for stage, step in enumerate(config.get("escalation") or []):
                if not isinstance(step, Mapping) or "after" not in step:
                    continue
                await con.execute(
                    "INSERT INTO flow_api.approval_stages (task_id, stage, due_at, action)"
                    " VALUES ($1, $2, $3, $4)",
                    task_id,
                    stage,
                    calendar.due(wait.since, str(step["after"])),
                    {k: step[k] for k in ("remind", "add", "then") if k in step},
                )
            await self._tell(con, task_id, "new")
        return 1

    async def _fire(self, now: dt.datetime) -> int:
        rows = await self.pool.fetch(
            "SELECT s.task_id, s.stage, s.action, t.run_id, t.outcomes"
            " FROM flow_api.approval_stages s JOIN flow_api.approval_tasks t ON t.id = s.task_id"
            " WHERE s.fired_at IS NULL AND s.due_at <= $1 AND t.state = 'open'"
            " ORDER BY s.due_at, s.task_id, s.stage",
            now,
        )
        fired = 0
        for row in rows:
            action = row["action"]
            async with self.pool.acquire() as con, con.transaction():
                taken = await con.fetchval(
                    "UPDATE flow_api.approval_stages SET fired_at = $3"
                    " WHERE task_id = $1 AND stage = $2 AND fired_at IS NULL RETURNING true",
                    row["task_id"],
                    row["stage"],
                    now,
                )
                if not taken:
                    continue
                if "remind" in action:
                    await con.execute(
                        "UPDATE flow_api.approval_tasks SET reminded_at = $2 WHERE id = $1",
                        row["task_id"],
                        now,
                    )
                    await self._tell(con, row["task_id"], "reminder", stage=row["stage"])
                if "add" in action:
                    added = assignees_of(action["add"])
                    await con.execute(
                        "UPDATE flow_api.approval_tasks SET"
                        " persons = ARRAY(SELECT DISTINCT unnest(persons || $2::text[])),"
                        " groups = ARRAY(SELECT DISTINCT unnest(groups || $3::text[])),"
                        " roles = ARRAY(SELECT DISTINCT unnest(roles || $4::text[]))"
                        " WHERE id = $1",
                        row["task_id"],
                        added.persons,
                        added.groups,
                        added.roles,
                    )
                    await self._tell(
                        con,
                        row["task_id"],
                        "added",
                        stage=row["stage"],
                        persons=added.persons,
                        groups=added.groups,
                        roles=added.roles,
                    )
                if action.get("then") == "reject":
                    reject = next((o for o in row["outcomes"] if o in REJECT_NAMES), "reject")
                    await con.execute(
                        "UPDATE flow_api.approval_tasks SET state = 'decided', decision = $2,"
                        " decided_at = $3 WHERE id = $1",
                        row["task_id"],
                        reject,
                        now,
                    )
                if action.get("then") == "cancel":
                    await con.execute(
                        "UPDATE flow_api.approval_tasks SET state = 'cancelled', decided_at = $2"
                        " WHERE id = $1",
                        row["task_id"],
                        now,
                    )
            await governance.append(
                self.pool,
                "approval.escalated",
                object_kind="approval_task",
                object_id=str(row["task_id"]),
                actor=ACTOR,
                detail={"stage": row["stage"], "action": sorted(action)},
            )
            if action.get("then") == "cancel":
                # A run that already moved on needs no cancel.
                with contextlib.suppress(InvalidTransitionError, RunNotFoundError):
                    await self.layer.cancel(
                        row["run_id"], actor=ACTOR, reason="approval escalation"
                    )
            fired += 1
        return fired

    async def _deliver(self) -> int:
        rows = await self.pool.fetch(
            "SELECT id, run_id, position, decision FROM flow_api.approval_tasks"
            " WHERE state = 'decided' AND delivered_at IS NULL ORDER BY id"
        )
        delivered = 0
        for row in rows:
            votes = await self.pool.fetch(
                "SELECT person, deputy, form FROM flow_api.approval_votes"
                " WHERE task_id = $1 AND outcome = $2 ORDER BY decided_at",
                row["id"],
                row["decision"],
            )
            output = {
                "decision": row["decision"],
                "form": votes[-1]["form"] if votes else None,
                "decided_by": [v["person"] for v in votes],
            }
            # A run that moved on (cancelled, timed out) gets nothing.
            with contextlib.suppress(InvalidTransitionError, RunNotFoundError):
                # What was entered counted with each vote.
                await self.layer.signal(
                    row["run_id"],
                    "approval",
                    output,
                    row["position"],
                    told_at=NOBODY_ENTERED,
                )
            async with self.pool.acquire() as con, con.transaction():
                await con.execute(
                    "UPDATE flow_api.approval_tasks SET delivered_at = clock_timestamp()"
                    " WHERE id = $1",
                    row["id"],
                )
                # The form is run data; it now lives in the run only.
                await con.execute(
                    "UPDATE flow_api.approval_votes SET form = NULL WHERE task_id = $1", row["id"]
                )
            delivered += 1
        return delivered

    async def _close(self, live: set[tuple[int, int, dt.datetime]]) -> int:
        rows = await self.pool.fetch(
            "SELECT id, run_id, position, since FROM flow_api.approval_tasks WHERE state = 'open'"
        )
        gone = [r["id"] for r in rows if (r["run_id"], r["position"], r["since"]) not in live]
        if gone:
            await self.pool.execute(
                "UPDATE flow_api.approval_tasks SET state = 'closed' WHERE id = ANY($1::bigint[])",
                gone,
            )
            await self.pool.execute(
                "UPDATE flow_api.approval_votes SET form = NULL WHERE task_id = ANY($1::bigint[])",
                gone,
            )
        return len(gone)

    async def _unreachable(self, now: dt.datetime) -> int:
        """Mark the open tasks no active person of the directory can decide
        and tell the persons responsible for the workflow once; clear the
        mark of a task that reaches somebody again. Without a directory
        (an external issuer) the token decides and nothing is known here."""
        if not await directory_in_use(self.pool):
            return 0
        nobody = await unreachable_tasks(self.pool, four_eyes=self.four_eyes_on())
        await self.pool.execute(
            "UPDATE flow_api.approval_tasks SET unreachable_at = NULL"
            " WHERE state = 'open' AND unreachable_at IS NOT NULL AND id <> ALL($1::bigint[])",
            [r["id"] for r in nobody],
        )
        marked = 0
        for row in nobody:
            if row["unreachable_at"] is not None:
                continue
            async with self.pool.acquire() as con, con.transaction():
                taken = await con.fetchval(
                    "UPDATE flow_api.approval_tasks SET unreachable_at = $2"
                    " WHERE id = $1 AND unreachable_at IS NULL AND state = 'open' RETURNING true",
                    row["id"],
                    now,
                )
                if not taken:
                    continue
                await governance.append(
                    con,
                    "approval.unreachable",
                    object_kind="approval_task",
                    object_id=str(row["id"]),
                    actor=ACTOR,
                    detail={"roles": len(row["roles"]), "groups": len(row["groups"])},
                )
                if self.notifications is not None:
                    try:
                        await self.notifications.unreachable(
                            con, row, await responsible_for(con, row)
                        )
                    except NotifyError as exc:
                        log.warning("approval task %s: no notice: %s", row["id"], exc.code)
            marked += 1
        return marked

    # -- decisions -------------------------------------------------------------------

    async def decide(  # noqa: PLR0913 - the facts of one decision
        self,
        task_id: int,
        *,
        outcome: str,
        parameter_hash_seen: str,
        person: str,
        groups: Iterable[str],
        deputy: str = "",
        form: Any = None,
        comment: Any = None,
        roles: Iterable[str] = (),
        shown: Collection[int] = (),
    ) -> dict[str, Any]:
        """One vote. ``person`` is the assignee (the delegator when a deputy
        acts), ``deputy`` the acting person, ``groups`` and ``roles`` those of
        the assignee, ``comment`` the optional text of the vote. A person who
        caused the run votes only while four eyes are off, and the answer
        then carries ``selbstfreigabe: true`` (ADR 0205)."""
        if not person:
            raise ApprovalError("FLOW-RELEASE-PERSON-REQUIRED", "a decision needs a person")
        note = comment_of(comment)
        run_id = await self.pool.fetchval(
            "SELECT run_id FROM flow_api.approval_tasks WHERE id = $1", task_id
        )
        if run_id is None:
            raise ApprovalError("FLOW-API-NOT-FOUND", f"task {task_id}")
        try:
            # The identity of a run never changes; read before the lock.
            identity = (await self.layer.run(run_id)).identity
        except RunNotFoundError as exc:
            raise ApprovalError("FLOW-APPROVAL-NOT-OPEN", "the run is gone") from exc
        on = self.four_eyes_on()
        async with self.pool.acquire() as con, con.transaction():
            task = await con.fetchrow(
                "SELECT * FROM flow_api.approval_tasks WHERE id = $1 FOR UPDATE", task_id
            )
            if task is None:
                raise ApprovalError("FLOW-API-NOT-FOUND", f"task {task_id}")
            if task["state"] != "open":
                raise ApprovalError("FLOW-APPROVAL-NOT-OPEN", f"task is {task['state']}")
            if parameter_hash_seen != task["parameter_hash"]:
                # T-26: what the person saw is not what would run.
                raise ApprovalError(
                    "FLOW-APPROVAL-STALE", "the parameters changed", current=task["parameter_hash"]
                )
            kind, rule = judge_decider(
                task,
                person=person,
                deputy=deputy,
                groups=groups,
                roles=roles,
                excluded=excluded(task["started_by"] or "", identity),
                four_eyes=on,
            )
            if outcome not in task["outcomes"]:
                raise ApprovalError("FLOW-API-INVALID-REQUEST", f"unknown outcome {outcome!r}")
            config = await self._config(task)
            value = self._form(config, form)
            # One vote per human (FLO-30-A3): whoever voted, in their own name
            # or as a deputy, and whose slot a deputy filled, votes no more.
            humans = sorted({person, deputy} - {""})
            twice = await con.fetchval(
                "SELECT true FROM flow_api.approval_votes WHERE task_id = $1"
                " AND (person = ANY($2::text[]) OR deputy = ANY($2::text[])) LIMIT 1",
                task_id,
                humans,
            )
            if twice:
                raise ApprovalError("FLOW-APPROVAL-ALREADY-DECIDED", f"task {task_id}")
            # Before the vote is taken: whoever had not been told of debug ends
            # the content of the run (ADR 0246).
            told_at = await self.told_for(run_id, shown) if self.told_for else None
            await self.layer.entered(run_id, told_at)
            voted = await con.fetchval(
                "INSERT INTO flow_api.approval_votes (task_id, person, deputy, outcome, form,"
                " comment, assigned_as) VALUES ($1, $2, $3, $4, $5, $6, $7)"
                " ON CONFLICT DO NOTHING RETURNING true",
                task_id,
                person,
                deputy or None,
                outcome,
                value,
                note,
                kind,
            )
            if not voted:
                raise ApprovalError("FLOW-APPROVAL-ALREADY-DECIDED", f"task {task_id}")
            release = await con.fetchrow(
                "SELECT id, risk_level FROM flow_api.releases WHERE deployment_digest = $1"
                " ORDER BY id DESC LIMIT 1",
                task["deployment_digest"],
            )
            await con.execute(
                "INSERT INTO flow_gov.approval_evidence (business_key, release_id, workflow,"
                " folder, environment, slot, decision, person, deployment_digest,"
                " parameter_hash, risk_level, deputy)"
                " VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)",
                f"run/{task['run_id']}",
                release["id"] if release else None,
                task["workflow"],
                task["folder"],
                self.environment,
                f"task:{task['step']}"[:200],
                outcome,
                person,
                task["deployment_digest"],
                task["parameter_hash"],
                release["risk_level"] if release else "none",
                deputy or None,
            )
            count = await con.fetchval(
                "SELECT count(*) FROM flow_api.approval_votes WHERE task_id = $1 AND outcome = $2",
                task_id,
                outcome,
            )
            decided = count >= task["quorum"]
            if decided:
                await con.execute(
                    "UPDATE flow_api.approval_tasks SET state = 'decided', decision = $2,"
                    " decided_at = clock_timestamp() WHERE id = $1",
                    task_id,
                    outcome,
                )
        await self._after_vote(task_id, decided=decided)
        return {
            "task": task_id,
            "outcome": outcome,
            "votes": count,
            "quorum": task["quorum"],
            "decided": decided,
            SELF_APPROVAL_FLAG: rule.self_approval,
        }

    async def _after_vote(self, task_id: int, *, decided: bool) -> None:
        if decided:
            await self._deliver()
        if self.notifications is not None:
            # The voter, and after a decision everybody, is no longer asked.
            await self.notifications.settle()
            if decided:
                await self._closed(task_id)

    async def _config(self, task: Mapping[str, Any]) -> Mapping[str, Any]:
        for wait in await self.layer.waits("approval"):
            if (wait.run_id, wait.position) == (task["run_id"], task["position"]):
                return wait.config if isinstance(wait.config, Mapping) else {}
        raise ApprovalError("FLOW-APPROVAL-NOT-OPEN", "the run no longer waits for this task")

    @staticmethod
    def _form(config: Mapping[str, Any], form: Any) -> Any:
        spec = config.get("form") if isinstance(config.get("form"), Mapping) else None
        if spec is None:
            return None
        value = form if form is not None else spec.get("initial", {})
        try:
            errors = sorted(
                closed_schema.errors(spec.get("schema", {}), value),
                key=lambda e: list(e.path),
            )
        except SchemaError as exc:
            raise ApprovalError("FLOW-API-INVALID-REQUEST", "the form schema is invalid") from exc
        if errors:
            where = "/".join(str(p) for p in errors[0].path) or "form"
            raise ApprovalError("FLOW-API-INVALID-REQUEST", f"{where}: {errors[0].message}")
        return value

    # -- reading ---------------------------------------------------------------------

    async def open_for(
        self,
        person: str,
        groups: Iterable[str],
        roles: Iterable[str] = (),
        *,
        four_eyes: bool = True,
    ) -> list[dict[str, Any]]:
        """Open tasks the person is an assignee of and has not voted on, each
        with ``escalated``: a fired stage added the person (FLO-09-A4). While
        ``four_eyes`` is on a run the person started is never theirs to
        decide (FL-16), so its task is not offered, whatever role or group
        names them; while off it is (ADR 0205)."""
        rows = await self.pool.fetch(
            "SELECT t.* FROM flow_api.approval_tasks t WHERE t.state = 'open'"
            " AND (NOT $2 OR t.started_by IS DISTINCT FROM $1)"
            " AND NOT EXISTS (SELECT 1 FROM flow_api.approval_votes v"
            "  WHERE v.task_id = t.id AND v.person = $1)"
            " ORDER BY t.since, t.id",
            person,
            four_eyes,
        )
        groups, roles = list(groups), list(roles)
        mine = [
            dict(r)
            for r in rows
            if assigned_as(r, person=person, groups=groups, roles=roles) is not None
        ]
        added = await self.added_by_stages([t["id"] for t in mine])
        for task in mine:
            task["escalated"] = escalated_for(
                person, groups, added.get(task["id"], []), roles=roles
            )
        return mine

    async def added_by_stages(self, task_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
        """Per task the assignees its fired ``add`` stages named."""
        if not task_ids:
            return {}
        rows = await self.pool.fetch(
            "SELECT task_id, action FROM flow_api.approval_stages"
            " WHERE task_id = ANY($1::bigint[]) AND fired_at IS NOT NULL AND action ? 'add'"
            " ORDER BY task_id, stage",
            task_ids,
        )
        out: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            added = assignees_of(row["action"]["add"])
            out.setdefault(row["task_id"], []).append(
                {"persons": added.persons, "groups": added.groups, "roles": added.roles}
            )
        return out

    async def decisions_of(self, run_id: int) -> list[dict[str, Any]]:
        """The votes on the approval tasks of a run, oldest first: step,
        person, deputy, outcome, comment and time (the run view, FLO-09-A1)."""
        rows = await self.pool.fetch(
            "SELECT t.step, v.person, v.deputy, v.outcome, v.comment, v.decided_at"
            " FROM flow_api.approval_votes v JOIN flow_api.approval_tasks t ON t.id = v.task_id"
            " WHERE t.run_id = $1 ORDER BY v.decided_at, t.id, v.person",
            run_id,
        )
        return [dict(r) for r in rows]
