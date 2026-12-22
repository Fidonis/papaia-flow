"""Personal settings and data of a person over the module API of the
personal area (contract v2, D-08; ADR 0124, ADR 0142).

A thin layer over what Flow already keeps per person; it stores nothing of
its own:

* group ``notifications``: the notification preferences (ADR 0113, ADR
  0119) as values, with a strong entity tag. ``PUT`` replaces the group only
  under ``If-Match``; flow-control checks the tag and writes under one lock
  per person. Options only narrow: channels are those the installation has
  switched on. With the preference from the core (``FLOW_PREFS_URL``, ADR
  0151) the group is left out and not written: the channel choice is made
  in My area of the platform only (FLO-38-A5).
* group ``workflows`` ("Abläufe"): the start page greeting and the default
  folder (:mod:`papaia_flow_services.person_settings`, ADR 0175); Flow's
  own route ``/me/workflow-settings`` writes the same row.
* collection ``deputies``: the delegations (SE-28, ADR 0086) in which the
  person is delegator or deputy, in the environment of the API: the one
  deputy record of the suite (N-08, ADR 0175), in force from ``from`` (a
  day, default today) up to ``until``. Naming and
  renewing a deputy widens what another person may do and needs a fresh
  sign-in (``auth_time`` at most :data:`STEP_UP_MAX_AGE_S` old); ending one
  narrows it and does not. The rules of delegation stay those of the access
  store: at most the deputy period of the installation
  (``PAPAIA_DEPUTY_MAX_DAYS``, default 90 days, ADR 0126), own rights only,
  no chain, the deputy never renews.
* ``data/summary`` and ``data/export``: what Flow holds about the caller,
  built by flow-control on every call and never stored
  (:meth:`papaia_flow_services.subject_rights.SubjectRights.self_export`);
  the summary counts it by the declared categories of :data:`CATEGORIES`
  with purpose and retention, the export needs a fresh sign-in.
* ``data/notifications/erase``: the person deletes the notifications sent
  to them (mode ``self``). flow-control deletes the deliveries and keeps the
  receipt in the governance chain, which the block protocol copies, so a
  restore deletes them again (SE-66). Every other category goes after the
  periods of the installation (mode ``none``).
* ``{group}/persons``: whom the caller may name as a deputy, found by
  display name in the person directory (ADR 0061): active persons other than
  the caller, only their id and display name with a part of the login the
  administrator gave (never a mail address, :func:`login_hint`), so a person
  who took the name of a colleague is told apart; bounded per person by a
  shared bucket of the rate limit (ADR 0117).

The person always comes from the token, never from the request: a body
field naming a person other than a deputy is refused, query parameters are
not read (except the search text), and an item of another person is not
found. Shapes and codes follow the contract of the kit
(``contract/me-contract.md``, schema ``me-contract.v2``): an error carries
the contract's code in ``code`` and Flow's own in ``module_code``, every
answer has ``Cache-Control: no-store``, every write needs an
``Idempotency-Key`` and answers an ``operation_id``, and every write leaves
one governance entry (an audit row of the platform in the stack) that names
the group and the changed keys, never values.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from papaia_kit.erasure import Kind
from starlette.responses import JSONResponse, StreamingResponse

from papaia_flow_access import delegation as deputy_rules
from papaia_flow_services import erasure_journal, governance, notifications, person_settings
from papaia_flow_services import evidence as evidence_lifecycle
from papaia_flow_services import retention as run_retention
from papaia_flow_services.access_store import AccessStoreError
from papaia_flow_services.limits import Rate, data_bucket, data_chain_bucket, search_bucket, take
from papaia_flow_services.notifications import LOCALES, Notifications
from papaia_flow_services.notify_schedule import DIGESTS
from papaia_flow_services.oidc import PERSON_ID
from papaia_flow_services.problems import CONTRACT_CODES, ApiError
from papaia_flow_services.subject_rights import REQUEST_YEARS, SubjectRequestError, SubjectRights

if TYPE_CHECKING:
    import asyncpg

    from papaia_flow_services.api import Call, FlowApi

CONTRACT = 2
# The entry of kind me in exposes (deploy/papaia-addon/papaia-app.yaml) and
# its path, the base of the module API.
EXPOSES = "flow.me"
BASE_PATH = "/api/v1/me/settings"
# The add-on's name: the core renders the declaration only under it.
MODULE = "papaia-flow"
GROUPS = ("notifications", "deputies", "workflows")
NOTIFICATION_KEYS = ("channels", "mute_info", "locale", "quiet_hours", "digest")
DEPUTY_FIELDS = ("delegate", "folder", "from", "until", "reason")
OPERATIONS_OF = {"delegator": ["end", "renew"], "deputy": ["end"]}
# A fresh sign-in for a sensitive group (concept 3.6): five minutes.
STEP_UP_MAX_AGE_S = 300
REASON_MAX = 500
DEFAULT_REASON = "personal settings"
EXPORT_FORMAT = "papaia-flow-personal-export/1"
EXPORT_NAME = "flow-personal-data.json"
# Kept by the data protection officer's request only (DS-09): they may hold
# data of other persons.
THROUGH_REQUEST = ("run_payloads", "state_entries", "governance", "approval_evidence_by_key")
# The strongest mode of the categories: the person deletes their notifications.
ERASURE = "self"
UNSTORED = frozenset({"me_data_summary", "me_data_export"})
ERASED = "person.notifications_erased"
SETTINGS_REPLACED = "me.settings_replaced"
# A page of a collection (contract: 1 to 100, 20 by default).
LIMIT_DEFAULT, LIMIT_MAX = 20, 100
# Choosing a person (contract 3.3): search text, answer size, display length
# and the bound per person, kept in this process.
QUERY_MIN, QUERY_MAX = 2, 64
PERSONS_MAX = 20
DISPLAY_MAX = 80
SEARCHES_PER_MINUTE = 30
SEARCH_WINDOW_S = 60.0
SEARCH_RATE = Rate(SEARCHES_PER_MINUTE / SEARCH_WINDOW_S, SEARCHES_PER_MINUTE)
# Summaries and exports of the own data build every category anew: ten at
# once, then one every six minutes per person, in one shared bucket.
DATA_BURST = 10
DATA_RATE = Rate(1 / 360, DATA_BURST)
# An export is chained at most once a day per person: the record that the
# person took their data, without one growing entry per download.
DATA_CHAIN_RATE = Rate(1 / 86400, 1)
# A person without a usable display name: "Person " and the start of the id.
FALLBACK_ID_CHARS = 8
# The grammar of an option value of the contract; anything else is not offered.
OPTION_VALUE = re.compile(r"[a-z0-9/][a-z0-9_./-]{0,254}")
# Flow's own entry codes and the contract's (contract 3.4).
ENTRY_CODES = {
    "unknown_field": "unknown_key",
    "invalid_type": "wrong_type",
    "not_offered": "not_an_option",
    "invalid_format": "invalid_date",
    "out_of_range": "invalid_date",
}
CHANNEL_KINDS = {"mail": ("E-Mail", "Mail"), "webhook": ("Dienst", "Service")}


@dataclass(frozen=True)
class Periods:
    """The retention settings of the installation the summary names: run
    data (GW-30 to GW-32, :mod:`~papaia_flow_services.retention`), approval
    evidence (GW-33, :mod:`~papaia_flow_services.evidence`) and the longest
    deputy period (``PAPAIA_DEPUTY_MAX_DAYS``, ADR 0126)."""

    runs: run_retention.RunRetention = field(default_factory=run_retention.RunRetention)
    evidence: evidence_lifecycle.Retention = field(default_factory=evidence_lifecycle.Retention)
    deputy_max_days: int = deputy_rules.DEFAULT_MAX_DAYS


def periods_from(env: Mapping[str, str]) -> Periods:
    """The periods in force; a value out of range stops the start as elsewhere."""
    return Periods(
        run_retention.retention_from(env),
        evidence_lifecycle.retention_from(env),
        deputy_rules.max_days_from(env),
    )


def _days(n: int, *, after: bool = False) -> tuple[str, str]:
    """``n`` days in German and English; ``after``: the German after "nach"."""
    if n == 1:
        return ("1 Tag", "1 day")
    return (f"{n} Tagen" if after else f"{n} Tage", f"{n} days")


def _years(n: int, *, after: bool = False) -> tuple[str, str]:
    if n == 1:
        return ("1 Jahr", "1 year")
    return (f"{n} Jahren" if after else f"{n} Jahre", f"{n} years")


def _runs_kept(p: Periods) -> tuple[str, str]:
    ok, other, meta = (
        _days(p.runs.succeeded_days),
        _days(p.runs.failed_days),
        _days(p.runs.metadata_days),
    )
    return (
        f"Inhalte {ok[0]} nach einem erfolgreichen Ende, {other[0]} nach jedem anderen Ende"
        f" (für manche Datenklassen kürzer); die Angaben zum Lauf {meta[0]}.",
        f"Contents for {ok[1]} after a successful end, {other[1]} after any other end"
        f" (shorter for some data classes); the details of the run for {meta[1]}.",
    )


def _decisions_kept(p: Periods) -> tuple[str, str]:
    kept, plain = _years(p.evidence.years), _years(p.evidence.plain_years, after=True)
    if p.evidence.plain_years == 0:
        return (
            f"{kept[0]} als Nachweis, mit einem Pseudonym statt Ihres Namens.",
            f"{kept[1]} as evidence, with a pseudonym instead of your name.",
        )
    return (
        f"{kept[0]} als Nachweis, nach {plain[0]} mit einem Pseudonym statt Ihres Namens.",
        f"{kept[1]} as evidence, after {plain[1]} with a pseudonym instead of your name.",
    )


def _deputies_kept(p: Periods) -> tuple[str, str]:
    most = _days(p.deputy_max_days)
    return (
        f"Bis zum Ende der Vertretung, höchstens {most[0]}; danach als Nachweis.",
        f"Until the deputy ends, at most {most[1]}; then as evidence.",
    )


def _notifications_kept(p: Periods) -> tuple[str, str]:
    meta = _days(p.runs.metadata_days)
    return (
        f"Bis Sie sie löschen, höchstens {meta[0]} nach dem Ende des Laufs.",
        f"Until you delete them, at most {meta[1]} after the run ended.",
    )


def _records_kept(_p: Periods) -> tuple[str, str]:
    log, asked = _days(governance.ACCESS_KEEP_DAYS, after=True), _years(REQUEST_YEARS)
    return (
        f"Nach {log[0]} nur noch als Zahlen ohne Personen, Anträge {asked[0]}.",
        f"After {log[1]} only as counts without persons, requests for {asked[1]}.",
    )


def _fixed(text: tuple[str, str]) -> Callable[[Periods], tuple[str, str]]:
    return lambda _p: text


@dataclass(frozen=True)
class Category:
    """A category of the declaration: how it is deleted and what the summary
    says; the retention is built from the :class:`Periods` in force."""

    erasure: str
    title: tuple[str, str]
    purpose: tuple[str, str]
    retention: Callable[[Periods], tuple[str, str]]


CATEGORIES: dict[str, Category] = {
    "runs": Category(
        "none",
        ("Gestartete Läufe", "Runs you started"),
        (
            "Damit Sie und die Fachbereiche sehen, was ein Ablauf getan hat.",
            "So you and the departments see what a workflow did.",
        ),
        _runs_kept,
    ),
    "decisions": Category(
        "none",
        ("Freigaben und Entscheidungen", "Approvals and decisions"),
        ("Als Nachweis, wer was freigegeben hat.", "As evidence of who approved what."),
        _decisions_kept,
    ),
    "deputies": Category(
        "none",
        ("Vertretungen und Übergaben", "Deputies and hand-overs"),
        (
            "Damit jemand für Sie entscheiden kann, solange Sie fort sind.",
            "So someone can decide for you while you are away.",
        ),
        _deputies_kept,
    ),
    "permissions": Category(
        "none",
        ("Berechtigungen und Benennungen", "Permissions and designations"),
        ("Damit Flow weiß, was Sie dürfen.", "So Flow knows what you may do."),
        _fixed(
            (
                "Bis sie entzogen werden, danach als Nachweis.",
                "Until they are revoked, then as evidence.",
            )
        ),
    ),
    "notifications": Category(
        "self",
        ("Benachrichtigungen an Sie", "Notifications sent to you"),
        ("Damit Abläufe Sie erreichen.", "So workflows reach you."),
        _notifications_kept,
    ),
    "settings": Category(
        "none",
        ("Ihre Einstellungen", "Your settings"),
        ("Damit Flow Ihre Wünsche kennt.", "So Flow knows your wishes."),
        _fixed(("Bis Sie sie ändern.", "Until you change them.")),
    ),
    "records": Category(
        "none",
        ("Protokolle und frühere Anträge", "Records and earlier requests"),
        (
            "Zur Sicherheit und als Nachweis bearbeiteter Anträge.",
            "For security and as evidence of handled requests.",
        ),
        _records_kept,
    ),
}
# The parts of the own export (SubjectRights.self_export) by declared category.
CATEGORY_OF = {
    "runs": "runs",
    "approval_tasks": "decisions",
    "approval_votes": "decisions",
    "approval_evidence": "decisions",
    "delegations": "deputies",
    "handovers": "deputies",
    "bindings": "permissions",
    "designations": "permissions",
    "notifications": "notifications",
    "notification_settings": "settings",
    "workflow_settings": "settings",
    "access_log": "records",
    "rate_limit": "records",
    "requests": "records",
}
GOVERNED: dict[str, tuple[str, str, Callable[[dict[str, Any]], object]]] = {}

Command = Callable[[dict[str, Any]], Awaitable[Any]]
Handler = Callable[[Any, Any], Awaitable[tuple[int, Any]]]
Errors = list[dict[str, str]]


def person_of(call: Call) -> str:
    person = call.principal.person_id
    if not person or call.principal.service:
        raise ApiError(
            "FLOW-API-FORBIDDEN", "personal settings belong to persons", contract_code="forbidden"
        )
    return person


def not_found(contract_code: str, detail: str) -> ApiError:
    return ApiError("FLOW-API-NOT-FOUND", detail, contract_code=contract_code)


def _entry(pointer: str, code: str) -> dict[str, str]:
    """An entry of ``errors``: the contract's code, Flow's own as ``module_code``."""
    contract = ENTRY_CODES.get(code, code)
    entry = {"pointer": pointer, "code": contract}
    if contract != code:
        entry["module_code"] = code
    return entry


def _tags(header: str) -> list[str]:
    return [t.strip() for t in header.split(",") if t.strip()]


def _matches(header: str, current: str) -> bool:
    """A strong tag that was read; ``*`` is not one (every write follows a read)."""
    return current in _tags(header)


def _stale(current: str) -> ApiError:
    return ApiError("FLOW-ME-SETTINGS-STALE", "changed since it was read", etag=current)


def _precondition() -> ApiError:
    return ApiError("FLOW-ME-SETTINGS-PRECONDITION-REQUIRED", "send If-Match")


def _refused(exc: AccessStoreError) -> ApiError:
    return ApiError("FLOW-API-DELEGATION-REFUSED", exc.code, contract_code="not_allowed_now")


def operation_id() -> str:
    return "op-" + secrets.token_hex(8)


def _invalid(errors: Errors) -> ApiError:
    return ApiError("FLOW-ME-SETTINGS-INVALID", "see errors", errors=[_entry(**e) for e in errors])


def _step_up(call: Call) -> None:
    """The module checks the fresh sign-in itself (concept 3.6); it never
    trusts that the area asked for one."""
    age = time.time() - call.principal.auth_time
    if call.principal.auth_time <= 0 or not 0 <= age <= STEP_UP_MAX_AGE_S:
        raise ApiError(
            "FLOW-ME-STEP-UP-REQUIRED",
            f"sign in again; at most {STEP_UP_MAX_AGE_S} s ago",
            max_age=STEP_UP_MAX_AGE_S,
            max_age_s=STEP_UP_MAX_AGE_S,
        )


def _digest(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, default=str)
    return '"' + hashlib.sha256(text.encode()).hexdigest()[:32] + '"'


# -- group notifications ----------------------------------------------------------------


async def _channel_rows(outbox: Notifications) -> list[dict[str, Any]]:
    return [
        c
        for c in await outbox.channels()
        if c["enabled"] and OPTION_VALUE.fullmatch(str(c["name"]))
    ]


async def _offered_channels(outbox: Notifications) -> list[str]:
    return [str(c["name"]) for c in await _channel_rows(outbox)]


def _channel_option(row: Mapping[str, Any]) -> dict[str, Any]:
    de, en = CHANNEL_KINDS.get(str(row["kind"]), ("Kanal", "Channel"))
    name = str(row["name"])
    return {"value": name, "title": {"de": f"{de}: {name}", "en": f"{en}: {name}"}}


async def _channel_options(outbox: Notifications) -> list[dict[str, Any]]:
    return [_channel_option(c) for c in await _channel_rows(outbox)]


def _values(prefs: Mapping[str, Any], offered: list[str]) -> dict[str, Any]:
    values = {k: prefs[k] for k in NOTIFICATION_KEYS}
    # A channel switched off since is not offered and not shown.
    values["channels"] = [c for c in prefs["channels"] if c in offered]
    return values


def check_notifications(body: Mapping[str, Any], offered: list[str]) -> Errors:
    """Every field that breaks the declaration or the runtime options, with
    a JSON pointer; an empty list when the group may be stored."""
    errors: Errors = [
        {"pointer": f"/{k}", "code": "unknown_field"} for k in body if k not in NOTIFICATION_KEYS
    ]
    channels = body.get("channels")
    if channels is not None:
        if not isinstance(channels, list):
            errors.append({"pointer": "/channels", "code": "invalid_type"})
        else:
            seen: set[str] = set()
            for i, c in enumerate(channels):
                pointer = f"/channels/{i}"
                if not isinstance(c, str):
                    errors.append({"pointer": pointer, "code": "invalid_type"})
                elif c in seen:
                    errors.append({"pointer": pointer, "code": "duplicate"})
                elif c not in offered:
                    errors.append({"pointer": pointer, "code": "not_offered"})
                if isinstance(c, str):
                    seen.add(c)
    for key in ("mute_info", "quiet_hours"):
        if key in body and not isinstance(body[key], bool):
            errors.append({"pointer": f"/{key}", "code": "invalid_type"})
    for key, allowed in (("digest", DIGESTS), ("locale", LOCALES)):
        value = body.get(key)
        if key in body and not (value is None and key == "locale") and value not in allowed:
            code = "invalid_type" if not isinstance(value, str) else "not_offered"
            errors.append({"pointer": f"/{key}", "code": code})
    return errors


async def _replaced(api: FlowApi, person: str, group: str, keys: list[str], op: str) -> None:
    """The entry of a settings write: group and changed keys, never values."""
    await governance.append(
        api.access.pool,
        SETTINGS_REPLACED,
        object_kind="me_group",
        object_id=group,
        actor=person,
        detail={"keys": keys, "operation_id": op},
    )


async def _notifications_group(api: FlowApi, person: str) -> dict[str, Any]:
    outbox = api._outbox()  # noqa: SLF001 - the mixin's outbox
    prefs, etag = await outbox.tagged_preferences(person)
    options = await _channel_options(outbox)
    return {
        "values": _values(prefs, [o["value"] for o in options]),
        "etag": etag,
        "runtime": {"options": {"channels": options}},
    }


async def _put_notifications(api: FlowApi, call: Call, person: str) -> dict[str, Any]:
    if_match = call.headers.get("if-match", "").strip()
    if not if_match:
        raise _precondition()
    outbox = api._outbox()  # noqa: SLF001 - the mixin's outbox
    before, current = await outbox.tagged_preferences(person)
    if not _matches(if_match, current):
        raise _stale(current)
    options = await _channel_options(outbox)
    offered = [o["value"] for o in options]
    # The contract replaces the whole group: every declared key is named.
    errors = [
        {"pointer": f"/{k}", "code": "required"} for k in NOTIFICATION_KEYS if k not in call.body
    ]
    errors += check_notifications(call.body, offered)
    if errors:
        raise _invalid(errors)
    args = {"person": person, "preferences": dict(call.body), "if_match": current}
    command = hashlib.sha256(json.dumps([args, str(uuid.uuid4())]).encode()).hexdigest()
    try:
        saved = dict(await api.control.send("notification_preferences", args, command))
    except ApiError as exc:
        if exc.code != "FLOW-ME-SETTINGS-STALE":
            raise
        # Changed between the check and the lock of flow-control.
        raise _stale((await outbox.tagged_preferences(person))[1]) from exc
    etag = str(saved.pop("etag"))
    values = _values(saved, offered)
    old = _values(before, offered)
    operation = operation_id()
    changed = sorted(k for k in NOTIFICATION_KEYS if old.get(k) != values.get(k))
    await _replaced(api, person, "notifications", changed, operation)
    return {
        "etag": etag,
        "values": values,
        "runtime": {"options": {"channels": options}},
        "operation_id": operation,
    }


# -- group workflows --------------------------------------------------------------------


def _folder_options(folders: list[str]) -> list[dict[str, Any]]:
    return [{"value": f, "title": {"de": f, "en": f}} for f in folders if OPTION_VALUE.fullmatch(f)]


async def _workflows_group(api: FlowApi, call: Call, person: str) -> dict[str, Any]:
    values, revision = await person_settings.read(api.access.pool, person)
    folders = await person_settings.offered_folders(api, call)
    return {
        "values": values,
        "etag": person_settings.etag_of(revision, values),
        "runtime": {"options": {"default_folder": _folder_options(folders)}},
    }


async def _put_workflows(api: FlowApi, call: Call, person: str) -> dict[str, Any]:
    if_match = call.headers.get("if-match", "").strip()
    if not if_match:
        raise _precondition()
    pool = api.access.pool
    before, revision = await person_settings.read(pool, person)
    current = person_settings.etag_of(revision, before)
    if not _matches(if_match, current):
        raise _stale(current)
    folders = await person_settings.offered_folders(api, call)
    errors = person_settings.check(call.body, folders, whole=True)
    if errors:
        raise _invalid(errors)
    try:
        values, saved = await person_settings.write(pool, person, call.body, expected=revision)
    except person_settings.StaleError as exc:
        # Changed between the check and the lock.
        latest, _ = await person_settings.read(pool, person)
        raise _stale(person_settings.etag_of(exc.revision, latest)) from exc
    operation = operation_id()
    await person_settings.replaced(pool, person, person_settings.changed(before, values), operation)
    return {
        "etag": person_settings.etag_of(saved, values),
        "values": values,
        "runtime": {"options": {"default_folder": _folder_options(folders)}},
        "operation_id": operation,
    }


# -- collection deputies --------------------------------------------------------------


async def delegable_folders(api: FlowApi, person: str) -> list[str]:
    """Folders the person may name a deputy for: their own person bindings
    in the environment and their designations (rules of ``check_new``)."""
    bindings = await api.access.person_bindings(person, api.environment.name)
    rows = await api.access.pool.fetch(
        "SELECT folder FROM flow_access.designations WHERE person = $1"
        " AND kind IN ('data_owner', 'dpo') AND revoked_at IS NULL",
        person,
    )
    return sorted({b.folder for b in bindings} | {str(r["folder"]) for r in rows})


def bounds(max_days: int) -> dict[str, Any]:
    """The contract's bound of a date: days from today, the deputy period of
    the installation (ADR 0126), so the area shows the real limit."""
    return {"until": {"max_days": max_days}}


def parse_until(
    value: Any, now: dt.datetime, max_days: int
) -> tuple[dt.datetime | None, str | None]:
    """A day (inclusive, ends at midnight UTC) or a time with zone; the end
    at most ``max_days`` ahead. Returns the end or an error code."""
    if not isinstance(value, str) or not value:
        return None, "required" if value in (None, "") else "invalid_type"
    try:
        if len(value) == len("2026-01-01"):
            day = dt.date.fromisoformat(value)
            until = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), dt.UTC)
        else:
            until = dt.datetime.fromisoformat(value)
    except ValueError:
        return None, "invalid_format"
    if until.tzinfo is None:
        return None, "invalid_format"
    if until <= now or until - now > dt.timedelta(days=max_days):
        return None, "out_of_range"
    return until, None


def parse_from(
    value: Any, now: dt.datetime, until: dt.datetime | None
) -> tuple[dt.datetime | None, str | None]:
    """The start of a deputy (ADR 0175): a day from today on (it starts at
    midnight UTC; today means now) or a time with zone, before ``until``.
    None for no start: in force from now. Returns the start or an error code."""
    if value is None:
        return None, None
    if not isinstance(value, str):
        return None, "invalid_type"
    try:
        if len(value) == len("2026-01-01"):
            day = dt.date.fromisoformat(value)
            # Today means now; a day before today is out of range below.
            start = dt.datetime.combine(day, dt.time(), dt.UTC)
            start = max(now, start) if day == now.date() else start
        else:
            start = dt.datetime.fromisoformat(value)
    except ValueError:
        return None, "invalid_format"
    if start.tzinfo is None:
        return None, "invalid_format"
    if start < now - dt.timedelta(minutes=1) or (until is not None and start >= until):
        return None, "out_of_range"
    return max(start, now), None


def check_deputy(
    body: Mapping[str, Any], folders: list[str], now: dt.datetime, max_days: int
) -> tuple[Errors, dt.datetime | None, dt.datetime | None]:
    errors: Errors = [
        {"pointer": f"/{k}", "code": "unknown_field"} for k in body if k not in DEPUTY_FIELDS
    ]
    delegate = body.get("delegate")
    if delegate in (None, ""):
        errors.append({"pointer": "/delegate", "code": "required"})
    elif not isinstance(delegate, str) or not PERSON_ID.fullmatch(delegate):
        errors.append({"pointer": "/delegate", "code": "invalid_type"})
    folder = body.get("folder")
    if folder in (None, ""):
        errors.append({"pointer": "/folder", "code": "required"})
    elif folder not in folders:
        errors.append({"pointer": "/folder", "code": "not_offered"})
    until, problem = parse_until(body.get("until"), now, max_days)
    if problem:
        errors.append({"pointer": "/until", "code": problem})
    start, wrong = parse_from(body.get("from"), now, until)
    if wrong:
        errors.append({"pointer": "/from", "code": wrong})
    reason = body.get("reason")
    if reason is not None:
        if not isinstance(reason, str):
            errors.append({"pointer": "/reason", "code": "invalid_type"})
        elif not 1 <= len(reason) <= REASON_MAX:
            errors.append({"pointer": "/reason", "code": "too_long"})
    return errors, until, start


def _day_of(until: dt.datetime) -> str:
    """The last day a delegation covers: it ends at midnight UTC after it."""
    return (until.astimezone(dt.UTC) - dt.timedelta(microseconds=1)).date().isoformat()


def _plain(text: str) -> str:
    """A display name as plain text of at most :data:`DISPLAY_MAX` characters."""
    clean = "".join(c for c in text if c.isprintable()).strip()
    return clean[:DISPLAY_MAX]


def display_of(name: str | None, person_id: str) -> str:
    """What the area shows for a person: the display name of the directory as
    plain text, never anything with "@" in it (a mail address); else
    ``Person <first 8 characters of the id>``."""
    text = " ".join(_plain(name or "").split())
    if text and "@" not in text:
        return text
    return f"Person {person_id[:FALLBACK_ID_CHARS]}"


def login_hint(user_name: str | None, person_id: str) -> str:
    """A part of what the administrator gave a person, shown next to the
    display name a person may have chosen themselves: the start and end of
    the login, or ``#`` and the start of the id when the login is a mail
    address or missing (a mail address is never shown, not even in part)."""
    login = _plain(user_name or "")
    if not login or "@" in login:
        return "#" + person_id[:FALLBACK_ID_CHARS]
    if len(login) <= 2:  # noqa: PLR2004
        return login[0] + "…"
    if len(login) < 6:  # noqa: PLR2004
        return login[0] + "…" + login[-1]
    return login[:2] + "…" + login[-2:]


def picked(name: str | None, user_name: str | None, person_id: str) -> str:
    """The display of a person in the search of a deputy: the name and the
    hint, within :data:`DISPLAY_MAX` (the name is shortened, never the hint)."""
    hint = f" ({login_hint(user_name, person_id)})"
    return display_of(name, person_id)[: DISPLAY_MAX - len(hint)].rstrip() + hint


async def _displays(api: FlowApi, persons: set[str]) -> dict[str, str]:
    rows = await api.access.pool.fetch(
        "SELECT person_id, display_name FROM flow_directory.persons"
        " WHERE person_id = ANY($1::text[])",
        sorted(persons),
    )
    return {str(r["person_id"]): display_of(r["display_name"], str(r["person_id"])) for r in rows}


def _item_etag(row: Mapping[str, Any]) -> str:
    return _digest(["item", int(row["id"]), str(row["until"]), str(row.get("ended_at"))])


def _item(row: Mapping[str, Any], person: str, displays: Mapping[str, str]) -> dict[str, Any]:
    role = "delegator" if row["delegator"] == person else "deputy"
    ended = row.get("ended_at") is not None
    delegate = str(row["delegate"])
    fields: dict[str, Any] = {
        "delegate": {
            "id": delegate,
            "display": displays.get(delegate) or display_of(None, delegate),
        },
        "folder": row["folder"],
        "from": row["valid_from"].astimezone(dt.UTC).date().isoformat(),
        "until": _day_of(row["until"]),
    }
    if row.get("reason"):
        fields["reason"] = row["reason"]
    return {
        "id": str(row["id"]),
        "etag": _item_etag(row),
        "state": "ended" if ended else "active",
        "fields": fields,
        "operations": [] if ended else OPERATIONS_OF[role],
    }


async def _one(api: FlowApi, row: Mapping[str, Any], person: str) -> dict[str, Any]:
    return _item(row, person, await _displays(api, {str(row["delegate"])}))


async def _items(api: FlowApi, person: str) -> list[dict[str, Any]]:
    env = api.environment.name
    rows = [r for r in await api.access.delegations_of(person) if r["environment"] == env]
    rows.sort(key=lambda r: int(str(r["id"])))
    displays = await _displays(api, {str(r["delegate"]) for r in rows})
    return [_item(r, person, displays) for r in rows]


def _malformed(detail: str) -> ApiError:
    return ApiError("FLOW-API-INVALID-REQUEST", detail, contract_code="malformed_request")


def page_of(items: list[dict[str, Any]], query: Mapping[str, str]) -> dict[str, Any]:
    """One page of ``items`` (sorted by id) after ``page_token`` (the last id
    of the page before), at most ``limit``, matching ``q`` in the texts."""
    raw = query.get("limit")
    if raw is None:
        limit = LIMIT_DEFAULT
    elif raw.isdigit() and 1 <= int(raw) <= LIMIT_MAX:
        limit = int(raw)
    else:
        raise _malformed(f"limit is 1 to {LIMIT_MAX}")
    token = query.get("page_token")
    if token is not None and not (token.isdigit() and len(token) <= 18):  # noqa: PLR2004
        raise _malformed("page_token of a page before")
    text = query.get("q")
    if text is not None and not QUERY_MIN <= len(text.strip()) <= QUERY_MAX:
        raise _malformed(f"q needs {QUERY_MIN} to {QUERY_MAX} characters")
    found = [i for i in items if token is None or int(i["id"]) > int(token)]
    if text is not None:
        needle = text.strip().casefold()
        found = [i for i in found if needle in _searchable(i)]
    page = found[:limit]
    more = len(found) > limit
    return {"items": page, "next_page_token": page[-1]["id"] if more else None}


def _searchable(item: Mapping[str, Any]) -> str:
    fields = item["fields"]
    parts = [fields["delegate"]["display"], fields["folder"], fields.get("reason") or ""]
    return " ".join(str(p) for p in parts).casefold()


def _collection_etag(items: list[dict[str, Any]]) -> str:
    return _digest([[i["id"], i["etag"]] for i in items])


async def _deputies_group(api: FlowApi, person: str) -> dict[str, Any]:
    items = await _items(api, person)
    folders = await delegable_folders(api, person)
    return {
        "etag": _collection_etag(items),
        "count": len(items),
        "runtime": {
            "options": {
                "folder": [
                    {"value": f, "title": {"de": f, "en": f}}
                    for f in folders
                    if OPTION_VALUE.fullmatch(f)
                ]
            },
            "bounds": bounds(api.access.deputy_max_days),
        },
    }


def _collection(group: str) -> None:
    if group not in GROUPS:
        raise not_found("unknown_group", f"group {group}")
    if group != "deputies":
        raise not_found("unknown_group", f"group {group} has no items")


async def _own_item(api: FlowApi, call: Call, person: str) -> dict[str, Any]:
    """The delegation of the path, if the caller is its delegator or deputy
    in this environment; otherwise it is not found (never confirmed)."""
    try:
        item = int(call.params["item"])
    except ValueError as exc:
        raise not_found("unknown_item", "item") from exc
    found = await api.access.delegation(item)
    if (
        found is None
        or person not in {found["delegator"], found["delegate"]}
        or found["environment"] != api.environment.name
        or found["ended_at"] is not None
    ):
        raise not_found("unknown_item", f"item {item}")
    return found


async def eligible(api: FlowApi, person: str, delegate: str) -> bool:
    """Whether ``person`` may name ``delegate``: an active person of the
    directory who is not locked and not the person themselves."""
    if delegate == person:
        return False
    found = await api.access.pool.fetchval(
        "SELECT 1 FROM flow_directory.persons WHERE person_id = $1 AND active"
        " AND locked_at IS NULL",
        delegate,
    )
    return bool(found)


# -- handlers ---------------------------------------------------------------------------


async def get_my_settings(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    return 200, {
        "contract": CONTRACT,
        "module": MODULE,
        "groups": {
            # With the preference from the core the channel choice is set in
            # My area of the platform: the group is left out (FLO-38-A5).
            **(
                {}
                if api._outbox().core_decides  # noqa: SLF001 - the mixin's outbox
                else {"notifications": await _notifications_group(api, person)}
            ),
            "deputies": await _deputies_group(api, person),
            "workflows": await _workflows_group(api, call, person),
        },
    }


async def set_my_settings_group(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    group = call.params["group"]
    if group not in GROUPS:
        raise not_found("unknown_group", f"group {group}")
    if group == "deputies":
        raise ApiError("FLOW-ME-SETTINGS-COLLECTION", "change a deputy through its items")
    if group == "workflows":
        return 200, await _put_workflows(api, call, person)
    if api._outbox().core_decides:  # noqa: SLF001 - the mixin's outbox
        raise not_found("unknown_group", "group notifications: set in My area of the platform")
    return 200, await _put_notifications(api, call, person)


async def list_my_setting_items(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    _collection(call.params["group"])
    items = await _items(api, person)
    return 200, {"etag": _collection_etag(items), **page_of(items, call.query)}


async def create_my_setting_item(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    _collection(call.params["group"])
    _step_up(call)
    now = dt.datetime.now(dt.UTC)
    errors, until, start = check_deputy(
        call.body, await delegable_folders(api, person), now, api.access.deputy_max_days
    )
    delegate = call.body.get("delegate")
    named = not any(e["pointer"] == "/delegate" for e in errors)
    if isinstance(delegate, str) and named and not await eligible(api, person, delegate):
        errors.append({"pointer": "/delegate", "code": "unknown_person"})
    if errors or until is None:
        raise _invalid(errors)
    try:
        made = await api.access.create_delegation(
            actor=call.guard.principal,
            delegator=person,
            delegate=str(delegate),
            folder=str(call.body["folder"]),
            environment=api.environment.name,
            until=until,
            reason=str(call.body.get("reason") or DEFAULT_REASON),
            valid_from=start,
        )
    except AccessStoreError as exc:
        raise _refused(exc) from exc
    row = await api.access.delegation(made)
    assert row is not None  # noqa: S101 - written just now
    return 201, {"operation_id": operation_id(), "item": await _one(api, row, person)}


async def _changed(api: FlowApi, item: int, exc: AccessStoreError) -> ApiError:
    """412 with the tag of today when the store found the item changed;
    else the refusal of the store."""
    if exc.code != "stale":
        return _refused(exc)
    row = await api.access.delegation(item)
    return _stale(_item_etag(row) if row is not None else "")


async def change_my_setting_item(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    _collection(call.params["group"])
    operation = call.params["operation"]
    if operation not in OPERATIONS_OF["delegator"]:
        raise not_found("unknown_operation", f"operation {operation}")
    found = await _own_item(api, call, person)
    if_match = call.headers.get("if-match", "").strip()
    if not if_match:
        raise _precondition()
    current = _item_etag(found)
    if not _matches(if_match, current):
        raise _stale(current)
    item = int(found["id"])

    def unchanged(row: Mapping[str, Any]) -> bool:
        # Checked again under the lock of the store: of two changes under one
        # tag the second gets 412, never a second effect.
        return _matches(if_match, _item_etag(row))

    if operation == "end":
        try:
            await api.access.end_delegation(item, actor=person, check=unchanged)
        except AccessStoreError as exc:
            raise await _changed(api, item, exc) from exc
        ended = await api.access.delegation(item)
        assert ended is not None  # noqa: S101 - ended, not removed
        return 200, {"operation_id": operation_id(), "item": await _one(api, ended, person)}
    _step_up(call)
    unknown = [{"pointer": f"/{k}", "code": "unknown_field"} for k in call.body if k != "until"]
    until, problem = parse_until(
        call.body.get("until"), dt.datetime.now(dt.UTC), api.access.deputy_max_days
    )
    if unknown or problem or until is None:
        raise _invalid(unknown + ([{"pointer": "/until", "code": problem}] if problem else []))
    try:
        new_id = await api.access.renew_delegation(
            item, actor=call.guard.principal, until=until, check=unchanged
        )
    except AccessStoreError as exc:
        raise await _changed(api, item, exc) from exc
    row = await api.access.delegation(new_id)
    assert row is not None  # noqa: S101 - written just now
    # The renewal is a new item; the renewed one is ended (ADR 0086).
    return 201, {"operation_id": operation_id(), "item": await _one(api, row, person)}


async def search_my_setting_persons(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    _collection(call.params["group"])
    text = str(call.query.get("q") or "").strip()
    if not QUERY_MIN <= len(text) <= QUERY_MAX:
        raise _malformed(f"q needs {QUERY_MIN} to {QUERY_MAX} characters")
    await _charge(
        api, search_bucket(person), SEARCH_RATE, f"at most {SEARCHES_PER_MINUTE} searches a minute"
    )
    pattern = "%" + text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = await api.access.pool.fetch(
        "SELECT person_id, user_name, display_name FROM flow_directory.persons WHERE active"
        " AND locked_at IS NULL AND person_id <> $1 AND strpos(display_name, '@') = 0"
        " AND lower(display_name) LIKE $2 ORDER BY display_name, person_id LIMIT $3",
        person,
        pattern,
        PERSONS_MAX,
    )
    persons = [
        {
            "id": str(r["person_id"]),
            "display": picked(r["display_name"], r["user_name"], str(r["person_id"])),
        }
        for r in rows
    ]
    return 200, {"persons": persons}


# Refusals before a handler runs (no token, a body that is no JSON object, the
# idempotency key) carry the contract's code on the routes of the contract
# only; the other routes answer as before. A reused or running key is a
# conflict of the contract (409).
EARLY_CODES: dict[str, tuple[str, int | None]] = {
    "FLOW-API-UNAUTHENTICATED": ("unauthorized", None),
    "FLOW-API-FORBIDDEN": ("forbidden", None),
    "FLOW-API-INVALID-REQUEST": ("malformed_request", None),
    "FLOW-API-BODY-TOO-LARGE": ("malformed_request", None),
    "FLOW-API-IDEMPOTENCY-KEY-REQUIRED": ("malformed_request", None),
    "FLOW-API-IDEMPOTENCY-KEY-REUSED": ("conflict", 409),
    "FLOW-API-IDEMPOTENCY-IN-PROGRESS": ("conflict", 409),
    "FLOW-API-RATE-LIMITED": ("rate_limited", None),
}
# The delegations beside the settings (ADR 0137, ADR 0139) answer in the same shapes.
CONTRACT_PATHS = ("/me/settings", "/me/data/", "/me/delegations")
# The status of each code of the contract; not_allowed_now is 405 for a PUT on
# a collection and 409 otherwise.
CODE_STATUS = {
    "malformed_request": 400,
    "unauthorized": 401,
    "forbidden": 403,
    "step_up_required": 403,
    "unknown_group": 404,
    "unknown_item": 404,
    "unknown_operation": 404,
    "conflict": 409,
    "undo_expired": 409,
    "stale": 412,
    "invalid": 422,
    "precondition_required": 428,
    "rate_limited": 429,
    "maintenance": 503,
}
CODE_OF_STATUS = {
    400: "malformed_request",
    401: "unauthorized",
    403: "forbidden",
    404: "unknown_item",
    409: "conflict",
    412: "stale",
    413: "malformed_request",
    422: "invalid",
    428: "precondition_required",
    429: "rate_limited",
    503: "maintenance",
}
NOT_ALLOWED_ON_COLLECTION = 405
_MODULE_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_CORRELATION = re.compile(r"[A-Za-z0-9-]{1,64}")
# Plain text of the contract: no control or direction characters, no markup, no link.
_PLAIN = re.compile(r"[^\x00-\x1f\x7f<>\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]{1,300}")
_LINK = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://|[Ww]{3}\.|javascript:|\]\(", re.IGNORECASE)
DETAIL_MAX = 300


def of_contract(path: str) -> bool:
    """True for the operations of the contract (``path`` as in ``Op.path``)."""
    settings, data, delegations = CONTRACT_PATHS
    return path in (settings, delegations) or path.startswith(
        (settings + "/", data, delegations + "/")
    )


def contract_error(path: str, error: ApiError) -> ApiError:
    """``error`` with the contract's code when ``path`` is a route of the contract."""
    early = EARLY_CODES.get(error.code)
    if early is None or not of_contract(path) or "contract_code" in error.extra:
        return error
    code, status = early
    error.extra = {**error.extra, "contract_code": code}
    if status is not None:
        error.status = status
    return error


