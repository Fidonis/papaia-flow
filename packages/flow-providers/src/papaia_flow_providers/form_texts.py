"""Labels and help texts of the settings of the shipped blocks (FLO-05-A1).

The editor builds a block's form from its settings schema and takes label
and help from ``x-title`` and ``x-description`` (``{de, en}``). Every
required setting of a shipped trigger or action has both here; the manifest
of each provider is passed through :func:`with_texts`, which fails on a text
for a setting a block of the manifest does not have, so the table cannot
drift from it. A block the manifest does not ship (the stand-in of ``sql``
has no ``execute``) is passed over.
"""

from __future__ import annotations

import copy
from typing import Any

# (block name, setting) -> label de, label en, help de, help en
Texts = tuple[str, str, str, str]

_STATEMENT: Texts = (
    "SQL-Anweisung",
    "SQL statement",
    "Die Anweisung mit Platzhaltern für Werte; Werte stehen unter Parameter.",
    "The statement with placeholders for values; values go under parameters.",
)
_TABLE: Texts = (
    "Bereich",
    "Area",
    "Welche Art von Registern gelesen oder geschrieben wird.",
    "Which kind of registers is read or written.",
)
_ADDRESS: Texts = (
    "Adresse",
    "Address",
    "Nummer des ersten Registers.",
    "Number of the first register.",
)
_MESSAGE: Texts = (
    "Nachricht",
    "Message",
    "Die Mail, wie ein früherer Schritt sie geliefert hat.",
    "The mail as an earlier step delivered it.",
)
_TOPIC: Texts = (
    "Thema",
    "Topic",
    "Das Thema der Nachricht beim Nachrichtenvermittler.",
    "The topic of the message at the broker.",
)

