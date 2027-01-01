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
        "held.others": (
            "Läufe anderer, in denen sie vorkommt",
            "Runs of others that name them",
        ),
        "held.notifications": ("Benachrichtigungen", "Notifications"),
        "held.settings": ("Einstellungen und Mailadresse", "Settings and mail address"),
        "held.drafts": ("Ungespeicherte Entwürfe", "Unsaved drafts"),
        "held.approvals": ("Freigaben als Aufgabe", "Approvals as a task"),
        "held.evidence": ("Nachweise über Freigaben", "Evidence of approvals"),
        "held.rights": ("Rechte und Benennungen", "Rights and designations"),
        "held.deputies": ("Vertretungen", "Deputies"),
        "held.access_log": ("Zeilen im Zugriffsprotokoll", "Rows in the access log"),
        "held.state": (
            "Gemerkte Werte von Abläufen unter ihrer Kennung oder einem gesuchten Wert",
            "Values workflows keep under their id or a value looked for",
        ),
        "nothing": ("  nichts", "  nothing"),
        "will": (
            "Gelöscht werden der Inhalt dieser Läufe, Benachrichtigungen, Einstellungen,"
            " Mailadresse, ungespeicherte Entwürfe und der Name im Verzeichnis.\n"
            "Nachweise über Freigaben bekommen statt der Kennung ein Pseudonym.\n"
            "Das lässt sich nicht rückgängig machen.",
            "This erases the content of these runs, notifications, settings, the mail address,"
            " unsaved drafts and the name in the directory.\n"
            "Evidence of approvals gets a pseudonym instead of the id.\n"
            "It cannot be undone.",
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
            "Achtung: Nur diese Person ist für {folders} mit der Rolle „Verwalten“ eingetragen."
            " Die Löschung nimmt ihr kein Recht, aber danach kümmert sich dort niemand mehr."
            " Geben Sie am besten vorher jemand anderem die Rolle.",
            "Warning: only this person has the role owner in {folders}. Erasing takes no right"
            " away, but nobody looks after these folders any more. Best give somebody else the"
            " role first.",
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
            "Gelöscht: die Daten der Person, Inhalt von Läufen: {runs}, Entwürfe: {drafts}.",
            "Erased: the data of the person, content of runs: {runs}, drafts: {drafts}.",
        ),
        "todo": ("Das ist noch zu tun:", "This is left to do:"),
        "stays": ("Das bleibt und warum:", "This stays and why:"),
        "left.runs_not_ended": (
            "Nicht beendete Läufe: {runs}. Brechen Sie sie ab (flow run cancel NUMMER "
            "--reason GRUND) oder warten Sie ihr Ende ab, und rufen Sie den Befehl noch "
            "einmal auf. Sonst geht ihr Inhalt {days} Tage nach dem Ende von selbst.",
            "Runs that have not ended: {runs}. Cancel them (flow run cancel NUMBER "
            "--reason WHY) or wait for their end, and run the command again. Otherwise "
            "their content goes by itself {days} days after the end.",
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
            "Für {folders} ist sonst niemand mit der Rolle „Verwalten“ eingetragen. Geben Sie"
            " sie jemandem: flow access bind person KENNUNG ORDNER owner",
            "Nobody else has the role owner in {folders}. Give it to somebody: flow access bind"
            " person ID FOLDER owner",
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
            "Auskunft geschrieben: {path} ({runs} Läufe). Sie enthält alle Inhalte im Klartext."
            " Geben Sie sie nur der Person und löschen Sie die Datei danach.",
            "Export written: {path} ({runs} runs). It holds every content in clear. Give it to"
            " the person only and delete the file afterwards.",
        ),
        "export.without": ("Nicht darin:", "Not in it:"),
        "unknown": (
            "papaia Flow kennt diese Kennung nicht und hat nichts zu ihr. Prüfen Sie sie: Es ist"
            " die Kennung aus dem Anmeldedienst, nicht der Benutzername.",
            "papaia Flow does not know this id and holds nothing for it. Check it: it is the id"
            " of the identity provider, not the user name.",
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
    "approvals",
    "evidence",
    "rights",
    "deputies",
    "access_log",
)
# What is left and needs a person; everything else stays by rule.
TODO = (
    "runs_not_ended",
    "runs_of_others",
    "state_of_others",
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
    return [r for r in found["runs"] if r["started"]]


def _others(found: dict[str, Any], named: list[int]) -> list[dict[str, Any]]:
    return [r for r in found["runs"] if not r["started"] and r["run_id"] not in named]


def _numbers(runs: list[int]) -> str:
    shown = ", ".join(str(r) for r in runs[:SHOWN])
    return shown + (f", … ({len(runs)})" if len(runs) > SHOWN else "")


def _folders(rows: list[dict[str, str]]) -> str:
    return ", ".join(f"{clean(r['folder'])} ({clean(r['environment'])})" for r in rows)


def _nothing(found: dict[str, Any]) -> bool:
    return (
        found["person"]["account"] == "unknown"
        and not found["runs"]
        and not any(found["held"].values())
        and not found["state_entries"]
    )


def shown(found: dict[str, Any], lang: str, named: list[int]) -> str:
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
    mine, others = _mine(found), _others(found, named)
    counted = [("runs", len(mine)), ("others", len(others))]
    counted += [(key, int(found["held"][key])) for key in _HELD]
    counted.append(("state", sum(1 for e in found["state_entries"] if e["own"])))
    told = [f"  {say(lang, f'held.{key}')}: {n}" for key, n in counted if n]
    return "\n".join([*lines, *(told or [say(lang, "nothing")])]) + "\n"


def left(
    found: dict[str, Any], named: list[int], waiting: list[int], truncated: list[str]
) -> list[dict[str, Any]]:
    """What is left, in the order of :data:`TODO`, then what stays by rule.
    ``found``: the overview after the erasure."""
    held, periods = found["held"], found["periods"]
    others = [r["run_id"] for r in _others(found, named)]
    longest = max(periods["run_days"], periods["failed_run_days"])
    out: list[dict[str, Any]] = []
    if waiting:
        out.append({"id": "runs_not_ended", "runs": waiting, "days": longest})
    if others:
        out.append({"id": "runs_of_others", "runs": others, "days": longest})
    if found["state_entries"]:
        kept = [{"workflow": e["workflow"], "key": e["key"]} for e in found["state_entries"]]
        out.append({"id": "state_of_others", "entries": kept})
    if found["person"]["account"] == "active":
        out.append({"id": "account_active"})
    if found["sole_owner_of"]:
        out.append({"id": "sole_owner", "folders": found["sole_owner_of"]})
    if truncated:
        out.append({"id": "truncated", "parts": truncated})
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
    out.append({"id": "records"})
    out.append({"id": "request", "years": periods["request_years"]})
    out += [{"id": "files"}, {"id": "backups"}]
    return [{**item, "todo": item["id"] in TODO} for item in out]


def _left_line(item: dict[str, Any], lang: str) -> str:
    values = dict(item)
    if "runs" in item:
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
    lang, named = args.lang, list(dict.fromkeys(args.run or []))
    client = ctx.client()
    ctx.tell_person()
    request = _request(client, args)
    found = _overview(client, request)
    words = cli.speaks(ctx)
    if words:
        ctx.out.write(shown(found, lang, named) + "\n")
    if _nothing(found) and not named and not args.state:
        if words:
            ctx.out.write(say(lang, "unknown") + "\n")
        raise_to = {"person": found["person"], "erased_runs": [], "left": [], "known": False}
        if not words:
            cli._dump(raise_to, ctx.out)  # noqa: SLF001
        return cli.FINDINGS
    if words:
        if found["person"]["account"] == "active":
            ctx.out.write(say(lang, "warn.active") + "\n")
        if found["sole_owner_of"]:
            folders = _folders(found["sole_owner_of"])
            ctx.out.write(say(lang, "warn.owner", folders=folders) + "\n")
        ctx.out.write(say(lang, "will") + "\n")
        ctx.out.flush()
    _confirmed(args, ctx, found)
    erased: list[int] = []
    waiting: list[int] = []
    drafts = 0
    runs = list(dict.fromkeys([*(r["run_id"] for r in _mine(found)), *named]))
    own = [(e["workflow"], e["key"]) for e in found["state_entries"] if e["own"]]
    state = list(dict.fromkeys([*own, *((w, k) for w, k in args.state or [])]))
    steps: list[tuple[list[int], list[tuple[str, str]]]] = [
        (batch, []) for batch in _batches(runs)
    ] + [([], state[at : at + STATE_AT_ONCE]) for at in range(0, len(state), STATE_AT_ONCE)]
    for batch, entries in steps:
        body = {
            "kind": "erasure",
            "person_id": args.person,
            "run_ids": batch,
            "state_entries": [{"workflow": w, "key": k} for w, k in entries],
            "reference": args.reference,
            "skip_active": True,
        }
        result = client.call("POST", PATH, body, key=str(uuid.uuid4()))["result"]
        erased += result["erased_runs"]
        waiting += result["not_ended"]
        drafts += result["drafts"]
    # Looked at again: what is left is what is there now, not what was planned.
    after = _overview(client, request)
    started_since = [r["run_id"] for r in _mine(after) if r["run_id"] not in waiting]
    items = left(after, named, sorted([*waiting, *started_since]), [])
    if words:
        ctx.out.write("\n" + say(lang, "erased", runs=len(erased), drafts=drafts) + "\n\n")
        ctx.out.write(told_left(items, lang))
    else:
        answer = {"person": found["person"], "known": True, "erased_runs": erased, "left": items}
        cli._dump(answer, ctx.out)  # noqa: SLF001
    return _status(items)


def _open(path: str, lang: str) -> int:
    """A new file only its owner reads; an existing one is never replaced."""
    try:
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise cli.CliError(cli.USAGE, say(lang, "file.exists", path=clean(path))) from exc
    except OSError as exc:
        why = clean(exc.strerror)
        raise cli.CliError(cli.USAGE, say(lang, "file.failed", path=clean(path), why=why)) from exc


def cmd_export(args: argparse.Namespace, ctx: cli.Context) -> int:
    lang = args.lang
    client = ctx.client()
    ctx.tell_person()
    # The file first: no content is fetched that could not be kept.
    handle = None if args.out == "-" else _open(args.out, lang)
    complete = False
    try:
        request = _request(client, args)
        found = _overview(client, request)
        path, paging = f"{PATH}/{request}/export", {"limit": EXPORT_AT_ONCE}
        data: dict[str, Any] = client.call("GET", path, query=paging)
        before = data.pop("next_before")
        while before is not None:
            page = client.call("GET", path, query={**paging, "before": before})
            data["runs"] += page["runs"]
            before = page["next_before"]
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
    items = [{"id": "truncated", "parts": parts, "todo": True}] if parts else []
    # With the data itself on stdout the words go to stderr.
    words = ctx.err if handle is None else ctx.out
    if handle is None or cli.speaks(ctx):
        words.write(shown(found, lang, []) + "\n")
        if handle is not None:
            done = say(lang, "export.done", path=clean(args.out), runs=len(data["runs"]))
            words.write(done + "\n\n")
        if items:
            words.write(told_left(items, lang) + "\n")
        words.write(say(lang, "export.without") + "\n")
        words.write("  - " + say(lang, "left.files") + "\n")
    else:
        answer = {"file": args.out, "runs": len(data["runs"]), "truncated": parts}
        cli._dump(answer, ctx.out)  # noqa: SLF001
    return _status(items)


def register(top: Any) -> None:
    sub = top.add_parser(
        "person", help="what Flow holds about a person: give it out or erase it (data protection)"
    ).add_subparsers(dest="action", required=True)
    out = cli._sub(sub, "export", cmd_export, "everything Flow holds about a person, as a file")  # noqa: SLF001
    gone = cli._sub(sub, "erase", cmd_erase, "erase a person's data, after a confirmation")  # noqa: SLF001
    for p in (out, gone):
        p.add_argument("person", help="id of the person at the identity provider (sub)")
        p.add_argument("--reference", required=True, help="your case reference")
        p.add_argument(
            "--identifier",
            action="append",
            help="mail address, number or other exact value to look for in runs; may be repeated",
        )
    out.add_argument("--out", required=True, help="a new file, or - for standard output")
    gone.add_argument("--run", type=int, action="append", help="also erase this run of another")
    gone.add_argument(
        "--state",
        nargs=2,
        action="append",
        metavar=("WORKFLOW", "KEY"),
        help="also erase this value a workflow keeps between runs",
    )
    gone.add_argument("--confirm", help="id or user name of the person, instead of typing it")
