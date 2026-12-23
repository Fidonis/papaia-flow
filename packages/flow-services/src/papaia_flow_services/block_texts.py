"""What a built-in block does, with an example, for the editor (FLO-05-A1).

The catalogue serves per block a ``description`` ({de, en}, one sentence what
the block does) and an ``example``: a sentence (``title``), the settings of a
step of the block (``input``) and what such a step passes on (``output``);
for a trigger ``output`` is the data a run starts with. A block without an
output of its own (a branch, a loop, an end) has no ``output``. The values
are sample data of a fictitious company; the definition schema and the
block's settings and output schemas stay the control, and a test checks
every example against them.

:data:`EFFECTS` says what a built-in action does to other systems and
whether it may run again after an interruption (the ``effect`` and
``repeatability`` a provider's manifest declares). It follows the planner
(``planner.SAFE``, AR-13): a read is repeatable, any other step only once
unless it has an idempotency key. Blocks the planner evaluates itself
(``set``, ``transform``, ``data``) read only the run's own values.
"""

from __future__ import annotations

import copy
from typing import Any

# (title de, title en)
Words = tuple[str, str]


def _lang(words: Words) -> dict[str, str]:
    return {"de": words[0], "en": words[1]}


def _example(
    title: Words, input: dict[str, Any] | None = None, output: Any = None
) -> dict[str, Any]:
    out: dict[str, Any] = {"title": _lang(title)}
    if input is not None:
        out["input"] = input
    if output is not None:
        out["output"] = output
    return out


def _block(description: Words, example: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"description": _lang(description)}
    if example is not None:
        out["example"] = example
    return out


TRIGGER_TEXTS: dict[str, dict[str, Any]] = {
    "manual": _block(
        (
            "Eine Person startet den Ablauf in der Konsole und gibt die Startfelder ein.",
            "A person starts the workflow in the console and fills in the start fields.",
        ),
        _example(
            (
                "Eine Person startet die Prüfung für einen Kunden.",
                "A person starts the check for a customer.",
            ),
            output={"customer": "Muster GmbH", "amount": 1250},
        ),
    ),
    "api": _block(
        (
            "Ein anderes Programm startet den Ablauf über die Schnittstelle, mit den Startfeldern.",
            "Another program starts the workflow over the interface, with the start fields.",
        ),
        _example(
            (
                "Der Webshop startet den Ablauf für eine neue Bestellung.",
                "The web shop starts the workflow for a new order.",
            ),
            output={"order_id": "B-2026-0815", "amount": 89.9},
        ),
    ),
    "mcp": _block(
        (
            "Der Ablauf steht im Chat als Funktion bereit und wird dort mit den Startfeldern "
            "aufgerufen.",
            "The workflow is offered in the chat as a function and is called there with the "
            "start fields.",
        ),
        _example(
            (
                "Im Chat fragt jemand nach dem Stand einer Bestellung.",
                "Someone in the chat asks for the state of an order.",
            ),
            output={"order_id": "B-2026-0815"},
        ),
    ),
    "form": _block(
        (
            "Eine Person füllt ein Formular aus; das Absenden startet den Ablauf.",
            "A person fills in a form; sending it starts the workflow.",
        ),
        _example(
            (
                "Die Personalabteilung meldet eine neue Mitarbeiterin an.",
                "The personnel department registers a new employee.",
            ),
            output={"first_name": "Erika", "last_name": "Muster", "start_date": "2027-01-04"},
        ),
    ),
    "workflow": _block(
        (
            "Der Ablauf startet, wenn ein anderer Ablauf fehlgeschlagen ist, und bekommt die "
            "Angaben zum Fehler.",
            "The workflow starts when another workflow failed and gets the details of the failure.",
        ),
        _example(
            (
                "Die Rechnungsprüfung ist fehlgeschlagen; die Buchhaltung wird benachrichtigt.",
                "The invoice check failed; accounting is notified.",
            ),
            output={
                "workflow": "rechnung-pruefen",
                "state": "failed",
                "failed_step": "book",
                "error_class": "unavailable",
            },
        ),
    ),
    "webhook": _block(
        (
            "Eine Person ruft eine Adresse mit ihrer Anmeldung auf und startet so den Ablauf.",
            "A person calls an address with their sign-in and so starts the workflow.",
        )
    ),
}

