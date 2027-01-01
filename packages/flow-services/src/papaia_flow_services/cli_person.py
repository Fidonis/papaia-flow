"""``flow person export`` and ``flow person erase`` (ADR 0087, amendment): what
Flow holds about a person, for the data protection officer, over the
interface for data-subject requests.

Both file an access request first, so each look is on record. ``erase`` shows
what it found, asks for the person by name or id, erases run by run and says
what is left and for how long. Plain German or English for a person, JSON for
a program.

Exit codes besides those of every command: :data:`LEFT` when something is left
that a person has to do. What stays by rule (evidence, records, backups) is
named as well and is no reason for it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from papaia_flow_services import cli
from papaia_flow_services.cli_words import clean, speaker

LEFT = 4
STATE_AT_ONCE = 100  # entries per request (subject_rights.STATE_MAX)
ERASE_AT_ONCE = 50  # runs per request: each one ends well within its time
EXPORT_AT_ONCE = 50
SHOWN = 20  # run ids in a line
PATH = "/data-subjects/requests"

say = speaker(
    {
        "person": ("Person: {name}", "Person: {name}"),
        "id": ("Kennung: {id}", "Id: {id}"),
        "nameless": ("ohne Namen im Verzeichnis", "without a name in the directory"),
        "account": ("Konto: {state}", "Account: {state}"),
        "account.active": ("noch aktiv", "still active"),
        "account.locked": ("gesperrt oder gelöscht", "locked or deleted"),
        "account.unknown": (
            "dem Verzeichnis von papaia Flow nicht bekannt",
            "not known to the directory of papaia Flow",
        ),
        "held": ("papaia Flow hat über diese Person:", "papaia Flow holds about this person:"),
        "held.runs": ("Läufe, die sie gestartet hat", "Runs they started"),
        "held.events": (
            "Läufe unter ihrem Konto, die ein Ereignis oder ein Zeitplan gestartet hat",
            "Runs under their account that an event or a schedule started",
        ),
        "held.others": (
            "Läufe anderer, in denen sie vorkommt",
            "Runs of others that name them",
        ),
        "held.notifications": ("Benachrichtigungen", "Notifications"),
        "held.settings": ("Einstellungen und Mailadresse", "Settings and mail address"),
        "held.drafts": ("Ungespeicherte Entwürfe", "Unsaved drafts"),
        "held.requests": ("Anfragen nach Abläufen", "Requests for workflows"),
        "held.approvals": ("Freigaben als Aufgabe", "Approvals as a task"),
        "held.evidence": ("Nachweise über Freigaben", "Evidence of approvals"),
        "held.rights": ("Rechte und Benennungen", "Rights and designations"),
        "held.deputies": ("Vertretungen", "Deputies"),
        "held.access_log": ("Zeilen im Zugriffsprotokoll", "Rows in the access log"),
        "held.state": (
            "Gemerkte Werte von Abläufen unter ihrer Kennung oder einem gesuchten Wert",
            "Values workflows keep under their id or a value looked for",
        ),
        "will.runs": (
            "Diese Läufe der Person: Nummer {runs}",
            "These runs of the person: number {runs}",
        ),
        "will.head": ("Das wird gelöscht:", "This is erased:"),
        "will.events": (
            "Diese Läufe unter ihrem Konto, die ein Ereignis oder ein Zeitplan gestartet hat"
            " ({count}): Nummer {runs}\n"
            "Achtung: Darin können Nachrichten und Daten anderer Menschen stehen.",
            "These runs under their account that an event or a schedule started ({count}): number"
            " {runs}\n"
            "Warning: messages and data of other people can be in them.",
        ),
        "stay.events": (
            "Nicht gelöscht werden die Läufe unter ihrem Konto, die ein Ereignis oder ein"
            " Zeitplan gestartet hat ({count}): Nummer {runs}\n"
            "Darin können Nachrichten und Daten anderer Menschen stehen. Sehen Sie sie an und"
            " nennen Sie einzelne mit --run NUMMER oder alle mit --event-runs.",
            "Not erased are the runs under their account that an event or a schedule started"
            " ({count}): number {runs}\n"
            "Messages and data of other people can be in them. Look at them and name single ones"
            " with --run NUMBER or all of them with --event-runs.",
        ),
        "export.events": (
            "Läufe unter ihrem Konto, die ein Ereignis oder ein Zeitplan gestartet hat"
            " ({count}): Nummer {runs}\n"
            "Sie stehen in der Datei für sich, unter „event_runs“. Darin können Nachrichten und"
            " Daten anderer Menschen stehen. Prüfen Sie jeden, und nehmen Sie heraus, was nicht"
            " zu dieser Person gehört.",
            "Runs under their account that an event or a schedule started ({count}): number"
            " {runs}\n"
            'They are on their own in the file, under "event_runs". Messages and data of other'
            " people can be in them. Check each one and take out what is not about this person.",
        ),
        "will.parts": (
            "Dazu gehören ihre Teil- und Unterläufe.",
            "Their chunk and subflow runs go with them.",
        ),
        "will.named": (
            "Diese Läufe anderer, weil Sie sie genannt haben: Nummer {runs}",
            "These runs of others, because you named them: number {runs}",
        ),
        "will.state": (
            "Diese gemerkten Werte (Ablauf/Schlüssel): {entries}",
            "These kept values (workflow/key): {entries}",
        ),
        "run.not_found": (
            "Nichts gelöscht: In Lauf {runs} kommt die Person nicht vor. Steht dort etwas "
            "anderes von ihr, zum Beispiel eine Mailadresse, nennen Sie es mit "
            "--identifier.",
            "Nothing erased: run {runs} does not name the person. If it holds something "
            "else of them, for example a mail address, name it with --identifier.",
        ),
        "state.not_found": (
            "Nichts gelöscht: Im gemerkten Wert {entries} kommt die Person nicht vor. "
            "Steht dort etwas anderes von ihr, zum Beispiel eine Mailadresse, nennen Sie "
            "es mit --identifier.",
            "Nothing erased: the kept value {entries} does not name the person. If it "
            "holds something else of them, for example a mail address, name it with "
            "--identifier.",
        ),
        "unknown.name": (
            "So heißt der Benutzername der Person mit der Kennung {id}. Ist sie gemeint, "
            "rufen Sie den Befehl mit dieser Kennung auf.",
            "This is the user name of the person with the id {id}. If you mean them, run "
            "the command with that id.",
        ),
        "erased.others": (
            "Gelöscht: Inhalt von Läufen: {runs}, gemerkte Werte: {state}. Unter der "
            "Kennung selbst war nichts.",
            "Erased: content of runs: {runs}, kept values: {state}. Under the id itself "
            "there was nothing.",
        ),
        "number": (
            "Lauf Nummer {runs}",
            "run number {runs}",
        ),
        "numbers": (
            "Läufe Nummer {runs}",
            "runs number {runs}",
        ),
        "left.state_cut": (
            "Es gibt mehr als 10.000 gemerkte Werte zu dieser Suche, und nur so viele "
            "wurden angesehen. Rufen Sie den Befehl noch einmal auf, oder suchen Sie mit "
            "weniger Werten bei --identifier.",
            "There are more than 10,000 kept values for this search, and only that many "
            "were looked at. Run the command again, or search with fewer values of "
            "--identifier.",
        ),
        "nothing": ("  nichts", "  nothing"),
        "will": (
            "Gelöscht werden: der Inhalt der genannten Läufe, die genannten gemerkten Werte und"
            " von der Person Benachrichtigungen, Einstellungen, Mailadresse, ungespeicherte"
            " Entwürfe, Anfragen nach Abläufen und der Name im Verzeichnis.\n"
            "Nachweise über Freigaben bekommen statt der Kennung ein Pseudonym.\n"
            "Das lässt sich nicht rückgängig machen.",
            "This erases: the content of the runs named, the kept values named and of the person"
            " notifications, settings, the mail address, unsaved drafts, requests for workflows"
            " and the name in the directory.\n"
            "Evidence of approvals gets a pseudonym instead of the id.\n"
            "It cannot be undone.",
        ),
        "will.others": (
            "Gelöscht werden nur der Inhalt der genannten Läufe und die genannten gemerkten"
            " Werte. Das lässt sich nicht rückgängig machen.",
            "This erases only the content of the runs named and the kept values named. It cannot"
            " be undone.",
        ),
        "warn.active": (
            "Achtung: Das Konto ist noch aktiv. Sperren Sie es zuerst im Anmeldedienst. Sonst"
            " steht der Name nach dem nächsten Abgleich wieder im Verzeichnis, bis es gesperrt"
            " ist.",
            "Warning: the account is still active. Lock it at the identity provider first."
            " Otherwise the name is back in the directory after the next reconciliation until"
            " the account is locked.",
        ),
        "warn.owner": (
            "Achtung: Für {folders} ist keine andere Person namentlich mit der Rolle "
            "„Verwalten“ eingetragen. Die Löschung nimmt ihr kein Recht, aber vielleicht "
            "kümmert sich dort danach niemand mehr. Geben Sie am besten vorher jemand "
            "anderem die Rolle.",
            "Warning: in {folders} no other person has the role owner by name. Erasing "
            "takes no right away, but perhaps nobody looks after these folders any more. "
            "Best give somebody else the role first.",
        ),
        "ask": (
            "Zum Löschen geben Sie {what} ein: ",
            "To erase, type {what}: ",
        ),
        "ask.name": ("„{name}“ oder die Kennung", '"{name}" or the id'),
        "ask.id": ("die Kennung der Person", "the id of the person"),
        "refused": (
            "Nichts gelöscht: Die Eingabe passt nicht zu dieser Person.",
            "Nothing erased: what you typed is not this person.",
        ),
        "need.confirm": (
            "Nichts gelöscht: Ohne Terminal braucht es --confirm mit der Kennung der Person.",
            "Nothing erased: without a terminal --confirm with the id of the person is needed.",
        ),
        "erased": (
            "Gelöscht: die Daten der Person, Inhalt von Läufen: {runs}, gemerkte Werte: "
            "{state}, Entwürfe: {drafts}.",
            "Erased: the data of the person, content of runs: {runs}, kept values: "
            "{state}, drafts: {drafts}.",
        ),
        "todo": ("Das ist noch zu tun:", "This is left to do:"),
        "stays": ("Das bleibt und warum:", "This stays and why:"),
        "left.runs_not_ended": (
            "Nicht beendet: {runs}. Lassen Sie abbrechen (flow run cancel NUMMER --reason "
            "GRUND) oder warten Sie das Ende ab, und rufen Sie den Befehl noch einmal auf. "
            "Sonst geht der Inhalt {days} Tage nach dem Ende von selbst.",
            "Not ended: {runs}. Have it cancelled (flow run cancel NUMBER --reason WHY) or "
            "wait for the end, and run the command again. Otherwise the content goes by "
            "itself {days} days after the end.",
        ),
        "left.runs_still_there": (
            "Noch da: {runs}. Rufen Sie den Befehl noch einmal auf.",
            "Still there: {runs}. Run the command again.",
        ),
        "left.runs_by_event": (
            "Läufe unter ihrem Konto, die ein Ereignis oder ein Zeitplan gestartet hat"
            " ({count}): {runs}. Darin können Daten anderer Menschen stehen. Sehen Sie sie an und"
            " löschen Sie einzelne mit --run NUMMER oder alle mit --event-runs. Sonst geht ihr"
            " Inhalt spätestens {days} Tage nach dem Ende von selbst.",
            "Runs under their account that an event or a schedule started ({count}): {runs}. Data"
            " of other people can be in them. Look at them and erase single ones with --run"
            " NUMBER or all of them with --event-runs. Otherwise their content goes by itself"
            " {days} days after the end at the latest.",
        ),
        "left.runs_of_others": (
            "Läufe anderer, in denen die Person vorkommt: {runs}. Prüfen Sie sie und "
            "löschen Sie einzelne mit --run NUMMER. Sonst geht ihr Inhalt spätestens "
            "{days} Tage nach dem Ende von selbst.",
            "Runs of others that name the person: {runs}. Check them and erase single ones "
            "with --run NUMBER. Otherwise their content goes by itself {days} days after "
            "the end at the latest.",
        ),
        "left.state_of_others": (
            "Gemerkte Werte von Abläufen, in denen die Person vorkommt (Ablauf/Schlüssel):"
            " {entries}. Prüfen Sie sie und löschen Sie einzelne mit --state ABLAUF SCHLÜSSEL.",
            "Values workflows keep that name the person (workflow/key): {entries}. Check them"
            " and erase single ones with --state WORKFLOW KEY.",
        ),
        "left.account_active": (
            "Das Konto ist noch aktiv. Sperren Sie es im Anmeldedienst. Mit dem nächsten"
            " Abgleich danach verschwindet der Name.",
            "The account is still active. Lock it at the identity provider. The name goes with"
            " the next reconciliation after that.",
        ),
        "left.sole_owner": (
            "Für {folders} ist keine andere Person namentlich mit der Rolle „Verwalten“ "
            "eingetragen. Geben Sie sie jemandem: flow access bind person KENNUNG ORDNER "
            "owner",
            "In {folders} no other person has the role owner by name. Give it to somebody: "
            "flow access bind person ID FOLDER owner",
        ),
        "left.truncated": (
            "Diese Teile sind länger als die Auskunft fasst und darin gekürzt: {parts}.",
            "These parts are longer than the export holds and are cut in it: {parts}.",
        ),
        "left.evidence": (
            "Nachweise über Freigaben mit der Kennung ({count}), bis {years} Jahre nach "
            "der Entscheidung (Aufbewahrungspflicht), danach mit Pseudonym.",
            "Evidence of approvals with the id ({count}), until {years} years after the "
            "decision (retention duty), then with a pseudonym.",
        ),
        "left.approvals": (
            "Freigaben, für die die Person zuständig war ({count}): ohne Inhalt, "
            "spätestens {days} Tage nach dem Ende des Laufs.",
            "Approvals the person was in charge of ({count}): without content, {days} days "
            "after the end of the run at the latest.",
        ),
        "left.access_log": (
            "Zeilen im Zugriffsprotokoll ({count}), nur mit Pseudonym, {days} Tage.",
            "Rows in the access log ({count}), with a pseudonym only, {days} days.",
        ),
        "left.rights": (
            "Rechte und Vertretungen mit der Kennung ({count}), bis sie jemand entzieht, "
            "danach als Nachweis ohne Frist.",
            "Rights and deputies with the id ({count}), until somebody revokes them, then "
            "as a record without a period.",
        ),
        "left.records": (
            "Die Kennung in der Prüfkette und bei dem, was die Person gebaut, eingereicht oder"
            " freigegeben hat: Nachweis ohne Frist.",
            "The id in the audit chain and with what the person built, submitted or approved: a"
            " record without a period.",
        ),
        "left.request": (
            "Diese Anfrage mit der Kennung, {years} Jahre (Nachweis der Bearbeitung).",
            "This request with the id, {years} years (proof of how it was handled).",
        ),
        "left.files": (
            "Dateien in verbundenen Ordnern und Daten in anderen Systemen, an die ein Ablauf"
            " etwas geschickt hat. papaia Flow löscht dort nichts.",
            "Files in connected folders and data in other systems a workflow sent something to."
            " papaia Flow erases nothing there.",
        ),
        "left.backups": (
            "Sicherungen, bis sie nach Ihrer Aufbewahrung gelöscht sind.",
            "Backups, until your retention deletes them.",
        ),
        "export.done": (
            "Auskunft geschrieben: {path} ({runs} Läufe). Sie enthält alle Inhalte im "
            "Klartext. Sehen Sie sie vorher durch: Darin können andere Menschen vorkommen. "
            "Geben Sie sie nur der Person und löschen Sie die Datei danach.",
            "Export written: {path} ({runs} runs). It holds every content in clear. Read "
            "it first: other people can be named in it. Give it to the person only and "
            "delete the file afterwards.",
        ),
        "export.without": ("Nicht darin:", "Not in it:"),
        "unknown": (
            "Unter dieser Kennung hat papaia Flow nichts. Ist es der Benutzername? "
            "Gebraucht wird die Kennung aus dem Anmeldedienst.",
            "papaia Flow holds nothing under this id. Is it the user name? The id of the "
            "identity provider is needed.",
        ),
        "file.exists": (
            "Die Datei {path} gibt es schon. Nennen Sie eine andere.",
            "The file {path} exists already. Name another one.",
        ),
        "file.failed": (
            "Die Datei {path} lässt sich nicht schreiben: {why}",
            "The file {path} cannot be written: {why}",
        ),
    }
)
_HELD = (
    "notifications",
    "settings",
    "drafts",
    "requests",
    "approvals",
    "evidence",
    "rights",
    "deputies",
    "access_log",
)
# What is left and needs a person; everything else stays by rule.
TODO = (
    "runs_not_ended",
    "runs_still_there",
    "runs_by_event",
    "runs_of_others",
    "state_of_others",
    "state_cut",
    "account_active",
    "sole_owner",
    "truncated",
)


def _request(client: cli.Client, args: argparse.Namespace) -> int:
    body = {
        "kind": "access",
        "person_id": args.person,
        "identifiers": args.identifier or [],
        "reference": args.reference,
    }
    return int(client.call("POST", PATH, body, key=str(uuid.uuid4()))["id"])


def _overview(client: cli.Client, request: int) -> dict[str, Any]:
    """The overview with every run, page by page."""
    found: dict[str, Any] = client.call("GET", f"{PATH}/{request}/overview")
    before = found["next_before"]
    while before is not None:
        page = client.call("GET", f"{PATH}/{request}/overview", query={"before": before})
        found["runs"] += page["runs"]
        before = page["next_before"]
    found.pop("next_before")
    return found


def _mine(found: dict[str, Any]) -> list[dict[str, Any]]:
    """The runs the person started by hand."""
    return [r for r in found["runs"] if r["started"] and not r["by_itself"]]


def _by_event(found: dict[str, Any]) -> list[int]:
    """Runs under the account of the person that an event or a schedule
    started: a message to a shared mailbox, a time. They can hold the data
    of other people, so they are never taken along without being named."""
    return [r["run_id"] for r in found["runs"] if r["started"] and r["by_itself"]]


def _others(found: dict[str, Any], named: list[int]) -> list[dict[str, Any]]:
    return [r for r in found["runs"] if not r["started"] and r["run_id"] not in named]


def _numbers(runs: list[int]) -> str:
    shown = ", ".join(str(r) for r in runs[:SHOWN])
    return shown + (f", … ({len(runs)})" if len(runs) > SHOWN else "")


def _folders(rows: list[dict[str, str]]) -> str:
    return ", ".join(f"{clean(r['folder'])} ({clean(r['environment'])})" for r in rows)


def _nothing_held(found: dict[str, Any]) -> bool:
    """No account and nothing under the id itself. Runs of others and kept
    values found by another value are no sign that the id is right."""
    return (
        found["person"]["account"] == "unknown"
        and not _mine(found)
        and not _by_event(found)
        and not any(found["held"].values())
        and not any(e["key"] == found["person"]["id"] for e in found["state_entries"])
    )


def _hint(found: dict[str, Any], lang: str) -> str:
    """What to check when nothing is there under an id; never acted on."""
    same = found["person"]["same_user_name"]
    lines = [say(lang, "unknown")]
    if same:
        lines.append(say(lang, "unknown.name", id=clean(same)))
    return "\n".join(lines) + "\n"


Entry = tuple[str, str]


def _entries(entries: list[Entry]) -> str:
    return ", ".join(f"{clean(w)}/{clean(k)}" for w, k in entries)


def _chosen(args: argparse.Namespace, found: dict[str, Any]) -> tuple[list[int], list[Entry]]:
    """The runs of others and the kept values to erase. Only what the search
    found for this person: a mistyped number ends the command."""
    lang = args.lang
    mine = {r["run_id"] for r in _mine(found)}
    known = {r["run_id"] for r in found["runs"]}
    asked = [*(args.run or []), *(_by_event(found) if args.event_runs else [])]
    asked = list(dict.fromkeys(asked))
    wrong = [r for r in asked if r not in known]
    if wrong:
        numbers = ", ".join(map(str, wrong))
        raise cli.CliError(cli.USAGE, say(lang, "run.not_found", runs=numbers))
    there = [(e["workflow"], e["key"]) for e in found["state_entries"]]
    entries = list(dict.fromkeys((w, k) for w, k in args.state or []))
    strange = [e for e in entries if e not in there]
    if strange:
        said = say(lang, "state.not_found", entries=_entries(strange))
        raise cli.CliError(cli.USAGE, said)
    own = [(e["workflow"], e["key"]) for e in found["state_entries"] if e["own"]]
    return [r for r in asked if r not in mine], list(dict.fromkeys([*own, *entries]))


def _planned(
    found: dict[str, Any], lang: str, named: list[int], state: list[Entry], *, nobody: bool
) -> str:
    """Everything the erasure touches, in full: nothing behind dots here."""
    events = _by_event(found)
    lines = []
    for key, runs in (
        ("will.runs", [r["run_id"] for r in _mine(found)]),
        ("will.named", [r for r in named if r not in events]),
        ("will.events", [r for r in named if r in events]),
    ):
        if runs:
            lines.append(say(lang, key, runs=", ".join(map(str, runs)), count=len(runs)))
    if lines:
        lines.append(say(lang, "will.parts"))
    if state:
        lines.append(say(lang, "will.state", entries=_entries(state)))
    # What stays comes first, apart from the numbers that are erased.
    before = []
    if stay := [r for r in events if r not in named]:
        before = [say(lang, "stay.events", runs=_numbers(stay), count=len(stay)), ""]
    if lines:
        before.append(say(lang, "will.head"))
    return "\n".join([*before, *lines, say(lang, "will.others" if nobody else "will")]) + "\n"


def shown(found: dict[str, Any], lang: str) -> str:
    """Who the person is and what Flow holds, in plain words."""
    person = found["person"]
    names = [clean(n) for n in (person["display_name"], person["user_name"]) if n]
    name = f"{names[0]} ({names[1]})" if len(names) > 1 else (names or [say(lang, "nameless")])[0]
    lines = [
        say(lang, "person", name=name),
        say(lang, "id", id=clean(person["id"])),
        say(lang, "account", state=say(lang, f"account.{person['account']}")),
        "",
        say(lang, "held"),
    ]
    mine, others = _mine(found), _others(found, [])
    counted = [("runs", len(mine)), ("events", len(_by_event(found))), ("others", len(others))]
    counted += [(key, int(found["held"][key])) for key in _HELD]
    counted.append(("state", sum(1 for e in found["state_entries"] if e["own"])))
    told = [f"  {say(lang, f'held.{key}')}: {n}" for key, n in counted if n]
    return "\n".join([*lines, *(told or [say(lang, "nothing")])]) + "\n"


def _stays(
    held: dict[str, int], periods: dict[str, int], *, held_before: bool
) -> list[dict[str, Any]]:
    """What stays by rule, and for how long."""
    out: list[dict[str, Any]] = []
    if held["evidence"]:
        years = periods["evidence_years"]
        out.append({"id": "evidence", "count": held["evidence"], "years": years})
    if held["approvals"]:
        days = periods["run_record_days"]
        out.append({"id": "approvals", "count": held["approvals"], "days": days})
    if held["access_log"]:
        days = periods["access_log_days"]
        out.append({"id": "access_log", "count": held["access_log"], "days": days})
    if held["rights"] + held["deputies"]:
        out.append({"id": "rights", "count": held["rights"] + held["deputies"]})
    if held_before:
        out.append({"id": "records"})
    out.append({"id": "request", "years": periods["request_years"]})
    out += [{"id": "files"}, {"id": "backups"}]
    return out


def left(found: dict[str, Any], waiting: list[int], *, held_before: bool) -> list[dict[str, Any]]:
    """What is left, in the order of :data:`TODO`, then what stays by rule.
    ``found``: the overview after the erasure; ``held_before``: something was
    there under the id itself."""
    held, periods = found["held"], found["periods"]
    # What the search still finds was not erased, whoever named it.
    others = [r["run_id"] for r in _others(found, waiting)]
    mine = [r for r in _mine(found) if r["run_id"] not in waiting]
    events = [r for r in _by_event(found) if r not in waiting]
    waiting = sorted([*waiting, *(r["run_id"] for r in mine if not r["finished"])])
    again = sorted(r["run_id"] for r in mine if r["finished"])
    longest = max(periods["run_days"], periods["failed_run_days"])
    out: list[dict[str, Any]] = []
    if waiting:
        out.append({"id": "runs_not_ended", "runs": waiting, "days": longest})
    if again:
        out.append({"id": "runs_still_there", "runs": again})
    if events:
        out.append({"id": "runs_by_event", "runs": events, "count": len(events), "days": longest})
    if others:
        out.append({"id": "runs_of_others", "runs": others, "days": longest})
    if found["state_entries"]:
        kept = [{"workflow": e["workflow"], "key": e["key"]} for e in found["state_entries"]]
        out.append({"id": "state_of_others", "entries": kept})
    if found["state_entries_cut"]:
        out.append({"id": "state_cut"})
    if found["person"]["account"] == "active":
        out.append({"id": "account_active"})
    if found["sole_owner_of"]:
        out.append({"id": "sole_owner", "folders": found["sole_owner_of"]})
    out += _stays(held, periods, held_before=held_before)
    return [{**item, "todo": item["id"] in TODO} for item in out]


def _left_line(item: dict[str, Any], lang: str) -> str:
    values = dict(item)
    if item["id"] in {"runs_not_ended", "runs_still_there"}:
        which = "number" if len(item["runs"]) == 1 else "numbers"
        values["runs"] = say(lang, which, runs=_numbers(item["runs"]))
    elif "runs" in item:
        values["runs"] = _numbers(item["runs"])
    if "entries" in item:
        kept = [f"{clean(e['workflow'])}/{clean(e['key'])}" for e in item["entries"]]
        more = f", … ({len(kept)})" if len(kept) > SHOWN else ""
        values["entries"] = ", ".join(kept[:SHOWN]) + more
    if "folders" in item:
        values["folders"] = _folders(item["folders"])
    if "parts" in item:
        values["parts"] = ", ".join(clean(p) for p in item["parts"])
    return "  - " + say(lang, f"left.{item['id']}", **values)


def told_left(items: list[dict[str, Any]], lang: str) -> str:
    parts = []
    for heading, todo in (("todo", True), ("stays", False)):
        lines = [_left_line(i, lang) for i in items if i["todo"] is todo]
        if lines:
            parts.append("\n".join([say(lang, heading), *lines]))
    return "\n\n".join(parts) + "\n"


def _status(items: list[dict[str, Any]]) -> int:
    return LEFT if any(i["todo"] for i in items) else cli.OK


def _confirmed(args: argparse.Namespace, ctx: cli.Context, found: dict[str, Any]) -> None:
    """The person by name or id, typed or as ``--confirm``; anything else
    ends the command before a change."""
    person, lang = found["person"], args.lang
    typed = args.confirm
    if typed is None:
        if not sys.stdin.isatty() or not cli.speaks(ctx):
            raise cli.CliError(cli.USAGE, say(lang, "need.confirm"))
        name = person["user_name"]
        what = say(lang, "ask.name", name=clean(name)) if name else say(lang, "ask.id")
        ctx.err.write("\n" + say(lang, "ask", what=what))
        ctx.err.flush()
        typed = sys.stdin.readline()
    if typed.strip() not in {v for v in (person["id"], person["user_name"]) if v}:
        raise cli.CliError(cli.USAGE, say(lang, "refused"))


def _batches(runs: list[int]) -> Iterator[list[int]]:
    """Never none: the data of a person without runs is erased too."""
    for at in range(0, max(len(runs), 1), ERASE_AT_ONCE):
        yield runs[at : at + ERASE_AT_ONCE]


def cmd_erase(args: argparse.Namespace, ctx: cli.Context) -> int:
    lang = args.lang
    client = ctx.client()
    ctx.tell_person()
    request = _request(client, args)
    found = _overview(client, request)
    words = cli.speaks(ctx)
    nobody = _nothing_held(found)
    if words:
        ctx.out.write(shown(found, lang) + "\n")
        if nobody:
            ctx.out.write(_hint(found, lang) + "\n")
        ctx.out.flush()
    named, state = _chosen(args, found)
    runs = [*(r["run_id"] for r in _mine(found)), *named]
    if nobody and not runs and not state:
        # Nothing to erase, so nothing to ask. What others hold is named.
        items = [i for i in left(found, [], held_before=False) if i["todo"]]
        if not words:
            _answer(ctx, found, [], [], items, known=False)
        elif items:
            ctx.out.write(told_left(items, lang))
        return cli.FINDINGS
    if words:
        if found["person"]["account"] == "active":
            ctx.out.write(say(lang, "warn.active") + "\n")
        if found["sole_owner_of"]:
            folders = _folders(found["sole_owner_of"])
            ctx.out.write(say(lang, "warn.owner", folders=folders) + "\n")
        ctx.out.write(_planned(found, lang, named, state, nobody=nobody))
        ctx.out.flush()
    _confirmed(args, ctx, found)
    erased, waiting, drafts, entries = _erase(client, args, runs, state)
    # Looked at again: what is left is what is there now, not what was planned.
    after = _overview(client, request)
    items = left(after, waiting, held_before=not nobody)
    if words:
        done = say(
            lang,
            "erased.others" if nobody else "erased",
            runs=len(erased),
            drafts=drafts,
            state=entries,
        )
        ctx.out.write("\n" + done + "\n\n" + told_left(items, lang))
    else:
        remaining = {(e["workflow"], e["key"]) for e in after["state_entries"]}
        gone = [e for e in state if e not in remaining]
        _answer(ctx, found, erased, gone, items, known=not nobody)
    return _status(items)


def _erase(
    client: cli.Client, args: argparse.Namespace, runs: list[int], state: list[Entry]
) -> tuple[list[int], list[int], int, int]:
    """Request by request; runs erased, runs that have not ended, and how
    many drafts and kept values went."""
    steps: list[tuple[list[int], list[Entry]]] = [(batch, []) for batch in _batches(runs)]
    steps += [([], state[at : at + STATE_AT_ONCE]) for at in range(0, len(state), STATE_AT_ONCE)]
    erased: list[int] = []
    waiting: list[int] = []
    drafts = entries = 0
    for batch, kept in steps:
        body = {
            "kind": "erasure",
            "person_id": args.person,
            "run_ids": batch,
            "state_entries": [{"workflow": w, "key": k} for w, k in kept],
            "reference": args.reference,
            "skip_active": True,
        }
        result = client.call("POST", PATH, body, key=str(uuid.uuid4()))["result"]
        erased += result["erased_runs"]
        waiting += result["not_ended"]
        drafts += result["drafts"]
        entries += result["state_entries"]
    return erased, waiting, drafts, entries


def _answer(
    ctx: cli.Context,
    found: dict[str, Any],
    erased: list[int],
    state: list[Entry],
    items: list[dict[str, Any]],
    *,
    known: bool,
) -> None:
    """For a program; ``known``: something was there under the id itself."""
    answer = {
        "person": found["person"],
        "known": known,
        "erased_runs": erased,
        "erased_state_entries": [{"workflow": w, "key": k} for w, k in state],
        "left": items,
    }
    cli._dump(answer, ctx.out)  # noqa: SLF001


def _open(path: str, lang: str) -> int:
    """A new file only its owner reads; an existing one is never replaced."""
    try:
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise cli.CliError(cli.USAGE, say(lang, "file.exists", path=clean(path))) from exc
    except OSError as exc:
        why = clean(exc.strerror)
        raise cli.CliError(cli.USAGE, say(lang, "file.failed", path=clean(path), why=why)) from exc


def _exported(client: cli.Client, request: int) -> dict[str, Any]:
    """The whole export, page by page. Runs an event or a schedule started are
    on their own in it: they can hold the data of other people."""
    path, paging = f"{PATH}/{request}/export", {"limit": EXPORT_AT_ONCE}
    data: dict[str, Any] = client.call("GET", path, query=paging)
    before = data.pop("next_before")
    while before is not None:
        page = client.call("GET", path, query={**paging, "before": before})
        data["runs"] += page["runs"]
        before = page["next_before"]
    runs: list[dict[str, Any]] = data["runs"]
    apart = {r["run_id"] for r in runs if r["by_itself"] and r["found_by"] == "started_by"}
    data["runs"] = [r for r in runs if r["run_id"] not in apart]
    data["event_runs"] = [r for r in runs if r["run_id"] in apart]
    return data


def _told_export(
    args: argparse.Namespace, found: dict[str, Any], data: dict[str, Any], items: list[Any]
) -> str:
    lang = args.lang
    parts = [shown(found, lang)]
    if _nothing_held(found):
        parts.append(_hint(found, lang))
    if args.out != "-":
        count = len(data["runs"]) + len(data["event_runs"])
        parts.append(say(lang, "export.done", path=clean(args.out), runs=count) + "\n")
    if apart := [r["run_id"] for r in data["event_runs"]]:
        said = say(lang, "export.events", count=len(apart), runs=_numbers(apart))
        parts.append(said + "\n")
    if items:
        parts.append(told_left(items, lang))
    parts.append(say(lang, "export.without") + "\n  - " + say(lang, "left.files") + "\n")
    return "\n".join(parts)


def cmd_export(args: argparse.Namespace, ctx: cli.Context) -> int:
    client = ctx.client()
    ctx.tell_person()
    # The file first: no content is fetched that could not be kept.
    handle = None if args.out == "-" else _open(args.out, args.lang)
    complete = False
    try:
        request = _request(client, args)
        found = _overview(client, request)
        data = _exported(client, request)
        if handle is None:
            cli._dump(data, ctx.out)  # noqa: SLF001
        else:
            with os.fdopen(os.dup(handle), "w", encoding="utf-8") as out:
                json.dump(data, out, indent=2, sort_keys=True, ensure_ascii=False)
                out.write("\n")
        complete = True
    finally:
        if handle is not None:
            os.close(handle)
            if not complete:
                Path(args.out).unlink(missing_ok=True)
    parts = list(data["truncated"])
    nobody = _nothing_held(found)
    items = [{"id": "truncated", "parts": parts, "todo": True}] if parts else []
    if handle is None or cli.speaks(ctx):
        # With the data itself on stdout the words go to stderr.
        (ctx.err if handle is None else ctx.out).write(_told_export(args, found, data, items))
    else:
        answer = {
            "file": args.out,
            "person": found["person"],
            "known": not nobody,
            "runs": len(data["runs"]),
            "event_runs": [r["run_id"] for r in data["event_runs"]],
            "truncated": parts,
        }
        cli._dump(answer, ctx.out)  # noqa: SLF001
    if nobody and not (data["runs"] or data["event_runs"] or data["state_entries"]):
        return cli.FINDINGS
    return _status(items)


def _value(text: str) -> str:
    if not text.strip():
        raise argparse.ArgumentTypeError("must not be empty")
    return text


def register(top: Any) -> None:
    sub = top.add_parser(
        "person", help="what Flow holds about a person: give it out or erase it (data protection)"
    ).add_subparsers(dest="action", required=True)
    out = cli._sub(sub, "export", cmd_export, "everything Flow holds about a person, as a file")  # noqa: SLF001
    gone = cli._sub(sub, "erase", cmd_erase, "erase a person's data, after a confirmation")  # noqa: SLF001
    for p in (out, gone):
        p.add_argument(
            "person", type=_value, help="id of the person at the identity provider (sub)"
        )
        p.add_argument("--reference", required=True, help="your case reference")
        p.add_argument(
            "--identifier",
            type=_value,
            action="append",
            help="mail address, number or other exact value to look for in runs; may be repeated",
        )
    out.add_argument("--out", required=True, help="a new file, or - for standard output")
    gone.add_argument(
        "--run",
        type=int,
        action="append",
        help="also erase this run: of another that names the person, or started by an event",
    )
    gone.add_argument(
        "--event-runs",
        action="store_true",
        help="also erase every run under the account that an event or a schedule started;"
        " messages of other people can be in them",
    )
    gone.add_argument(
        "--state",
        nargs=2,
        action="append",
        metavar=("WORKFLOW", "KEY"),
        help="also erase this value a workflow keeps between runs",
    )
    gone.add_argument("--confirm", help="id or user name of the person, instead of typing it")
