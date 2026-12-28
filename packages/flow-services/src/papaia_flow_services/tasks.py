"""The shared task item of the suite and the tasks of one person (review panel
item 8, decision C6; ``docs/m3/task-item.md``).

A task item says that something waits for the person and where to decide
it. It is the same format for every module, so the shared inbox of papaia
Studio can list Flow items next to its own. An item never carries run data,
form content or a way to decide: the decision is made in Flow, after a fresh
sign-in, with the context shown there (no one-click approval).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

FORMAT = "papaia.task-item/1"
SOURCE = "flow"
KINDS = ("run_approval", "run_form", "run_review", "run_reauth", "release_slot", "studio_app")
# A step served by a Studio app opens there (FL-24): target ``task`` of
# Studio with the id ``flow:task:<id>`` (oberflaeche 2.5).
STUDIO_MODULE = "studio"
STUDIO_TARGET = "task"
# Seconds since the last sign-in that Flow asks the console to enforce
# before a decision (OIDC max_age); the item only states it.
FRESH_SIGN_IN_S = 300

SLOT_LABEL = {
    "reviewer": ("Prüfung", "review"),
    "data_owner": ("Datenverantwortung", "data owner"),
    "dpo": ("Datenschutz", "data protection"),
    "works_council": ("Betriebsrat", "works council"),
    "service_account": ("Dienstkonto", "service account"),
    # ADR 0218: the entries the approval rules name for the level.
    "entry:1": ("Freigabe 1", "approval 1"),
    "entry:2": ("Freigabe 2", "approval 2"),
}


@dataclass(frozen=True)
class TaskItem:
    id: str
    kind: str
    title: Mapping[str, str]
    subject: str
    folder: str
    href: str
    created_at: str | None = None
    due_at: str | None = None
    risk_level: str | None = None
    ref: Mapping[str, Any] = field(default_factory=dict)
    app_ref: str | None = None

    def as_dict(self) -> dict[str, Any]:
        opens: dict[str, Any] = {}
        if self.app_ref is not None:
            task = self.ref.get("task")
            opens = {
                "open_in": {
                    "module": STUDIO_MODULE,
                    "target": STUDIO_TARGET,
                    "id": f"flow:task:{task}",
                },
                "app_ref": self.app_ref,
            }
        return opens | {
            "format": FORMAT,
            "id": self.id,
            "source": SOURCE,
            "kind": self.kind,
            "title": dict(self.title),
            "subject": self.subject,
            "folder": self.folder,
            "href": self.href,
            "created_at": self.created_at,
            "due_at": self.due_at,
            "risk_level": self.risk_level,
            "ref": dict(self.ref),
            "decide": {"where": SOURCE, "max_age_s": FRESH_SIGN_IN_S, "one_click": False},
        }


def _iso(value: Any) -> str | None:
    if isinstance(value, dt.datetime):
        return value.isoformat()
    return str(value) if value else None


def run_item(run: Any, kind: str) -> TaskItem:
    """``run`` is a run summary (``run_id``, ``workflow``, ``folder``, ``started_at``)."""
    w = run.workflow
    titles = {
        "run_approval": (f"Freigabe im Ablauf „{w}“", f"Approval in workflow “{w}”"),
        "run_review": (f"Lauf von „{w}“ prüfen", f"Review the run of “{w}”"),
        "run_reauth": (
            f"Neu anmelden, damit „{w}“ weiterläuft",
            f"Sign in again so that “{w}” continues",
        ),
    }
    de, en = titles[kind]
    return TaskItem(
        id=f"flow:run:{run.run_id}:{kind}",
        kind=kind,
        title={"de": de, "en": en},
        subject=w,
        folder=run.folder,
        href=f"/tasks/runs/{run.run_id}",
        created_at=_iso(run.started_at),
        ref={"run_id": run.run_id},
    )


def approval_item(
    task: Mapping[str, Any],
    *,
    form: bool = False,
    app_ref: str | None = None,
    escalated: bool = False,
    deputy_for: str | None = None,
) -> TaskItem:
    """An approval task of a run (ADR 0077); with ``deputy_for`` the task of
    that assignee, listed to their deputy (ADR 0175); with ``form`` a form step the
    assignee fills in (FL-09); with ``app_ref`` a step served by that Studio
    app (FL-24); with ``escalated`` the task reached the person through an
    escalation stage and says so, keeping its original due time (FLO-09-A4;
    the shared item format has no field for it, so the title carries it).
    The evaluated title of the step may carry run data, so the item names
    only the workflow."""
    w = task["workflow"]
    title = (
        {"de": f"Formular im Ablauf „{w}“ ausfüllen", "en": f"Fill in the form in workflow “{w}”"}
        if form
        else {"de": f"Freigabe im Ablauf „{w}“", "en": f"Approval in workflow “{w}”"}
    )
    if escalated:
        title = {"de": "Eskaliert: " + title["de"], "en": "Escalated: " + _lower(title["en"])}
    ref: dict[str, Any] = {"run_id": task["run_id"], "task": task["id"]}
    if deputy_for:
        # Listed to the deputy of an assignee (FLO-41-A5); decided with on_behalf_of.
        title = {"de": "Vertretung: " + title["de"], "en": "Deputy: " + _lower(title["en"])}
        ref["on_behalf_of"] = deputy_for
    kind = "run_form" if form else "run_approval"
    return TaskItem(
        id=f"flow:approval:{task['id']}",
        kind="studio_app" if app_ref is not None else kind,
        title=title,
        subject=w,
        folder=task["folder"],
        href=f"/tasks/approvals/{task['id']}",
        created_at=_iso(task.get("since")),
        due_at=_iso(task.get("due_at")),
        ref=ref,
        app_ref=app_ref,
    )


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def studio_app_of(config: Any) -> str | None:
    """The Studio app of an approval step's configuration (FL-24), if any."""
    if not isinstance(config, Mapping):
        return None
    app = config.get("studio_app")
    ref = app.get("app_ref") if isinstance(app, Mapping) else None
    return ref if isinstance(ref, str) and ref else None


