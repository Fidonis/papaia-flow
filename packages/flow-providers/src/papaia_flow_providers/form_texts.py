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