TEXTS: dict[str, dict[tuple[str, str], Texts]] = {
    "docs": {
        ("csv_read", "delimiter"): (
            "Trennzeichen",
            "Delimiter",
            "Leer = erkennen (; vor , vor Tab vor |). Eine Komma-Datei mit gleich vielen ; "
            "in jeder Zeile wird dabei falsch geteilt; für bekannte Quellen angeben.",
            "Empty = detect (; before , before tab before |). A comma file with the same "
            "number of ; in every row is split wrongly then; set it for known sources.",
        ),
        ("csv_write", "rows"): (
            "Zeilen",
            "Rows",
            "Die Zeilen der Tabelle, z. B. das Ergebnis eines früheren Schritts.",
            "The rows of the table, for example the result of an earlier step.",
        ),
    },
    "files": {
        ("write_file", "path"): (
            "Datei",
            "File",
            "Pfad der Datei im freigegebenen Verzeichnis.",
            "Path of the file in the shared directory.",
        ),
        ("move_file", "from"): (
            "Von",
            "From",
            "Pfad der Datei, die verschoben wird.",
            "Path of the file that is moved.",
        ),
        ("move_file", "to"): (
            "Nach",
            "To",
            "Neuer Pfad der Datei.",
            "New path of the file.",
        ),
        ("read_file", "path"): (
            "Datei",
            "File",
            "Pfad der Datei im freigegebenen Verzeichnis, etwa der Pfad aus dem Auslöser.",
            "Path of the file in the shared directory, such as the path from the trigger.",
        ),
        ("new_file", "subfolders"): (
            "Mit Unterordnern",
            "With subfolders",
            "Auch Dateien in Unterordnern melden, bis zehn Ebenen tief.",
            "Also report files in subfolders, up to ten levels down.",
        ),
        ("new_file", "exclude"): (
            "Auslassen",
            "Leave out",
            "Muster für Dateinamen (*.tmp); mit / am Ende ein Unterordner samt Inhalt (archiv/).",
            "Patterns of file names (*.tmp); ending in / a subfolder with its content (archiv/).",
        ),
    },
    "http": {
        ("request", "method"): (
            "Art der Anfrage",
            "Kind of request",
            "Ob Daten angelegt, ersetzt, geändert oder gelöscht werden.",
            "Whether data is created, replaced, changed or deleted.",
        ),
        ("event", "id"): (
            "Kennung",
            "Identifier",
            "Eindeutige Kennung des Ereignisses.",
            "Unique identifier of the event.",
        ),
        ("event", "type"): (
            "Art",
            "Kind",
            "Art des Ereignisses, wie der Empfänger sie erwartet.",
            "Kind of the event as the receiver expects it.",
        ),
        ("event", "source"): (
            "Absender",
            "Sender",
            "Woher das Ereignis stammt.",
            "Where the event comes from.",
        ),
        ("event", "data"): (
            "Daten",
            "Data",
            "Die Werte, die das Ereignis mitbringt.",
            "The values the event carries.",
        ),
    },
    "modbus": {
        ("registers", "table"): _TABLE,
        ("registers", "address"): _ADDRESS,
        ("read", "table"): _TABLE,
        ("read", "address"): _ADDRESS,
        ("write", "table"): _TABLE,
        ("write", "address"): _ADDRESS,
        ("write", "values"): (
            "Werte",
            "Values",
            "Die Werte, die in die Register geschrieben werden.",
            "The values written to the registers.",
        ),
    },
    "mail": {
        ("send", "to"): (
            "Empfänger",
            "Recipients",
            "Adressen, an die die Mail geht.",
            "Addresses the mail goes to.",
        ),
        ("send", "subject"): (
            "Betreff",
            "Subject",
            "Kurzer Betreff der Mail.",
            "Short subject of the mail.",
        ),
        ("move", "message"): _MESSAGE,
        ("move", "folder"): (
            "Ordner",
            "Folder",
            "Ordner des Postfachs, in den die Mail kommt.",
            "Folder of the mailbox the mail goes to.",
        ),
        ("attachment", "message"): _MESSAGE,
        ("attachment", "index"): (
            "Anhang Nummer",
            "Attachment number",
            "Welcher Anhang abgerufen wird; der erste hat die Nummer 0.",
            "Which attachment is fetched; the first has the number 0.",
        ),
    },
    "mqtt": {
        ("message", "topic"): _TOPIC,
        ("publish", "topic"): _TOPIC,
        ("publish", "payload"): (
            "Inhalt",
            "Content",
            "Der Inhalt der Nachricht.",
            "The content of the message.",
        ),
    },
    "sql": {
        ("query", "statement"): _STATEMENT,
        ("execute", "statement"): _STATEMENT,
    },
    "schedule": {
        ("cron", "cron"): (
            "Wiederholung",
            "Repetition",
            "Wann der Ablauf startet; das Formular „Zeitplan“ stellt es ein.",
            "When the workflow starts; the schedule form sets it.",
        ),
        ("cron", "timezone"): (
            "Zeitzone",
            "Time zone",
            "In dieser Zeitzone gilt die Uhrzeit, auch über Zeitumstellungen.",
            "The time holds in this time zone, also across clock changes.",
        ),
        ("cron", "every_min"): (
            "Alle … Minuten",
            "Every … minutes",
            "Wiederholt ab der ersten Stunde, solange die Stunde passt; jeden Tag neu.",
            "Repeats from the first hour while the hour fits; afresh each day.",
        ),
    },
    "soap": {
        ("call", "operation"): (
            "Operation",
            "Operation",
            "Name der Operation des Dienstes.",
            "Name of the operation of the service.",
        ),
        ("call", "namespace"): (
            "Namensraum",
            "Namespace",
            "Namensraum der Operation, wie ihn der Dienst beschreibt.",
            "Namespace of the operation as the service describes it.",
        ),
        ("lookup", "operation"): (
            "Operation",
            "Operation",
            "Eine Operation, die die Verbindung als nur lesend führt.",
            "An operation the connection lists as only reading.",
        ),
        ("lookup", "namespace"): (
            "Namensraum",
            "Namespace",
            "Namensraum der Operation, wie ihn der Dienst beschreibt.",
            "Namespace of the operation as the service describes it.",
        ),
    },
    "webhook": {
        ("receive", "path"): (
            "Adresse",
            "Address",
            "Der letzte Teil der Adresse, an die das andere System sendet.",
            "The last part of the address the other system sends to.",
        ),
        ("receive", "query"): (
            "Parameter der Adresse",
            "Address parameters",
            "Nur diese Parameter hinter dem ? kommen in den Lauf; die Signatur deckt sie nicht ab.",
            "Only these parameters after the ? reach the run; the signature does not cover them.",
        ),
    },
}


def with_texts(manifest: dict[str, Any]) -> dict[str, Any]:
    """``manifest`` with label and help at the settings named in ``TEXTS``."""
    out = copy.deepcopy(manifest)
    provider = str(out["metadata"]["name"])
    spec = out["spec"]
    blocks = {str(t["name"]): t.get("config_schema", {}) for t in spec.get("triggers", [])} | {
        str(a["name"]): a.get("input_schema", {}) for a in spec.get("actions", [])
    }
    for (block, setting), (label_de, label_en, help_de, help_en) in TEXTS.get(provider, {}).items():
        if block not in blocks:
            continue
        props = blocks[block]["properties"]
        # A copy: a manifest may share one schema between several settings.
        prop = props[setting] = dict(props[setting])
        prop["x-title"] = {"de": label_de, "en": label_en}
        prop["x-description"] = {"de": help_de, "en": help_en}
    return out