def _entries(errors: Any) -> list[dict[str, str]]:
    """Field errors with pointer, code and Flow's code only."""
    keep = ("pointer", "code", "module_code")
    return [{k: e[k] for k in keep if k in e} for e in errors if isinstance(e, Mapping)][:64]


def contract_problem(error: ApiError, correlation_id: str = "") -> tuple[int, dict[str, Any]]:
    """Status and body of ``error`` in the error shape of the contract
    (``$defs/error``): the contract's code, Flow's own as ``module_code``."""
    extra = error.extra
    code = str(
        extra.get("contract_code")
        or CONTRACT_CODES.get(error.code)
        or EARLY_CODES.get(error.code, ("",))[0]
        or CODE_OF_STATUS.get(error.status, "malformed_request")
    )
    if code == "not_allowed_now":
        status = NOT_ALLOWED_ON_COLLECTION if error.status == NOT_ALLOWED_ON_COLLECTION else 409
    else:
        status = CODE_STATUS.get(code, 400)
    body: dict[str, Any] = {"status": status, "code": code}
    if _MODULE_CODE.fullmatch(error.code):
        body["module_code"] = error.code
    detail = error.detail[:DETAIL_MAX]
    if detail and _PLAIN.fullmatch(detail) and not _LINK.search(detail):
        body["detail"] = detail
    if _CORRELATION.fullmatch(correlation_id):
        body["correlation_id"] = correlation_id
    if isinstance(extra.get("etag"), str) and extra["etag"]:
        body["etag"] = extra["etag"]
    if isinstance(extra.get("max_age"), int):
        body["max_age"] = extra["max_age"]
    if extra.get("errors"):
        body["errors"] = _entries(extra["errors"])
    return status, body


