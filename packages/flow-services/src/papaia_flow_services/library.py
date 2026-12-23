"""The library of workflows and its shares (FL-03, FLO-03; ADR 0156).

Pure functions: the entry of one workflow in the library, its status, the
checked query (search over title and description, filters status, trigger
and folder) and the checked body of a share. The API reads the stores and
decides the rights; nothing here sees a store or a token.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from papaia_flow_access.model import FolderError, Share, ShareLevel, SubjectKind, folder_path
from papaia_flow_definition.errors import DefinitionError
from papaia_flow_definition.strict_yaml import load
from papaia_flow_interpreter.planner import trigger_kind

# Status labels of the library (FL-03): draft, waiting for review, reviewed
# but not active yet, active, rejected, archived.
STATUSES = ("draft", "in_review", "approved", "active", "rejected", "archived")
QUERY_FIELDS = frozenset({"q", "status", "trigger", "folder", "tag", "limit", "include_check"})
# Tags of a workflow are the labels of its definition (#63), at most this many.
TAGS_MAX = 20
TAG_MAX = 100
SHARE_FIELDS = frozenset({"workflow", "folder", "kind", "subject", "level", "until"})
SEARCH_MAX = 200
LIMIT_DEFAULT = 200
LIMIT_MAX = 500
_TRIGGER = re.compile(r"[a-z][a-z0-9_./-]{0,99}(@[0-9]{1,3})?")
# The kinds of trigger the console offers as the trigger filter: the trigger of
# the run identity (D-06), so a schedule of any provider is one choice.
TRIGGER_KINDS = ("manual", "form", "schedule", "webhook", "module", "event")
TITLE_MAX = 200


class LibraryError(ValueError):
    """A query or a share body that is refused; the text names the field."""


@dataclass(frozen=True)
class Query:
    q: str = ""
    status: str = ""
    trigger: str = ""
    folder: str = ""
    limit: int = LIMIT_DEFAULT
    # The check folder of the smoke is left out unless an administrator asks
    # for it explicitly (FLO-20-A3, ADR 0176).
    include_check: bool = False
    tag: str = ""


def _single(query: Mapping[str, str], name: str, limit: int) -> str:
    value = query.get(name, "")
    if len(value) > limit:
        raise LibraryError(f"{name} is a text of at most {limit} characters")
    return value.strip()


def parse_query(query: Mapping[str, str]) -> Query:
    unknown = sorted(set(query) - QUERY_FIELDS)
    if unknown:
        raise LibraryError(f"unknown fields {unknown}")
    status = _single(query, "status", 20)
    if status and status not in STATUSES:
        raise LibraryError(f"status is one of {list(STATUSES)}")
    trigger = _single(query, "trigger", 104)
    if trigger and not _TRIGGER.fullmatch(trigger):
        raise LibraryError("trigger is a trigger type like manual@1")
    folder = _single(query, "folder", 260)
    if folder:
        try:
            folder_path(folder)
        except FolderError as exc:
            raise LibraryError(f"folder: {exc}") from exc
    raw = _single(query, "limit", 3) or str(LIMIT_DEFAULT)
    if not raw.isdigit() or not 1 <= int(raw) <= LIMIT_MAX:
        raise LibraryError(f"limit is a number from 1 to {LIMIT_MAX}")
    include = _single(query, "include_check", 5) or "false"
    if include not in ("true", "false"):
        raise LibraryError("include_check is true or false")
    return Query(
        _single(query, "q", SEARCH_MAX),
        status,
        trigger,
        folder,
        int(raw),
        include == "true",
        _single(query, "tag", TAG_MAX),
    )


def status_of(deployment_state: str, release_state: str | None) -> str:
    """The label of a workflow from its newest deployment and its newest
    release. Archived wins; a pending decision comes before the state of the
    version that runs today."""
    if deployment_state == "retired":
        return "archived"
    if release_state == "submitted":
        return "in_review"
    if release_state == "approved":
        return "approved"
    if deployment_state == "active":
        return "active"
    if release_state == "rejected":
        return "rejected"
    return "draft"


def entry(
    dep: Mapping[str, Any],
    data: Mapping[str, Any],
    *,
    status: str,
    owner: str,
    last_run: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """One line of the library: title, status, triggers, last run, owner,
    folder. ``data`` is the parsed definition of the newest deployment."""
    meta = data.get("metadata") or {}
    spec = data.get("spec") or {}
    return {
        "workflow": dep["workflow"],
        "title": str(meta.get("title") or dep["workflow"]),
        "description": str(meta.get("description") or ""),
        # The symbol of the workflow (closed list of the schema); "flow" when none.
        "icon": str(meta.get("icon") or "flow"),
        "status": status,
        "triggers": [str(t.get("type")) for t in spec.get("triggers") or [] if t.get("type")],
        "last_run": dict(last_run) if last_run else None,
        "owner": owner,
        "folder": "/" + str(dep["folder"]),
        "tags": tags_of(meta.get("labels")),
    }


def tags_of(labels: Any) -> list[str]:
    """The tags of a workflow from the labels of its definition: a label
    without a value (or ``true``) is its key, one with a value ``key: value``."""
    if not isinstance(labels, Mapping):
        return []
    tags = [
        str(key) if value in ("", "true") else f"{key}: {value}"
        for key, value in labels.items()
        if isinstance(value, str)
    ]
    return sorted(tags, key=str.casefold)[:TAGS_MAX]


def title_of(definition: str) -> str | None:
    """The title of a workflow from its definition text, or None without one.

    One line of at most ``TITLE_MAX`` characters; the name is no title.
    """
    try:
        data = load(definition).data
    except DefinitionError:
        return None
    meta = data.get("metadata")
    title = meta.get("title") if isinstance(meta, Mapping) else None
    if not isinstance(title, str):
        return None
    shown = " ".join(title.split())[:TITLE_MAX].strip()
    return shown or None


def _trigger_hit(trigger: str, wanted: str) -> bool:
    """A trigger type matches its full type, its type without version, or
    the kind of trigger the console offers as a choice (``TRIGGER_KINDS``)."""
    return wanted in (trigger, trigger.partition("@")[0]) or (
        wanted in TRIGGER_KINDS and trigger_kind(trigger) == wanted
    )


def matches(item: Mapping[str, Any], query: Query) -> bool:
    if query.status and item["status"] != query.status:
        return False
    if query.trigger and not any(_trigger_hit(t, query.trigger) for t in item["triggers"]):
        return False
    if query.folder:
        inner, outer = folder_path(item["folder"]), folder_path(query.folder)
        if inner[: len(outer)] != outer:
            return False
    if query.tag and query.tag.casefold() not in {t.casefold() for t in item.get("tags", [])}:
        return False
    needle = query.q.casefold()
    return not needle or needle in f"{item['title']}\n{item['description']}".casefold()


def _until(value: Any, now: dt.datetime) -> dt.datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 40:  # noqa: PLR2004
        raise LibraryError("until is a point in time like 2026-12-31T23:59:59+01:00")
    try:
        until = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise LibraryError("until is a point in time like 2026-12-31T23:59:59+01:00") from exc
    if until.tzinfo is None:
        raise LibraryError("until carries a time zone")
    if until > now + dt.timedelta(days=3660):
        raise LibraryError("until lies at most ten years ahead")
    return until


def parse_share(body: Mapping[str, Any], environment: str, now: dt.datetime) -> Share:
    """The share a request asks for; unknown fields are refused."""
    unknown = sorted(set(body) - SHARE_FIELDS)
    if unknown:
        raise LibraryError(f"unknown fields {unknown}")
    texts = {}
    for name in ("workflow", "folder", "kind", "subject", "level"):
        value = body.get(name, "")
        if not isinstance(value, str):
            raise LibraryError(f"{name} must be a text")
        texts[name] = value
    try:
        kind = SubjectKind(texts["kind"])
        level = ShareLevel(texts["level"])
    except ValueError as exc:
        raise LibraryError("kind is person or group; level is run, edit or review") from exc
    try:
        return Share(
            kind,
            texts["subject"],
            level,
            environment,
            folder=texts["folder"],
            workflow=texts["workflow"],
            until=_until(body.get("until"), now),
        )
    except ValueError as exc:
        raise LibraryError(str(exc)) from exc
