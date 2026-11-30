"""The inventory of workflows in ``papaia.inventory/1`` (FL-36, GV-17; ADR 0164).

Pure functions: the facts of one workflow become one item of the platform
inventory, the items one document with sources and checksum. The API reads
the stores and decides the rights; nothing here sees a store or a token.

The inventory names objects, never their content: no description, no step,
no condition, no input. What an item carries:

* ``catalog_entries`` from the capability list of the newest deployment
  (``tool:<provider>/<capability>:<effect>``), one entry per provider with
  its operations and the widest effect;
* ``max_data_class`` from ``spec.data_class``; a definition that cannot be
  read counts as the highest class, never as a low one;
* ``service_accounts`` from ``run_as`` in mode ``service``: the account once
  per provider it calls (the audience of its tokens), else with the audience
  ``papaia-flow``;
* ``deputy_sub``: the deputy of the workflow (ADR 0167);
* flags: ``owner_inactive`` when the directory has the owner as not active
  (leaver, GV-19); ``deputy_missing`` when the workflow writes, sends or
  deletes and has no deputy, the owner as deputy or a deputy the directory
  does not have as active; ``class_above_role`` when no build role may
  submit the class of the workflow any more (its ceiling was lowered after
  the release); ``unused_180d`` when an active workflow has not run for 180
  days; ``confirmation_due`` when an active workflow that writes, sends or
  deletes was last approved more than 12 months ago.
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from papaia_kit import schemas_dir

from papaia_flow_definition import closed_schema
from papaia_flow_definition.schema import DATA_CLASSES
from papaia_flow_services import responsibility
from papaia_flow_services.responsibility import Ceilings

FORMAT = "papaia.inventory/1"
MODULE = "flow"
KIND = "workflow"
SELF_AUDIENCE = "papaia-flow"
TITLE_MAX = 200
UNUSED_DAYS = 180  # GV-20, OPS-24-A5
CONFIRM_DAYS = 365  # GV-20, OPS-24-A4: twelve months by default

# Widest first (contract inventory.md: delete, send, write, check, read).
EFFECTS = ("delete", "send", "write", "check", "read")
WRITING = frozenset({"write", "send", "delete"})

# Library status (FL-03) to the state of the inventory.
STATES: Mapping[str, str] = {
    "draft": "entwurf",
    "in_review": "entwurf",
    "rejected": "entwurf",
    "approved": "freigegeben",
    "active": "aktiv",
    "archived": "stillgelegt",
}

_TOOL = re.compile(r"tool:([^/:]+)/([^:]+):([a-z]+)")
_CONNECTION = re.compile(r"connection:[^:]+:([a-z]+)")
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_OPERATION = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,127}")
_SUB = re.compile(r"[\x21-\x7e]{1,255}")
_VERSION = re.compile(r"[A-Za-z0-9._+-]{1,64}")
_OBJECT_ID = re.compile(r"[A-Za-z0-9._~-]{1,128}")


class InventoryError(ValueError):
    """A document that does not meet ``papaia.inventory/1``; a defect, never input."""


@dataclass(frozen=True)
class WorkflowFacts:
    """What the stores know about one workflow, as plain values."""

    workflow: str
    status: str
    owner: str
    created_on: dt.date
    data: Mapping[str, Any] = field(default_factory=dict)
    capabilities: tuple[str, ...] = ()
    version: str = ""
    owner_active: bool | None = None
    approver: str = ""
    approved_on: dt.date | None = None
    last_used_on: dt.date | None = None
    groups: frozenset[str] = frozenset()
    persons: int = 0
    deputy: str = ""
    deputy_active: bool | None = None


def group_name(subject: str) -> str | None:
    """The group of a share as the inventory names it: the IdP path without
    the leading slash, levels joined by dots, in lower case (``/sales/team``
    is ``sales.team``). None when no such name can be formed."""
    parts = [p for p in subject.strip().lower().split("/") if p]
    name = re.sub(r"[^a-z0-9._-]", "-", ".".join(parts))[:64]
    return name if _NAME.fullmatch(name) else None


def catalog_entries(capabilities: Iterable[str]) -> list[dict[str, Any]]:
    """One entry per provider: its operations and the widest effect."""
    ops: dict[str, set[str]] = {}
    effects: dict[str, set[str]] = {}
    for cap in capabilities:
        found = _TOOL.fullmatch(str(cap))
        if not found:
            continue
        provider, operation, effect = found.groups()
        if effect not in EFFECTS or not _NAME.fullmatch(provider):
            continue
        if not _OPERATION.fullmatch(operation):
            continue
        ops.setdefault(provider, set()).add(operation)
        effects.setdefault(provider, set()).add(effect)
    return [
        {
            "catalog_id": provider,
            "operations": sorted(ops[provider]),
            "effect": next(e for e in EFFECTS if e in effects[provider]),
        }
        for provider in sorted(ops)
    ]


def writes(capabilities: Iterable[str]) -> bool:
    """Whether a tool or a connection of the workflow writes, sends or deletes."""
    for cap in capabilities:
        text = str(cap)
        found = _TOOL.fullmatch(text) or _CONNECTION.fullmatch(text)
        if found and found.groups()[-1] in WRITING:
            return True
    return False


def data_class(data: Mapping[str, Any]) -> str:
    spec = data.get("spec")
    value = spec.get("data_class") if isinstance(spec, Mapping) else None
    return value if value in DATA_CLASSES else DATA_CLASSES[-1]


def _service_account(data: Mapping[str, Any]) -> str:
    spec = data.get("spec")
    run_as = spec.get("run_as") if isinstance(spec, Mapping) else None
    if not isinstance(run_as, Mapping) or run_as.get("mode") != "service":
        return ""
    identity = run_as.get("identity")
    return identity if isinstance(identity, str) and _NAME.fullmatch(identity) else ""


def _title(facts: WorkflowFacts) -> str:
    meta = facts.data.get("metadata")
    title = meta.get("title") if isinstance(meta, Mapping) else None
    text = " ".join(title.split()) if isinstance(title, str) else ""
    return (text or facts.workflow)[:TITLE_MAX]


def _sub(value: str) -> str:
    if not _SUB.fullmatch(value):
        raise InventoryError(f"subject {value[:40]!r} is no subject identifier")
    return value


def _older(day: dt.date, today: dt.date, days: int) -> bool:
    return (today - day).days > days


def item(
    facts: WorkflowFacts, *, today: dt.date, ceilings: Ceilings | None = None
) -> dict[str, Any]:
    """The inventory item of one workflow; ``ceilings`` are the highest data
    classes of the build roles (the default ones when not given)."""
    if not _OBJECT_ID.fullmatch(facts.workflow):
        raise InventoryError(f"workflow {facts.workflow[:40]!r} is no object id")
    state = STATES.get(facts.status)
    if state is None:
        raise InventoryError(f"status {facts.status!r} is unknown")
    entries = catalog_entries(facts.capabilities)
    writing = writes(facts.capabilities)
    account = _service_account(facts.data)
    audiences = [e["catalog_id"] for e in entries] or [SELF_AUDIENCE]
    out: dict[str, Any] = {
        "id": f"{MODULE}:{KIND}:{facts.workflow}",
        "kind": KIND,
        "module": MODULE,
        "title": _title(facts),
        "version": facts.version if _VERSION.fullmatch(facts.version) else "draft",
        "state": state,
        "owner_sub": _sub(facts.owner),
        "shared_with": {
            "groups": sorted(facts.groups),
            "persons": facts.persons,
        },
        "catalog_entries": entries,
        "max_data_class": data_class(facts.data),
        "service_accounts": [{"name": account, "audience": a} for a in audiences]
        if account
        else [],
        "created_at": facts.created_on.isoformat(),
    }
    if facts.deputy:
        out["deputy_sub"] = _sub(facts.deputy)
    if facts.approver and facts.approved_on is not None:
        out["approver_sub"] = _sub(facts.approver)
        out["approved_at"] = facts.approved_on.isoformat()
        out["confirmed_at"] = facts.approved_on.isoformat()
    if facts.last_used_on is not None:
        out["last_used_at"] = facts.last_used_on.isoformat()
    flags: list[str] = []
    if facts.owner_active is False:
        flags.append("owner_inactive")
    if writing and _deputy_missing(facts):
        flags.append("deputy_missing")
    if (ceilings or Ceilings()).above_every_role(out["max_data_class"]):
        flags.append("class_above_role")
    if state == "aktiv":
        if _older(facts.last_used_on or facts.created_on, today, UNUSED_DAYS):
            flags.append("unused_180d")
        if writing and _older(facts.approved_on or facts.created_on, today, CONFIRM_DAYS):
            flags.append("confirmation_due")
    out["flags"] = flags
    return out


def _deputy_missing(facts: WorkflowFacts) -> bool:
    """No deputy, the owner as deputy or a deputy who is not active; an
    inactive owner has a flag of its own."""
    problem = responsibility.deputy_problem(facts.owner, True, facts.deputy, facts.deputy_active)
    return bool(problem)


def checksum(body: Mapping[str, Any]) -> str:
    """sha256 over the canonical JSON of the document without ``checksum``."""
    text = json.dumps(
        {k: v for k, v in body.items() if k != "checksum"},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


@functools.cache
def _schema() -> Any:
    path = schemas_dir() / "inventory.v1.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def problems(doc: Mapping[str, Any]) -> list[str]:
    """Every place where ``doc`` misses ``papaia.inventory/1``; empty when valid.
    The schema of the kit refers only inside itself."""
    return sorted(
        "/".join(str(p) for p in error.absolute_path) + ": " + error.message
        for error in closed_schema.errors(_schema(), doc)
    )


def document(items: Iterable[Mapping[str, Any]], *, today: dt.date) -> dict[str, Any]:
    """The part of Flow: items sorted by id, Flow as the one source asked,
    checked against the schema before it leaves."""
    body: dict[str, Any] = {
        "format": FORMAT,
        "generated_on": today.isoformat(),
        "sources": [{"module": MODULE, "status": "erreichbar"}],
        "items": sorted((dict(i) for i in items), key=lambda i: i["id"].encode("utf-8")),
    }
    body["checksum"] = checksum(body)
    found = problems(body)
    if found:
        raise InventoryError("; ".join(found[:5]))
    return body