def contract_error_response(error: ApiError, correlation_id: str = "") -> JSONResponse:
    """The answer of a refusal on a route of the contract, never cached."""
    status, body = contract_problem(error, correlation_id)
    headers = {"Cache-Control": "no-store"}
    if status == 401:  # noqa: PLR2004
        headers["WWW-Authenticate"] = "Bearer"
    if "retry_after" in error.extra:
        headers["Retry-After"] = str(error.extra["retry_after"])
    return JSONResponse(
        body, status_code=status, media_type="application/problem+json", headers=headers
    )


def contract_headers(answer: Any) -> dict[str, str]:
    """Headers of every answer of the contract: never cached, and the entity
    tag of a group or collection the answer carries."""
    headers = {"Cache-Control": "no-store"}
    if isinstance(answer, Mapping) and isinstance(answer.get("etag"), str):
        headers["ETag"] = answer["etag"]
    return headers


def location(name: str, params: Mapping[str, str], status: int, answer: Any) -> str | None:
    """``Location`` of an item the answer created (contract v2); rebuilt from the
    answer, so a replay of the idempotency key carries it too."""
    if name not in {"create_my_setting_item", "change_my_setting_item"} or status != 201:  # noqa: PLR2004
        return None
    item = answer.get("item") if isinstance(answer, Mapping) else None
    if not isinstance(item, Mapping) or not isinstance(item.get("id"), str):
        return None
    return f"{BASE_PATH}/{params['group']}/items/{item['id']}"