def release_item(release: Mapping[str, Any], slot: str, title: str = "") -> TaskItem:
    """The task of ``slot``; ``title`` is the workflow's title (its name without one)."""
    w = title or release["workflow"]
    de_slot, en_slot = SLOT_LABEL.get(slot, (slot, slot))
    late = release["state"] != "submitted"
    return TaskItem(
        id=f"flow:release:{release['id']}:{slot}",
        kind="release_slot",
        title={
            "de": f"Version von „{w}“ freigeben ({de_slot})" + (", nachträglich" if late else ""),
            "en": f"Approve the version of “{w}” ({en_slot})" + (", afterwards" if late else ""),
        },
        subject=release["workflow"],
        folder=release["folder"],
        href=f"/tasks/releases/{release['id']}?slot={slot}",
        created_at=_iso(release.get("created_at")),
        due_at=_iso(release.get("review_due")),
        risk_level=release.get("risk_level"),
        ref={"release_id": release["id"], "slot": slot, "environment": release["environment"]},
    )


def open_slots(release: Mapping[str, Any], decided: Iterable[str]) -> list[str]:
    """Slots that still wait: every undecided slot of a submitted release, and
    the data owner's review of an express release (SE-56 d)."""
    taken = set(decided)
    if release["state"] == "submitted":
        return [s for s in release["slots"] if s in SLOT_LABEL and s not in taken]
    if (
        release.get("express")
        and release["state"] in {"approved", "active"}
        and release.get("blocked_at") is None
        and release.get("review_due")
        and "data_owner" in release["slots"]
        and "data_owner" not in taken
    ):
        return ["data_owner"]
    return []


def ordered(items: Iterable[TaskItem]) -> list[dict[str, Any]]:
    """Due items first (earliest due), then newest."""
    listed = list(items)
    listed.sort(key=lambda i: i.created_at or "", reverse=True)
    listed.sort(key=lambda i: (i.due_at is None, i.due_at or ""))
    return [i.as_dict() for i in listed]


def summary(items: Iterable[Mapping[str, Any]], now: dt.datetime) -> dict[str, Any]:
    """The counts of ``GET /me/tasks/summary`` for the items of ``/me/tasks``
    (FL-23): open, overdue at ``now``, and a revision that changes whenever
    an item comes, goes or changes its due date."""
    listed = list(items)
    overdue = sum(
        1 for i in listed if i.get("due_at") and dt.datetime.fromisoformat(str(i["due_at"])) < now
    )
    marks = sorted((str(i["id"]), str(i.get("due_at") or "")) for i in listed)
    digest = hashlib.sha256(json.dumps(marks).encode("utf-8")).hexdigest()[:32]
    return {"open": len(listed), "overdue": overdue, "revision": digest}