STEP_TEXTS: dict[str, dict[str, Any]] = {
    "switch": _block(
        (
            "Wählt je nach Bedingung einen Weg; passt keine, gilt „Sonst“.",
            "Takes one way depending on a condition; if none fits, “Otherwise” applies.",
        ),
        _example(
            (
                "Rechnungen ab 5.000 EUR gehen zur Freigabe, alle anderen direkt zur Buchung.",
                "Invoices from 5,000 EUR go to approval, all others straight to booking.",
            )
        ),
    ),
    "for": _block(
        (
            "Führt die Schritte darin für jedes Element einer Liste aus.",
            "Runs the steps inside it for every item of a list.",
        ),
        _example(
            (
                "Für jeden Anhang einer Mail wird der Text gelesen.",
                "The text is read for every attachment of a mail.",
            ),
            {"items": "${trigger.data.attachments}"},
        ),
    ),
    "repeat": _block(
        (
            "Wiederholt die Schritte darin, bis eine Bedingung zutrifft, höchstens so oft wie "
            "angegeben.",
            "Repeats the steps inside it until a condition holds, at most as often as given.",
        ),
        _example(
            (
                "Der Stand einer Bestellung wird abgefragt, bis sie versandt ist.",
                "The state of an order is asked until it has shipped.",
            ),
            {"until": "${steps.status.output.shipped}", "max": 10},
        ),
    ),
    "parallel": _block(
        (
            "Führt mehrere Wege gleichzeitig aus und wartet auf alle oder auf den ersten.",
            "Runs several ways at the same time and waits for all of them or for the first.",
        ),
        _example(
            (
                "Kundenkonto und Zugang werden gleichzeitig angelegt.",
                "The customer account and the access are created at the same time.",
            ),
            {"join": "all"},
        ),
    ),
    "try": _block(
        (
            "Führt Schritte aus; scheitert einer, übernimmt der Weg „Bei Fehler“.",
            "Runs steps; if one fails, the “On error” way takes over.",
        ),
        _example(
            (
                "Scheitert die Buchung, bekommt die Buchhaltung eine Aufgabe.",
                "If the booking fails, accounting gets a task.",
            )
        ),
    ),
    "block": _block(
        (
            "Fasst Schritte zu einem Abschnitt zusammen, etwa um sie mit einem Dienstkonto "
            "auszuführen.",
            "Groups steps into a section, for example to run them with a service account.",
        ),
        _example(
            (
                "Die Buchung läuft mit dem Dienstkonto der Buchhaltung.",
                "The booking runs with the service account of accounting.",
            ),
            {"as": "service"},
        ),
    ),
    "batch": _block(
        (
            "Bearbeitet eine lange Liste in Stapeln, jede Zeile mit den Schritten darin.",
            "Works through a long list in batches, every row with the steps inside it.",
        ),
        _example(
            (
                "250 Preisänderungen werden in Stapeln zu 100 Zeilen eingetragen.",
                "250 price changes are entered in batches of 100 rows.",
            ),
            {"items": "${steps.rows.output.rows}", "size": 100},
            {
                "batch_id": 1,
                "total": 250,
                "processed": 248,
                "failed": 2,
                "skipped": 0,
                "errors": [],
                "errors_more": False,
            },
        ),
    ),
    "wait": _block(
        (
            "Wartet eine Zeit lang oder bis zu einem Zeitpunkt, dann geht es weiter.",
            "Waits for a while or until a point in time, then goes on.",
        ),
        _example(
            (
                "Zwei Stunden nach der Bestellung wird nachgefragt.",
                "Two hours after the order a follow-up is sent.",
            ),
            {"duration": "2h"},
        ),
    ),
    "wait_signal": _block(
        (
            "Wartet, bis ein anderes System ein Signal zu diesem Lauf schickt.",
            "Waits until another system sends a signal for this run.",
        ),
        _example(
            (
                "Der Ablauf wartet, bis die Zahlung zur Bestellung eingegangen ist.",
                "The workflow waits until the payment for the order has come in.",
            ),
            {"signal": "payment-received", "correlation": "${trigger.data.order_id}"},
            {"amount": 89.9},
        ),
    ),
    "subflow": _block(
        (
            "Startet einen anderen freigegebenen Ablauf und arbeitet mit seinem Ergebnis weiter.",
            "Starts another approved workflow and goes on with its result.",
        )
    ),
    "validate": _block(
        (
            "Prüft einen Wert gegen Regeln; bei Abweichung scheitert der Lauf oder eine Person "
            "entscheidet.",
            "Checks a value against rules; if it does not match, the run fails or a person "
            "decides.",
        ),
        _example(
            (
                "Die gelesenen Rechnungsdaten müssen eine Rechnungsnummer haben.",
                "The invoice data read must have an invoice number.",
            ),
            {
                "input": "${steps.extract.output.data}",
                "schema": {"type": "object", "required": ["number"]},
                "on_reject": "fail",
            },
            {"valid": True, "value": {"number": "4711", "amount": 1250}},
        ),
    ),
    "end": _block(
        (
            "Beendet den Lauf hier, als erfolgreich, übersprungen oder fehlgeschlagen.",
            "Ends the run here, as succeeded, skipped or failed.",
        ),
        _example(
            (
                "Eine abgelehnte Rechnung beendet den Lauf mit einer Meldung.",
                "A rejected invoice ends the run with a message.",
            ),
            {"outcome": "failed", "message": "Rechnung 4711 wurde abgelehnt."},
        ),
    ),
    "set": _block(
        (
            "Legt Werte unter Namen fest, die spätere Schritte lesen.",
            "Sets values under names that later steps read.",
        ),
        _example(
            (
                "Status und Betrag werden für die folgenden Schritte festgehalten.",
                "State and amount are kept for the following steps.",
            ),
            {"values": {"status": "geprüft", "amount": "${trigger.data.amount}"}},
            {"status": "geprüft", "amount": 1250},
        ),
    ),
    "transform": _block(
        (
            "Formt einen Wert in eine andere Gestalt um, etwa für ein anderes System.",
            "Reshapes a value, for example for another system.",
        )
    ),
    "data": _block(
        (
            "Filtert, sortiert oder fasst Listen zusammen.",
            "Filters, sorts or sums up lists.",
        )
    ),
    "llm.tools": _block(
        (
            "Ein Modell bearbeitet einen Auftrag und darf dabei freigegebene Funktionen aufrufen.",
            "A model works on a task and may call approved functions for it.",
        )
    ),
    "mcp": _block(
        (
            "Ruft eine Funktion eines angemeldeten MCP-Servers auf.",
            "Calls a function of a registered MCP server.",
        ),
        _example(
            (
                "Im Kundensystem wird der Kunde zur Mail gesucht.",
                "The customer of the mail is looked up in the customer system.",
            ),
            {"server": "crm", "tool": "find_customer", "input": {"name": "Muster GmbH"}},
            {"customer_id": "K-1001", "name": "Muster GmbH"},
        ),
    ),
    "llm": _block(
        (
            "Ein Modell bearbeitet einen Auftrag, etwa zusammenfassen, einordnen oder "
            "Angaben herauslesen.",
            "A model works on a task, for example summing up, sorting or picking out details.",
        ),
        _example(
            (
                "Das Modell fasst eine Kundenmail in zwei Sätzen zusammen.",
                "The model sums up a customer mail in two sentences.",
            ),
            {
                "model": "standard",
                "prompt": "Fasse die Mail in zwei Sätzen zusammen: ${trigger.data.text}",
            },
            {
                "text": "Die Muster GmbH fragt nach dem Liefertermin. Sie bittet um Antwort "
                "bis Freitag.",
                "model": "standard",
            },
        ),
    ),
    "approval": _block(
        (
            "Personen entscheiden in ihrer Aufgabenliste; der Ablauf wartet auf die Entscheidung.",
            "Persons decide in their task list; the workflow waits for the decision.",
        ),
        _example(
            (
                "Die Kostenstelle gibt eine Rechnung innerhalb von drei Arbeitstagen frei.",
                "The cost centre approves an invoice within three working days.",
            ),
            {
                "assignees": {"groups": ["kostenstelle-1200"]},
                "outcomes": ["approve", "reject"],
                "due": "3bd",
            },
            {"decision": "approve", "decided_by": ["e.muster"]},
        ),
    ),
    "notify": _block(
        (
            "Schickt Personen, Gruppen oder Rollen eine Nachricht; der Ablauf wartet nicht.",
            "Sends persons, groups or roles a message; the workflow does not wait.",
        ),
        _example(
            (
                "Die Buchhaltung erfährt, dass eine Rechnung eingegangen ist.",
                "Accounting learns that an invoice has come in.",
            ),
            {
                "to": {"groups": ["buchhaltung"]},
                "subject": "Neue Rechnung",
                "text": "Rechnung ${trigger.data.number} ist eingegangen.",
            },
        ),
    ),
    "artifact.put": _block(
        (
            "Legt einen Text oder Daten als Datei des Laufs ab, für spätere Schritte.",
            "Stores a text or data as a file of the run, for later steps.",
        ),
        _example(
            (
                "Eine Liste der Rechnungen wird als Datei abgelegt.",
                "A list of the invoices is stored as a file.",
            ),
            {
                "content": "Nummer;Betrag\n4711;1250,00",
                "media_type": "text/plain",
                "name": "rechnungen.csv",
            },
            {
                "ref": "art-7f3c",
                "sha256": "9f86d081884c7d65",
                "size": 28,
                "media_type": "text/plain",
                "expires_at": "2026-12-29T08:00:00Z",
                "name": "rechnungen.csv",
            },
        ),
    ),
    "artifact.get": _block(
        (
            "Liest eine Datei, die ein früherer Schritt abgelegt hat.",
            "Reads a file an earlier step stored.",
        )
    ),
    "state.get": _block(
        (
            "Liest einen Wert, den dieser Ablauf oder der Ordner gespeichert hat.",
            "Reads a value this workflow or the folder has kept.",
        ),
        _example(
            (
                "Die zuletzt bearbeitete Rechnungsnummer wird gelesen.",
                "The invoice number handled last is read.",
            ),
            {"scope": "workflow", "key": "last_invoice"},
            {"value": "4711"},
        ),
    ),
    "state.set": _block(
        (
            "Speichert einen Wert unter einem Namen, damit spätere Läufe ihn lesen.",
            "Keeps a value under a name so later runs read it.",
        ),
        _example(
            (
                "Die bearbeitete Rechnungsnummer wird für den nächsten Lauf gespeichert.",
                "The invoice number handled is kept for the next run.",
            ),
            {"scope": "workflow", "key": "last_invoice", "value": "${trigger.data.number}"},
            {"value": "4712"},
        ),
    ),
    "emit": _block(
        (
            "Meldet ein Ereignis, auf das andere Abläufe warten können.",
            "Reports an event that other workflows can wait for.",
        )
    ),
    "answer": _block(
        (
            "Antwortet dem System, das den Ablauf gestartet hat, noch während er läuft.",
            "Answers the system that started the workflow while it is still running.",
        ),
        _example(
            (
                "Der Webshop bekommt sofort eine Bestätigung der Bestellung.",
                "The web shop gets a confirmation of the order at once.",
            ),
            {"status": 200, "media_type": "application/json", "body": {"received": True}},
        ),
    ),
}