async def _charge(api: FlowApi, bucket: str, rate: Rate, detail: str) -> None:
    """One token of a shared bucket per person in the database (ADR 0117):
    every flow-api instance charges the same one."""
    wait = await take(api.access.pool, bucket, rate)
    if wait > 0:
        raise ApiError(
            "FLOW-API-RATE-LIMITED",
            detail,
            retry_after=max(1, math.ceil(wait)),
            contract_code="rate_limited",
        )


async def _charge_data(api: FlowApi, person: str) -> None:
    await _charge(api, data_bucket(person), DATA_RATE, "own data: at most ten at once")


async def my_data_summary(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    await _charge_data(api, person)
    answer = await api.control.send(
        "me_data_summary", {"person": person, "actor": person}, secrets.token_hex(32)
    )
    return 200, answer


async def erase_my_notifications(api: FlowApi, call: Call) -> tuple[int, Any]:
    """The person deletes the notifications sent to them (mode self): a fresh
    sign-in, an empty body, one receipt that a repeat of the key answers again."""
    person = person_of(call)
    _step_up(call)
    if call.body:
        raise _malformed("the deletion of a category takes no fields")
    await _charge_data(api, person)
    args = {
        "person": person,
        "receipt_id": "rcpt-" + secrets.token_hex(8),
        "operation_id": operation_id(),
    }
    return 200, await api.control.send("me_data_erase", args, call.command)


async def my_data_export(api: FlowApi, call: Call) -> tuple[int, Any]:
    person = person_of(call)
    # It carries content of the class personal: a fresh sign-in (contract v2).
    _step_up(call)
    await _charge_data(api, person)
    data = await api.control.send(
        "me_data_export", {"person": person, "actor": person}, secrets.token_hex(32)
    )
    head = {
        "format": EXPORT_FORMAT,
        "module": MODULE,
        "person_id": person,
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "through_request": list(THROUGH_REQUEST),
    }

    async def parts() -> AsyncIterator[bytes]:
        # One category at a time: the answer is never held as one text.
        yield b"{"
        for i, (key, value) in enumerate([*head.items(), *dict(data).items()]):
            yield (("," if i else "") + json.dumps(key) + ":" + json.dumps(value)).encode()
        yield b"}"

    return 200, StreamingResponse(
        parts(),
        media_type="application/json",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{EXPORT_NAME}"',
        },
    )