# -- what a block does, with an example ------------------------------------------------
#
# Per shipped block a sentence of what it does (``description``) and an
# example (``example``): a sentence, the settings of a step or trigger of the
# block (``input``) and what it passes on (``output``; for a trigger the data
# a run starts with). The values are sample data of a fictitious company.
# The catalogue serves both beside the block's schemas (the manifest has no
# place for them); a test checks every example against those schemas.

Words = tuple[str, str]


def _block(description: Words, title: Words, input: Any, output: Any) -> dict[str, Any]:
    return {
        "description": {"de": description[0], "en": description[1]},
        "example": {"title": {"de": title[0], "en": title[1]}, "input": input, "output": output},
    }


_INVOICE_MAIL = {
    "ref": "INBOX/4711",
    "message_id": "<4711@lieferant.example>",
    "from": "rechnung@lieferant.example",
    "from_name": "Lieferant GmbH",
    "subject": "Rechnung 4711",
    "text": "Anbei unsere Rechnung 4711.",
    "attachments": [{"index": 0, "name": "rechnung-4711.pdf", "content_type": "application/pdf"}],
}

BLOCK_TEXTS: dict[str, dict[str, dict[str, Any]]] = {
    "mail": {
        "received": _block(
            (
                "Startet den Ablauf, wenn im Postfach eine Mail eingeht, auf Wunsch nur mit "
                "Anhang oder von bestimmten Absendern.",
                "Starts the workflow when a mail comes into the mailbox, if wanted only with "
                "an attachment or from given senders.",
            ),
            (
                "Eine Rechnung kommt als Mail mit PDF-Anhang.",
                "An invoice comes as a mail with a PDF attachment.",
            ),
            {"folder": "INBOX", "with_attachment": True},
            _INVOICE_MAIL,
        ),
        "send": _block(
            (
                "Schickt eine Mail, auf Wunsch mit Anhängen.",
                "Sends a mail, with attachments if wanted.",
            ),
            (
                "Der Lieferant bekommt eine Eingangsbestätigung.",
                "The supplier gets a receipt.",
            ),
            {
                "to": ["rechnung@lieferant.example"],
                "subject": "Ihre Rechnung 4711 ist eingegangen",
                "text": "Vielen Dank, wir bearbeiten die Rechnung.",
            },
            {"message_id": "<a1b2@muster.example>", "accepted": ["rechnung@lieferant.example"]},
        ),
        "move": _block(
            (
                "Verschiebt eine Mail in einen anderen Ordner des Postfachs.",
                "Moves a mail into another folder of the mailbox.",
            ),
            (
                "Die bearbeitete Rechnungsmail kommt in den Ordner „Erledigt“.",
                "The handled invoice mail goes into the folder “Done”.",
            ),
            {"message": "${trigger.data.ref}", "folder": "Erledigt"},
            {"moved": True, "folder": "Erledigt"},
        ),
        "attachment": _block(
            (
                "Ruft einen Anhang einer Mail als Datei ab, für spätere Schritte.",
                "Fetches an attachment of a mail as a file, for later steps.",
            ),
            (
                "Der erste Anhang der Rechnungsmail wird abgerufen.",
                "The first attachment of the invoice mail is fetched.",
            ),
            {"message": "${trigger.data.ref}", "index": 0},
            {
                "name": "rechnung-4711.pdf",
                "content_type": "application/pdf",
                "artifact": {
                    "ref": "art-4711",
                    "sha256": "5e884898da280471",
                    "size": 48213,
                    "media_type": "application/pdf",
                },
            },
        ),
    },
    "sql": {
        "query": _block(
            (
                "Liest Zeilen aus einer Datenbank mit einer SQL-Abfrage.",
                "Reads rows from a database with an SQL query.",
            ),
            (
                "Die offenen Bestellungen eines Lieferanten werden gelesen.",
                "The open orders of a supplier are read.",
            ),
            {
                "statement": "SELECT nummer, betrag FROM bestellungen WHERE lieferant = :lieferant",
                "params": {"lieferant": "${trigger.data.from}"},
            },
            {"rows": [{"nummer": "B-17", "betrag": 1250}], "row_count": 1, "truncated": False},
        ),
        "execute": _block(
            (
                "Ändert Daten in einer Datenbank mit einer SQL-Anweisung.",
                "Changes data in a database with an SQL statement.",
            ),
            (
                "Die Rechnung wird in der Buchhaltungstabelle eingetragen.",
                "The invoice is entered into the accounting table.",
            ),
            {
                "statement": "INSERT INTO rechnungen (nummer, betrag) VALUES (:nummer, :betrag)",
                "params": {"nummer": "4711", "betrag": 1250},
            },
            {"row_count": 1},
        ),
    },
    "schedule": {
        "cron": _block(
            (
                "Startet den Ablauf zu festen Zeiten, etwa jeden Werktag um 8 Uhr.",
                "Starts the workflow at fixed times, for example every working day at 8.",
            ),
            (
                "Jeden Werktag um 8 Uhr wird der Tagesbericht erstellt.",
                "Every working day at 8 the daily report is made.",
            ),
            {"cron": "0 8 * * 1-5", "timezone": "Europe/Berlin"},
            {"scheduled": "2027-01-04T07:00:00Z", "local": "2027-01-04T08:00:00+01:00"},
        ),
    },
    "webhook": {
        "receive": _block(
            (
                "Startet den Ablauf, wenn ein anderes System Daten an eine eigene Adresse schickt.",
                "Starts the workflow when another system sends data to an address of its own.",
            ),
            (
                "Der Webshop meldet eine neue Bestellung.",
                "The web shop reports a new order.",
            ),
            {"path": "shop-orders", "profile": "hmac"},
            {
                "content_type": "application/json",
                "body": {"type": "order.created", "order_id": "B-2026-0815"},
            },
        ),
    },
    "files": {
        "new_file": _block(
            (
                "Startet den Ablauf, wenn in einem freigegebenen Verzeichnis eine neue Datei "
                "liegt.",
                "Starts the workflow when a new file lies in a shared directory.",
            ),
            (
                "Eine gescannte Rechnung landet im Eingangsordner.",
                "A scanned invoice lands in the incoming folder.",
            ),
            {"directory": "eingang", "pattern": "*.pdf"},
            {"path": "eingang/scan-0815.pdf", "size": 48213, "mtime_ns": 1798012800000000000},
        ),
        "move_file": _block(
            (
                "Verschiebt eine Datei im freigegebenen Verzeichnis.",
                "Moves a file in the shared directory.",
            ),
            (
                "Die bearbeitete Rechnung kommt ins Archiv.",
                "The handled invoice goes into the archive.",
            ),
            {"from": "${trigger.data.path}", "to": "archiv/scan-0815.pdf"},
            {"from": "eingang/scan-0815.pdf", "path": "archiv/scan-0815.pdf", "size": 48213},
        ),
        "write_file": _block(
            (
                "Schreibt einen Text oder Inhalt als Datei ins freigegebene Verzeichnis.",
                "Writes a text or content as a file into the shared directory.",
            ),
            (
                "Der Tagesbericht wird als Textdatei abgelegt.",
                "The daily report is stored as a text file.",
            ),
            {"path": "berichte/2027-01-04.txt", "text": "3 Rechnungen gebucht."},
            {"path": "berichte/2027-01-04.txt", "size": 21},
        ),
    },
    "docs": {
        "csv_write": _block(
            (
                "Macht aus Zeilen eine CSV-Datei, etwa für eine Tabellenkalkulation.",
                "Turns rows into a CSV file, for example for a spreadsheet.",
            ),
            (
                "Die gebuchten Rechnungen werden als CSV ausgegeben.",
                "The booked invoices are put out as CSV.",
            ),
            {"rows": [{"nummer": "4711", "betrag": 1250}], "delimiter": ";"},
            {"text": "nummer;betrag\r\n4711;1250\r\n", "row_count": 1},
        ),
        "pdf_text": _block(
            (
                "Liest den Text einer PDF-Datei, Seite für Seite.",
                "Reads the text of a PDF file, page by page.",
            ),
            (
                "Aus einer PDF-Rechnung mit drei Seiten wird der Text je Seite.",
                "A PDF invoice with three pages becomes the text of each page.",
            ),
            {"artifact": {"ref": "art-4711"}, "max_pages": 10},
            {
                "pages": ["Rechnung Nr. 4711 …", "Positionen …", "Summe 1.250,00 EUR"],
                "page_count": 3,
                "truncated": False,
            },
        ),
    },
    "soap": {
        "call": _block(
            (
                "Ruft eine Operation eines SOAP-Dienstes auf, etwa eines älteren Fachsystems.",
                "Calls an operation of a SOAP service, for example of an older business system.",
            ),
            (
                "Im Altsystem wird der Stand eines Auftrags abgefragt.",
                "The state of an order is asked in the legacy system.",
            ),
            {
                "operation": "GetOrderStatus",
                "namespace": "urn:muster:orders",
                "params": {"orderId": "B-2026-0815"},
            },
            {"operation": "GetOrderStatus", "result": {"status": "shipped"}},
        ),
    },
}


def block_texts(provider: str, block: str) -> dict[str, Any]:
    """Description and example of the shipped block ``block`` of ``provider``;
    empty where there are none. A copy: the catalogue may change it."""
    return copy.deepcopy(BLOCK_TEXTS.get(provider, {}).get(block, {}))