# What a built-in action does to other systems and whether it may run again.
# Left out where it depends on the step: ``mcp`` and ``llm.tools`` call
# functions that may write; ``approval``, ``validate`` and ``subflow`` wait for
# persons or other runs; the control blocks have no effect of their own.
_READ = {"effect": "read", "repeatability": "safe"}
_ONCE = "at_most_once"
EFFECTS: dict[str, dict[str, str]] = {
    "llm": _READ,
    "artifact.get": _READ,
    "state.get": _READ,
    "set": _READ,
    "transform": _READ,
    "data": _READ,
    "artifact.put": {"effect": "write", "repeatability": _ONCE},
    "state.set": {"effect": "write", "repeatability": _ONCE},
    "notify": {"effect": "send", "repeatability": _ONCE},
    "emit": {"effect": "send", "repeatability": _ONCE},
    "answer": {"effect": "send", "repeatability": _ONCE},
}


def texts_of(kind: str, name: str) -> dict[str, Any]:
    """Description, example and effect of the built-in block ``name`` of
    ``kind`` (``trigger`` or ``action``); empty where there are none."""
    table = TRIGGER_TEXTS if kind == "trigger" else STEP_TEXTS
    out = copy.deepcopy(table.get(name, {}))
    if kind == "action":
        out.update(EFFECTS.get(name, {}))
    return out