# -- flow-control -----------------------------------------------------------------------


def _pair(text: tuple[str, str]) -> dict[str, str]:
    return {"de": text[0], "en": text[1]}


def summary_of(
    data: Mapping[str, Any], limit: int, periods: Periods | None = None
) -> dict[str, Any]:
    """Counts by declared category with purpose and retention, never content;
    the retention names the ``periods`` in force. A part of the export no
    category names counts under ``records``."""
    periods = periods or Periods()
    counts = dict.fromkeys(CATEGORIES, 0)
    truncated = dict.fromkeys(CATEGORIES, False)
    for key, value in data.items():
        category = CATEGORY_OF.get(key, "records")
        if isinstance(value, list):
            counts[category] += len(value)
            truncated[category] = truncated[category] or len(value) >= limit
        elif isinstance(value, Mapping) and value:
            counts[category] += 1
    return {
        "contract": CONTRACT,
        "categories": [
            {
                "id": cid,
                "title": _pair(c.title),
                "count": counts[cid],
                "truncated": truncated[cid],
                "data_class": "personal",
                "purpose": _pair(c.purpose),
                "retention": _pair(c.retention(periods)),
            }
            for cid, c in CATEGORIES.items()
        ],
    }


def commands(
    subjects: Callable[[], SubjectRights], pool: asyncpg.Pool, periods: Periods | None = None
) -> dict[str, Command]:
    """The commands of flow-control; ``subjects`` gives the data-subject
    service of the installation (it needs the pseudonym key), ``pool`` the
    database of flow-control (the deletion needs no pseudonym), ``periods``
    the retention settings the summary names."""
    from papaia_flow_services.subject_rights import LIST_MAX  # noqa: PLC0415

    async def own(person: str) -> dict[str, Any]:
        try:
            return await subjects().self_export(person)
        except SubjectRequestError as exc:
            raise ApiError(exc.code, exc.detail) from exc

    async def export(args: dict[str, Any]) -> Any:
        person = str(args["person"])
        data = await own(person)
        # A read, chained after it was built and at most once a day per
        # person (the bucket of the day decides, no read of the chain).
        pool = subjects().pool
        if await take(pool, data_chain_bucket(person), DATA_CHAIN_RATE) == 0:
            await governance.append(
                pool,
                "person.data_exported",
                object_kind="person",
                object_id=person,
                actor=person,
                detail={"phase": "done", "once_per": "day"},
            )
        return data

    async def summary(args: dict[str, Any]) -> Any:
        return summary_of(await own(str(args["person"])), LIST_MAX, periods)

    async def erase(args: dict[str, Any]) -> Any:
        person = str(args["person"])
        receipt = {"receipt_id": str(args["receipt_id"]), "operation_id": str(args["operation_id"])}
        async with pool.acquire() as con, con.transaction():
            await erasure_journal.record(
                con,
                Kind.ERASE_SUBJECT,
                object_ref=erasure_journal.NOTIFICATIONS,
                sub=person,
                reason="user_request",
            )
            deleted = await notifications.erase_deliveries(con, person)
            # The receipt with the deletion journal: the block protocol copies
            # the entry and a restore deletes the deliveries again (SE-66).
            await governance.append(
                con,
                ERASED,
                object_kind="person",
                object_id=person,
                actor=person,
                detail={**receipt, "deleted": deleted},
            )
        return {**receipt, "mode": "self", "state": "done", "deleted": deleted}

    return {"me_data_export": export, "me_data_summary": summary, "me_data_erase": erase}


_TEXT = {"type": "string"}
_PERSONAL = "the caller only; the person comes from the token (ADR 0124)"
OPERATIONS: tuple[dict[str, Any], ...] = (
    {
        "method": "GET",
        "path": "/me/settings",
        "name": "get_my_settings",
        "resource": "tasks",
        "summary": "Personal settings by group with values, entity tag and runtime options;"
        " " + _PERSONAL,
        "no_store": True,
    },
    {
        "method": "PUT",
        "path": "/me/settings/{group}",
        "name": "set_my_settings_group",
        "resource": "tasks",
        "summary": "Replace one group of the caller's settings under If-Match (412 when"
        " changed since, 422 with a pointer per field); answers an operation id",
        "writes": True,
        "body": {"type": "object"},
    },
    {
        "method": "GET",
        "path": "/me/settings/{group}/items",
        "name": "list_my_setting_items",
        "resource": "tasks",
        "summary": "Items of a collection of the caller (deputies: as delegator or deputy),"
        " a page of at most 100 after page_token, found by q",
        "query": ("page_token", "limit", "q"),
        "no_store": True,
    },
    {
        "method": "POST",
        "path": "/me/settings/{group}/items",
        "name": "create_my_setting_item",
        "resource": "tasks",
        "summary": "Name a deputy of the caller (at most PAPAIA_DEPUTY_MAX_DAYS, default 90"
        " days, own folders); needs a fresh"
        " sign-in",
        "writes": True,
        "body": {
            "type": "object",
            "required": ["delegate", "folder", "until"],
            "properties": {
                "delegate": _TEXT,
                "folder": _TEXT,
                "from": {"type": "string", "description": "start: a day from today on"},
                "until": {"type": "string", "description": "a day or an ISO 8601 time"},
                "reason": {"type": "string", "maxLength": REASON_MAX},
            },
        },
        "status": 201,
    },
    {
        "method": "POST",
        "path": "/me/settings/{group}/items/{item}/{operation}",
        "name": "change_my_setting_item",
        "resource": "tasks",
        "summary": "End (delegator or deputy) or renew (delegator, fresh sign-in) an item of"
        " the caller",
        "writes": True,
        "body": {"type": "object", "properties": {"until": _TEXT}},
    },
    {
        "method": "GET",
        "path": "/me/settings/{group}/persons",
        "name": "search_my_setting_persons",
        "resource": "tasks",
        "summary": "Persons the caller may name in a group (deputies: active persons of the"
        " directory but the caller), found by name; at most 20, only id and display name",
        "query": ("q",),
        "no_store": True,
    },
    {
        "method": "GET",
        "path": "/me/data/summary",
        "name": "my_data_summary",
        "resource": "compliance",
        "summary": "Categories and counts of what Flow holds about the caller, no content",
        "no_store": True,
    },
    {
        "method": "GET",
        "path": "/me/data/export",
        "name": "my_data_export",
        "resource": "compliance",
        "summary": "What Flow holds about the caller, machine-readable and streamed; built on"
        " every call, never stored; needs a fresh sign-in",
        "no_store": True,
    },
    {
        "method": "POST",
        "path": "/me/data/notifications/erase",
        "name": "erase_my_notifications",
        "resource": "compliance",
        "summary": "Delete the notifications sent to the caller with a receipt kept in the"
        " deletion journal; needs a fresh sign-in",
        "writes": True,
        "body": {"type": "object", "additionalProperties": False},
        "no_store": True,
    },
)

HANDLERS: dict[str, Handler] = {
    "get_my_settings": get_my_settings,
    "set_my_settings_group": set_my_settings_group,
    "list_my_setting_items": list_my_setting_items,
    "create_my_setting_item": create_my_setting_item,
    "change_my_setting_item": change_my_setting_item,
    "search_my_setting_persons": search_my_setting_persons,
    "my_data_summary": my_data_summary,
    "my_data_export": my_data_export,
    "erase_my_notifications": erase_my_notifications,
}
