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
        ("docx_fill", "data"): (
            "Inhalte",
            "Contents",
            "Die Werte für die Platzhalter der Vorlage, unter deren Namen.",
            "The values for the placeholders of the template, under their names.",
        ),
        ("cited_text", "sections"): (
            "Abschnitte",
            "Sections",
            "Antwort des Modells: je Abschnitt eine Liste von Absätzen mit text und quotes.",
            "Answer of the model: per section a list of paragraphs with text and quotes.",
        ),
        ("cited_text", "passages"): (
            "Fundstellen",
            "Passages",
            "Die Treffer der Suche, die das Modell gelesen hat.",
            "The search hits the model has read.",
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


# The optional settings of the blocks the shipped templates use (FLO-05-A1):
# no field of them is shown by its key.
_PARAMS: Texts = (
    "Parameter",
    "Parameters",
    "Die Werte für die Platzhalter der Anweisung, je Name ein Wert.",
    "The values for the placeholders of the statement, one per name.",
)
_OVERWRITE: Texts = (
    "Überschreiben",
    "Overwrite",
    "Eine vorhandene Datei am Ziel ersetzen; sonst schlägt der Schritt fehl.",
    "Replace a file that is already at the target; otherwise the step fails.",
)
_LIST_SEP = "Je Zeile ein Eintrag."
_LIST_SEP_EN = "One entry per line."

_TEMPLATE: Texts = (
    "Vorlage",
    "Template",
    "Eine Word-Datei (.docx, .dotx) mit Platzhaltern wie {{name}}, aus einem früheren Schritt.",
    "A Word file (.docx, .dotx) with placeholders such as {{name}}, from an earlier step.",
)
_TEMPLATE_CONTENT: Texts = (
    "Vorlage direkt angeben (Base64)",
    "Template given directly (Base64)",
    "Die Vorlage als Base64-Text, wenn sie nicht als Datei vorliegt.",
    "The template as Base64 text when it is not at hand as a file.",
)

OPTIONAL_TEXTS: dict[str, dict[tuple[str, str], Texts]] = {
    "docs": {
        ("csv_write", "columns"): (
            "Spalten",
            "Columns",
            f"Welche Spalten in welcher Reihenfolge; leer = alle der ersten Zeile. {_LIST_SEP}",
            f"Which columns in which order; empty = all of the first row. {_LIST_SEP_EN}",
        ),
        ("csv_write", "delimiter"): (
            "Trennzeichen",
            "Delimiter",
            "Das Zeichen zwischen den Spalten; leer = Semikolon.",
            "The character between the columns; empty = semicolon.",
        ),
        ("csv_write", "encoding"): (
            "Zeichensatz",
            "Character set",
            "Wie eine Tabellenkalkulation die Datei liest; UTF-8 passt meistens.",
            "How a spreadsheet reads the file; UTF-8 fits in most cases.",
        ),
        ("docx_fields", "artifact"): _TEMPLATE,
        ("docx_fields", "content"): _TEMPLATE_CONTENT,
        ("docx_fill", "artifact"): _TEMPLATE,
        ("docx_fill", "content"): _TEMPLATE_CONTENT,
        ("docx_fill", "language"): (
            "Schreibweise",
            "Way of writing",
            "Wie |money, |number und |date in der Vorlage geschrieben werden; leer = deutsch.",
            "How |money, |number and |date in the template are written; empty = German.",
        ),
        ("docx_fill", "missing"): (
            "Wenn ein Wert fehlt",
            "When a value is missing",
            "Abbrechen (error), leer lassen (empty) oder die Stelle markieren (mark).",
            "Stop (error), leave it empty (empty) or mark the place (mark).",
        ),
        ("cited_text", "order"): (
            "Reihenfolge",
            "Order",
            f"Die Abschnitte, wie sie im Dokument stehen; danach wird nummeriert. {_LIST_SEP}",
            f"The sections as they stand in the document; numbers follow it. {_LIST_SEP_EN}",
        ),
        ("cited_text", "language"): (
            "Sprache",
            "Language",
            "Wie Seiten und fehlende Belege geschrieben werden; leer = deutsch.",
            "How pages and missing sources are written; empty = German.",
        ),
        ("cited_text", "unsupported"): (
            "Absatz ohne Beleg",
            "Paragraph without proof",
            "Abbrechen (error), im Text markieren (mark) oder weglassen (drop).",
            "Stop (error), mark it in the text (mark) or leave it out (drop).",
        ),
        ("pdf_text", "artifact"): (
            "Datei",
            "File",
            "Die PDF-Datei, etwa der Anhang aus einem früheren Schritt.",
            "The PDF file, such as the attachment from an earlier step.",
        ),
        ("pdf_text", "content"): (
            "Inhalt direkt angeben (Base64)",
            "Content given directly (Base64)",
            "Die PDF-Datei als Base64-Text, wenn sie nicht als Datei vorliegt.",
            "The PDF file as Base64 text when it is not at hand as a file.",
        ),
        ("pdf_text", "max_pages"): (
            "Höchstens Seiten",
            "Pages at most",
            "So viele Seiten werden gelesen; der Rest bleibt aus.",
            "This many pages are read; the rest is left out.",
        ),
        ("pdf_text", "allow_empty"): (
            "Leere Seiten zulassen",
            "Allow empty pages",
            "Eine PDF ohne Text (etwa ein Scan) ergibt leeren Text statt eines Fehlers.",
            "A PDF without text (such as a scan) gives empty text instead of an error.",
        ),
    },
    "files": {
        ("new_file", "directory"): (
            "Verzeichnis",
            "Directory",
            "Der Ordner im freigegebenen Verzeichnis, der beobachtet wird; leer = dessen Wurzel.",
            "The folder in the shared directory that is watched; empty = its root.",
        ),
        ("new_file", "pattern"): (
            "Dateinamen",
            "File names",
            "Nur Dateien, deren Name zum Muster passt, etwa *.pdf; leer = alle.",
            "Only files whose name fits the pattern, such as *.pdf; empty = all.",
        ),
        ("new_file", "settle_s"): (
            "Wartezeit in Sekunden",
            "Waiting time in seconds",
            "So lange darf sich eine Datei nicht mehr ändern, bevor sie gemeldet wird.",
            "How long a file must stay unchanged before it is reported.",
        ),
        ("read_file", "as_text"): (
            "Auch als Text",
            "Also as text",
            "Gibt den Inhalt einer kleinen Textdatei zusätzlich als Text weiter.",
            "Hands on the content of a small text file as text as well.",
        ),
        ("write_file", "text"): (
            "Text",
            "Text",
            "Der Inhalt der Datei als Text.",
            "The content of the file as text.",
        ),
        ("write_file", "artifact"): (
            "Datei aus einem Schritt",
            "File of a step",
            "Eine Datei aus einem früheren Schritt, etwa ein ausgefülltes Dokument.",
            "A file of an earlier step, such as a filled document.",
        ),
        ("write_file", "content_base64"): (
            "Inhalt (Base64)",
            "Content (Base64)",
            "Der Inhalt einer Datei, die kein Text ist, als Base64-Text.",
            "The content of a file that is no text, as Base64 text.",
        ),
        ("write_file", "overwrite"): _OVERWRITE,
        ("move_file", "overwrite"): _OVERWRITE,
    },
    "mail": {
        ("received", "folder"): (
            "Ordner",
            "Folder",
            "Der Ordner des Postfachs, der beobachtet wird; leer = der Eingangsordner.",
            "The folder of the mailbox that is watched; empty = the incoming folder.",
        ),
        ("received", "start"): (
            "Beim ersten Start",
            "At the first start",
            "Gilt nur einmal, wenn der Ablauf aktiviert wird: Welche Mails, die schon im"
            " Ordner liegen, ihn starten. Danach startet jede neu eingehende Mail einen Lauf.",
            "Applies once, when the workflow is activated: which mails already in the folder"
            " start it. After that every incoming mail starts a run.",
        ),
        ("received", "from"): (
            "Nur von",
            "Only from",
            f"Absender, eine Adresse oder @domain; leer = alle. {_LIST_SEP}",
            f"Senders, an address or @domain; empty = all. {_LIST_SEP_EN}",
        ),
        ("received", "subject_contains"): (
            "Betreff enthält",
            "Subject contains",
            f"Nur Mails, deren Betreff einen dieser Texte enthält. {_LIST_SEP}",
            f"Only mails whose subject holds one of these texts. {_LIST_SEP_EN}",
        ),
        ("received", "with_attachment"): (
            "Nur mit Anhang",
            "Only with attachment",
            "Nur Mails, die einen Anhang haben.",
            "Only mails that have an attachment.",
        ),
        ("received", "skip_automatic"): (
            "Automatische Mails auslassen",
            "Leave out automatic mails",
            "Abwesenheitsnotizen und Zustellberichte starten keinen Lauf.",
            "Out-of-office replies and delivery reports start no run.",
        ),
        ("send", "text"): (
            "Text",
            "Text",
            "Der Inhalt der Mail als einfacher Text.",
            "The content of the mail as plain text.",
        ),
        ("send", "body"): (
            "Inhalt",
            "Body",
            "Wie Text; gilt, wenn Text leer bleibt.",
            "Like text; used when text stays empty.",
        ),
        ("send", "html"): (
            "Inhalt als HTML",
            "Content as HTML",
            "Eine gestaltete Fassung der Mail neben dem Text.",
            "A formatted version of the mail beside the text.",
        ),
        ("send", "cc"): (
            "Kopie an",
            "Copy to",
            f"Weitere Empfänger, die die Mail sichtbar in Kopie bekommen. {_LIST_SEP}",
            f"Further recipients who get a visible copy. {_LIST_SEP_EN}",
        ),
        ("send", "bcc"): (
            "Blindkopie an",
            "Blind copy to",
            f"Empfänger, die die anderen nicht sehen. {_LIST_SEP}",
            f"Recipients the others do not see. {_LIST_SEP_EN}",
        ),
        ("send", "reply_to"): (
            "Antwort an",
            "Reply to",
            "Die Adresse, an die eine Antwort geht, wenn es nicht der Absender sein soll.",
            "The address a reply goes to when it is not to be the sender.",
        ),
        ("send", "in_reply_to"): (
            "Antwort auf",
            "In reply to",
            "Die Kennung der Mail, auf die diese antwortet, damit sie bei der Unterhaltung steht.",
            "The id of the mail this one answers, so it stays in the thread.",
        ),
        ("send", "attachments"): (
            "Anhänge",
            "Attachments",
            "Dateien, die mitgeschickt werden, höchstens 20.",
            "Files sent along, at most 20.",
        ),
    },
    "schedule": {
        ("cron", "business_days_only"): (
            "Nur an Werktagen",
            "Only on work days",
            "Nur an Arbeitstagen des Betriebskalenders, nicht an Feiertagen.",
            "Only on work days of the operating calendar, not on holidays.",
        ),
        ("cron", "calendar"): (
            "Kalender",
            "Calendar",
            "Arbeitstage und Feiertage; Flow füllt ihn aus dem Betriebskalender.",
            "Work days and holidays; Flow fills it from the operating calendar.",
        ),
        ("cron", "catch_up"): (
            "Nach einem Ausfall",
            "After an outage",
            "Verpasste Termine auslassen, nur den letzten oder alle nachholen.",
            "Leave out missed times, catch up only the last one or all.",
        ),
        ("cron", "catch_up_limit"): (
            "Höchstens nachholen",
            "Catch up at most",
            "So viele verpasste Termine werden höchstens nachgeholt.",
            "At most this many missed times are caught up.",
        ),
        ("cron", "grace_s"): (
            "Spielraum in Sekunden",
            "Grace in seconds",
            "So spät darf ein Termin noch starten; danach gilt er als verpasst.",
            "How late a time may still start; after that it counts as missed.",
        ),
    },
    "soap": {
        ("call", "params"): (
            "Parameter",
            "Parameters",
            "Die Werte der Operation, je Name ein Wert.",
            "The values of the operation, one per name.",
        ),
        ("call", "soap_action"): (
            "SOAP-Action",
            "SOAP action",
            "Der Kopf SOAPAction, wenn der Dienst ihn verlangt.",
            "The SOAPAction header when the service asks for it.",
        ),
    },
    "sql": {
        ("query", "params"): _PARAMS,
        ("execute", "params"): _PARAMS,
        ("query", "max_rows"): (
            "Höchstens Zeilen",
            "Rows at most",
            "So viele Zeilen liefert die Abfrage höchstens.",
            "The query returns at most this many rows.",
        ),
        ("query", "export"): (
            "Als Datei weitergeben",
            "Pass on as a file",
            "Große Ergebnisse als Datei statt als Werte weitergeben.",
            "Pass large results on as a file instead of as values.",
        ),
    },
    "webhook": {
        ("receive", "profile"): (
            "Art der Prüfung",
            "Kind of check",
            "Wie Flow prüft, dass die Nachricht vom richtigen Absender kommt.",
            "How Flow checks that the message comes from the right sender.",
        ),
        ("receive", "public_keys"): (
            "Öffentliche Schlüssel",
            "Public keys",
            f"Schlüssel des Absenders bei der Standard-Prüfung mit Signatur. {_LIST_SEP}",
            f"Keys of the sender for the standard check with a signature. {_LIST_SEP_EN}",
        ),
        ("receive", "header"): (
            "Kopf der Signatur",
            "Signature header",
            "Der Kopf, in dem der Absender die Signatur schickt (Prüfung HMAC).",
            "The header the sender puts the signature in (HMAC check).",
        ),
        ("receive", "algorithm"): (
            "Verfahren",
            "Algorithm",
            "Das Hash-Verfahren der Signatur (Prüfung HMAC).",
            "The hash algorithm of the signature (HMAC check).",
        ),
        ("receive", "encoding"): (
            "Schreibweise",
            "Encoding",
            "Wie die Signatur geschrieben ist: hexadezimal oder Base64 (Prüfung HMAC).",
            "How the signature is written: hexadecimal or Base64 (HMAC check).",
        ),
        ("receive", "prefix"): (
            "Vorsatz",
            "Prefix",
            "Text vor der Signatur, etwa sha256= (Prüfung HMAC).",
            "Text before the signature, such as sha256= (HMAC check).",
        ),
        ("receive", "id_header"): (
            "Kopf der Kennung",
            "Id header",
            "Der Kopf mit der Kennung der Nachricht; leer = aus dem Inhalt gebildet.",
            "The header with the id of the message; empty = made from the content.",
        ),
        ("receive", "timestamp_header"): (
            "Kopf der Uhrzeit",
            "Timestamp header",
            "Der Kopf mit der Sendezeit; Nachrichten außerhalb von fünf Minuten zählen nicht.",
            "The header with the sending time; messages outside five minutes do not count.",
        ),
        ("receive", "issuer"): (
            "Aussteller",
            "Issuer",
            "Wer das Token ausstellt (Prüfung mit Anmeldetoken).",
            "Who issues the token (check with a sign-in token).",
        ),
        ("receive", "audience"): (
            "Empfänger des Tokens",
            "Audience",
            "Für wen das Token ausgestellt sein muss (Prüfung mit Anmeldetoken).",
            "Whom the token must be issued for (check with a sign-in token).",
        ),
        ("receive", "subjects"): (
            "Erlaubte Absender",
            "Allowed senders",
            f"Die Konten, deren Token gelten (Prüfung mit Anmeldetoken). {_LIST_SEP}",
            f"The accounts whose tokens count (check with a sign-in token). {_LIST_SEP_EN}",
        ),
        ("receive", "actors"): (
            "Erlaubte Vermittler",
            "Allowed actors",
            f"Dienste, die im Namen eines Absenders senden dürfen. {_LIST_SEP}",
            f"Services that may send on behalf of a sender. {_LIST_SEP_EN}",
        ),
        ("receive", "jwks_url"): (
            "Adresse der Schlüssel",
            "Key address",
            "Wo die Schlüssel des Ausstellers liegen; leer = aus dem Aussteller.",
            "Where the issuer's keys are; empty = from the issuer.",
        ),
        ("receive", "jwks"): (
            "Schlüssel des Ausstellers",
            "Issuer keys",
            "Die Schlüssel des Ausstellers selbst, wenn sie nicht abrufbar sind.",
            "The issuer's keys themselves when they cannot be fetched.",
        ),
        ("receive", "leeway_s"): (
            "Spielraum in Sekunden",
            "Leeway in seconds",
            "So weit dürfen die Uhren von Absender und Flow auseinandergehen.",
            "How far the clocks of sender and Flow may differ.",
        ),
        ("receive", "client_names"): (
            "Namen im Zertifikat",
            "Names in the certificate",
            f"Einer davon muss im Zertifikat des Absenders stehen (Prüfung mTLS). {_LIST_SEP}",
            f"One of them must be in the sender's certificate (mTLS check). {_LIST_SEP_EN}",
        ),
        ("receive", "client_fingerprints"): (
            "Fingerabdrücke",
            "Fingerprints",
            f"SHA-256 der erlaubten Zertifikate (Prüfung mTLS). {_LIST_SEP}",
            f"SHA-256 of the allowed certificates (mTLS check). {_LIST_SEP_EN}",
        ),
        ("receive", "headers"): (
            "Mitgenommene Köpfe",
            "Headers kept",
            f"Nur diese Köpfe der Nachricht kommen in den Lauf. {_LIST_SEP}",
            f"Only these headers of the message reach the run. {_LIST_SEP_EN}",
        ),
        ("receive", "max_body_bytes"): (
            "Höchstgröße in Byte",
            "Largest size in bytes",
            "Größere Nachrichten werden abgelehnt; höchstens 1 MiB.",
            "Larger messages are refused; 1 MiB at most.",
        ),
    },
}


# Labels of what the blocks of the shipped templates pass on (FLO-05-A1):
# the output of an action, the data of a trigger.
OUTPUT_TEXTS: dict[str, dict[tuple[str, str], Texts]] = {
    "docs": {
        ("csv_write", "text"): (
            "Inhalt",
            "Content",
            "Die Tabelle als Text.",
            "The table as text.",
        ),
        ("csv_write", "content_base64"): (
            "Inhalt (Base64)",
            "Content (Base64)",
            "Die Tabelle als Base64-Text, wenn der Zeichensatz kein Text ist.",
            "The table as Base64 text when the character set is no text.",
        ),
        ("csv_write", "row_count"): (
            "Anzahl Zeilen",
            "Number of rows",
            "Wie viele Zeilen die Tabelle hat.",
            "How many rows the table has.",
        ),
        ("docx_fields", "schema"): (
            "Felder",
            "Fields",
            "Welche Werte die Vorlage braucht, als Beschreibung für ein Formular.",
            "Which values the template needs, as a description for a form.",
        ),
        ("docx_fields", "names"): (
            "Namen",
            "Names",
            "Die Namen der obersten Ebene.",
            "The names on the top level.",
        ),
        ("docx_fill", "artifact"): (
            "Dokument",
            "Document",
            "Das ausgefüllte Word-Dokument als Datei für die nächsten Schritte.",
            "The filled Word document as a file for the next steps.",
        ),
        ("docx_fill", "missing"): (
            "Fehlende Werte",
            "Missing values",
            "Platzhalter, für die kein Wert da war.",
            "Placeholders without a value.",
        ),
        ("cited_text", "texts"): (
            "Texte",
            "Texts",
            "Je Abschnitt der Text mit Nummern wie [1].",
            "Per section the text with numbers such as [1].",
        ),
        ("cited_text", "plain"): (
            "Texte ohne Nummern",
            "Texts without numbers",
            "Je Abschnitt nur die belegten Absätze, ohne Nummern und Vermerke.",
            "Per section the paragraphs with proof alone, without numbers and marks.",
        ),
        ("cited_text", "sources"): (
            "Fundorte",
            "References",
            "Die Fundorte mit Nummer, Titel und Seiten.",
            "The references with number, title and pages.",
        ),
        ("cited_text", "unsupported"): (
            "Ohne Beleg",
            "Without proof",
            "Absätze, deren Zitat oder Zahl nicht in den Fundstellen steht.",
            "Paragraphs whose quotation or figure does not stand in the passages.",
        ),
        ("cited_text", "supported"): (
            "Belegte Absätze",
            "Paragraphs with proof",
            "Wie viele Absätze einen gefundenen Beleg haben.",
            "How many paragraphs have a quotation that was found.",
        ),
        ("cited_text", "paragraphs"): (
            "Absätze",
            "Paragraphs",
            "Wie viele Absätze geprüft wurden.",
            "How many paragraphs were checked.",
        ),
        ("pdf_text", "pages"): (
            "Text je Seite",
            "Text per page",
            "Der Text jeder gelesenen Seite.",
            "The text of every page read.",
        ),
        ("pdf_text", "page_count"): (
            "Anzahl Seiten",
            "Number of pages",
            "Wie viele Seiten die PDF-Datei hat.",
            "How many pages the PDF file has.",
        ),
        ("pdf_text", "truncated"): (
            "Gekürzt",
            "Cut short",
            "Ja, wenn nicht alle Seiten gelesen wurden.",
            "Yes when not all pages were read.",
        ),
    },
    "files": {
        ("new_file", "path"): (
            "Pfad",
            "Path",
            "Pfad der neuen Datei im freigegebenen Verzeichnis.",
            "Path of the new file in the shared directory.",
        ),
        ("new_file", "size"): (
            "Größe in Byte",
            "Size in bytes",
            "Wie groß die Datei ist.",
            "How large the file is.",
        ),
        ("new_file", "mtime_ns"): (
            "Geändert",
            "Changed",
            "Wann die Datei zuletzt geändert wurde.",
            "When the file was last changed.",
        ),
        ("read_file", "artifact"): (
            "Datei",
            "File",
            "Die gelesene Datei für die nächsten Schritte.",
            "The file that was read, for the next steps.",
        ),
        ("read_file", "path"): (
            "Pfad",
            "Path",
            "Pfad der gelesenen Datei.",
            "Path of the file read.",
        ),
        ("read_file", "link"): (
            "Link zur Datei",
            "Link to the file",
            "Adresse der Datei im Browser, wenn die Verbindung die Web-Adresse des Ordners "
            "kennt; sonst der Pfad.",
            "Address of the file in a browser when the connection knows the web address of "
            "the folder; else the path.",
        ),
        ("write_file", "link"): (
            "Link zur Datei",
            "Link to the file",
            "Adresse der Datei im Browser, wenn die Verbindung die Web-Adresse des Ordners "
            "kennt; sonst der Pfad.",
            "Address of the file in a browser when the connection knows the web address of "
            "the folder; else the path.",
        ),
        ("move_file", "link"): (
            "Link zur Datei",
            "Link to the file",
            "Adresse der Datei im Browser, wenn die Verbindung die Web-Adresse des Ordners "
            "kennt; sonst der Pfad.",
            "Address of the file in a browser when the connection knows the web address of "
            "the folder; else the path.",
        ),
        ("read_file", "size"): (
            "Größe in Byte",
            "Size in bytes",
            "Wie groß die Datei ist.",
            "How large the file is.",
        ),
        ("read_file", "media_type"): (
            "Dateityp",
            "File type",
            "Der Typ der Datei, etwa application/pdf.",
            "The type of the file, such as application/pdf.",
        ),
        ("read_file", "text"): (
            "Text",
            "Text",
            "Der Inhalt als Text, wenn das eingeschaltet ist.",
            "The content as text when that is switched on.",
        ),
        ("write_file", "path"): (
            "Pfad",
            "Path",
            "Pfad der geschriebenen Datei.",
            "Path of the file written.",
        ),
        ("write_file", "size"): (
            "Größe in Byte",
            "Size in bytes",
            "Wie groß die Datei ist.",
            "How large the file is.",
        ),
        ("write_file", "sha256"): (
            "Prüfsumme",
            "Checksum",
            "SHA-256 des Inhalts.",
            "SHA-256 of the content.",
        ),
        ("move_file", "from"): (
            "Bisheriger Pfad",
            "Former path",
            "Wo die Datei vorher lag.",
            "Where the file was before.",
        ),
        ("move_file", "path"): (
            "Neuer Pfad",
            "New path",
            "Wo die Datei jetzt liegt.",
            "Where the file is now.",
        ),
        ("move_file", "size"): (
            "Größe in Byte",
            "Size in bytes",
            "Wie groß die Datei ist.",
            "How large the file is.",
        ),
        ("move_file", "sha256"): (
            "Prüfsumme",
            "Checksum",
            "SHA-256 des Inhalts.",
            "SHA-256 of the content.",
        ),
    },
    "mail": {
        ("received", "ref"): (
            "Verweis auf die Mail",
            "Reference to the mail",
            "Damit ein späterer Schritt die Mail verschiebt oder einen Anhang holt.",
            "So a later step moves the mail or fetches an attachment.",
        ),
        ("received", "message_id"): (
            "Kennung der Mail",
            "Id of the mail",
            "Die Message-ID, wie der Absender sie vergeben hat.",
            "The message id as the sender gave it.",
        ),
        ("received", "thread_id"): (
            "Kennung der Unterhaltung",
            "Id of the thread",
            "Gleich für alle Mails einer Unterhaltung.",
            "The same for all mails of a conversation.",
        ),
        ("received", "in_reply_to"): (
            "Antwort auf",
            "In reply to",
            "Die Kennung der Mail, auf die diese antwortet.",
            "The id of the mail this one answers.",
        ),
        ("received", "from"): (
            "Absender",
            "Sender",
            "Die Adresse des Absenders.",
            "The address of the sender.",
        ),
        ("received", "from_name"): (
            "Name des Absenders",
            "Name of the sender",
            "Der Name, den der Absender angibt.",
            "The name the sender gives.",
        ),
        ("received", "to"): (
            "Empfänger",
            "Recipients",
            "Die Adressen, an die die Mail ging.",
            "The addresses the mail went to.",
        ),
        ("received", "cc"): (
            "Kopie an",
            "Copy to",
            "Die Adressen in Kopie.",
            "The addresses in copy.",
        ),
        ("received", "subject"): (
            "Betreff",
            "Subject",
            "Der Betreff der Mail.",
            "The subject of the mail.",
        ),
        ("received", "date"): (
            "Datum",
            "Date",
            "Wann die Mail gesendet wurde.",
            "When the mail was sent.",
        ),
        ("received", "text"): (
            "Text",
            "Text",
            "Der Text der Mail.",
            "The text of the mail.",
        ),
        ("received", "text_truncated"): (
            "Text gekürzt",
            "Text cut short",
            "Ja, wenn der Text zu lang war und gekürzt wurde.",
            "Yes when the text was too long and cut short.",
        ),
        ("received", "attachments"): (
            "Anhänge",
            "Attachments",
            "Name, Art und Größe jedes Anhangs.",
            "Name, kind and size of every attachment.",
        ),
        ("received", "auto_submitted"): (
            "Automatische Mail",
            "Automatic mail",
            "Ja bei Abwesenheitsnotiz oder Zustellbericht.",
            "Yes for an out-of-office reply or a delivery report.",
        ),
        ("send", "message_id"): (
            "Kennung der Mail",
            "Id of the mail",
            "Die Message-ID der gesendeten Mail.",
            "The message id of the mail sent.",
        ),
        ("send", "accepted"): (
            "Angenommen für",
            "Accepted for",
            "Die Empfänger, die der Mailserver angenommen hat.",
            "The recipients the mail server accepted.",
        ),
        ("move", "folder"): (
            "Ordner",
            "Folder",
            "Der Ordner, in dem die Mail jetzt liegt.",
            "The folder the mail is in now.",
        ),
        ("move", "moved"): (
            "Verschoben",
            "Moved",
            "Ja, wenn die Mail verschoben wurde.",
            "Yes when the mail was moved.",
        ),
        ("attachment", "artifact"): (
            "Datei",
            "File",
            "Der Anhang als Datei für spätere Schritte.",
            "The attachment as a file for later steps.",
        ),
        ("attachment", "name"): (
            "Dateiname",
            "File name",
            "Der Name des Anhangs.",
            "The name of the attachment.",
        ),
        ("attachment", "content_type"): (
            "Art der Datei",
            "Kind of file",
            "Etwa application/pdf.",
            "Such as application/pdf.",
        ),
    },
    "schedule": {
        ("cron", "scheduled"): (
            "Geplanter Zeitpunkt",
            "Scheduled time",
            "Der Termin, zu dem der Lauf startet.",
            "The time the run starts for.",
        ),
        ("cron", "local"): (
            "Ortszeit",
            "Local time",
            "Der Termin in der Zeitzone des Zeitplans.",
            "The time in the time zone of the schedule.",
        ),
    },
    "soap": {
        ("call", "operation"): (
            "Operation",
            "Operation",
            "Die aufgerufene Operation.",
            "The operation called.",
        ),
        ("call", "result"): (
            "Ergebnis",
            "Result",
            "Die Antwort des Dienstes.",
            "The answer of the service.",
        ),
    },
    "sql": {
        ("query", "rows"): (
            "Zeilen",
            "Rows",
            "Die gelesenen Zeilen.",
            "The rows read.",
        ),
        ("query", "row_count"): (
            "Anzahl Zeilen",
            "Number of rows",
            "Wie viele Zeilen gelesen wurden.",
            "How many rows were read.",
        ),
        ("query", "truncated"): (
            "Gekürzt",
            "Cut short",
            "Ja, wenn es mehr Zeilen gab als geliefert.",
            "Yes when there were more rows than returned.",
        ),
        ("query", "pages"): (
            "Dateien",
            "Files",
            "Die Zeilen als Dateien, wenn sie als Datei weitergegeben werden.",
            "The rows as files when they are passed on as files.",
        ),
        ("execute", "rows"): (
            "Zeilen",
            "Rows",
            "Zeilen, die die Anweisung zurückgibt.",
            "Rows the statement returns.",
        ),
        ("execute", "row_count"): (
            "Anzahl Zeilen",
            "Number of rows",
            "Wie viele Zeilen die Anweisung geändert hat.",
            "How many rows the statement changed.",
        ),
    },
    "webhook": {
        ("receive", "body"): (
            "Inhalt",
            "Body",
            "Der Inhalt der Nachricht.",
            "The body of the message.",
        ),
        ("receive", "body_artifact"): (
            "Inhalt als Datei",
            "Body as a file",
            "Ein großer Inhalt als Datei.",
            "A large body as a file.",
        ),
        ("receive", "content_type"): (
            "Art des Inhalts",
            "Kind of body",
            "Etwa application/json.",
            "Such as application/json.",
        ),
        ("receive", "headers"): (
            "Köpfe",
            "Headers",
            "Die mitgenommenen Köpfe der Nachricht.",
            "The headers of the message kept.",
        ),
        ("receive", "query"): (
            "Parameter der Adresse",
            "Address parameters",
            "Die mitgenommenen Parameter hinter dem ?.",
            "The parameters after the ? kept.",
        ),
        ("receive", "form"): (
            "Formularfelder",
            "Form fields",
            "Die Felder eines gesendeten Formulars.",
            "The fields of a form sent.",
        ),
        ("receive", "caller"): (
            "Geprüfter Absender",
            "Checked sender",
            "Was die Prüfung mit Anmeldetoken über den Absender belegt.",
            "What the check with a sign-in token proves of the sender.",
        ),
    },
}

# Optional settings rarely set: behind "n weitere Angaben" in the editor
# (``x-level: more``) although the block has no default for them.
# (block name, setting) -> the words of each value of a choice, in the order
# of its enum, German and English. Technical values (an encoding, a method)
# are shown as they are and have no entry.
ChoiceTexts = tuple[tuple[str, ...], tuple[str, ...]]

CHOICE_TEXTS: dict[str, dict[tuple[str, str], ChoiceTexts]] = {
    "mail": {
        ("received", "start"): (
            (
                "Nur Mails, die ab jetzt eingehen",
                "Alle ungelesenen Mails im Ordner",
                "Alle Mails im Ordner",
            ),
            (
                "Only mails that arrive from now on",
                "All unread mails in the folder",
                "All mails in the folder",
            ),
        ),
    },
    "schedule": {
        ("cron", "catch_up"): (
            (
                "Verpasste Termine auslassen",
                "Nur den letzten verpassten nachholen",
                "Alle verpassten nachholen",
            ),
            (
                "Skip missed times",
                "Catch up only the latest missed one",
                "Catch up all missed ones",
            ),
        ),
    },
    "docs": {
        ("docx_fill", "language"): (("Deutsch", "Englisch"), ("German", "English")),
        ("docx_fill", "missing"): (
            ("Abbrechen mit Fehler", "Leer lassen", "Sichtbar markieren"),
            ("Stop with an error", "Leave empty", "Mark visibly"),
        ),
        ("cited_text", "language"): (("Deutsch", "Englisch"), ("German", "English")),
        ("cited_text", "unsupported"): (
            ("Abbrechen mit Fehler", "Sichtbar markieren", "Weglassen"),
            ("Stop with an error", "Mark visibly", "Leave out"),
        ),
    },
    "modbus": {
        **{
            (block, "table"): (
                ("Halteregister", "Eingangsregister", "Spule (Ausgang)", "Digitaler Eingang"),
                ("Holding register", "Input register", "Coil (output)", "Discrete input"),
            )
            for block in ("registers", "read")
        },
        ("write", "table"): (
            ("Halteregister", "Spule (Ausgang)"),
            ("Holding register", "Coil (output)"),
        ),
        **{
            (block, "word_order"): (
                ("Höherwertiges Wort zuerst", "Niederwertiges Wort zuerst"),
                ("High word first", "Low word first"),
            )
            for block in ("registers", "read", "write")
        },
    },
    "mqtt": {
        ("message", "event_id"): (
            ("Beim Empfang vergeben", "Aus dem Inhalt berechnet", "Aus einem Feld der Nachricht"),
            ("Assigned at receipt", "Computed from the content", "From a field of the message"),
        ),
    },
    "webhook": {
        ("receive", "profile"): (
            (
                "Standard Webhooks (signiert)",
                "Eigene Signatur (HMAC)",
                "Anmeldung (OIDC)",
                "Zertifikat (mTLS)",
            ),
            (
                "Standard Webhooks (signed)",
                "Own signature (HMAC)",
                "Sign-in (OIDC)",
                "Certificate (mTLS)",
            ),
        ),
    },
}


RARE: dict[str, frozenset[tuple[str, str]]] = {
    "mail": frozenset(
        ("send", name) for name in ("cc", "bcc", "reply_to", "in_reply_to", "html", "body")
    ),
    "webhook": frozenset(
        ("receive", name)
        for name in (
            "public_keys",
            "header",
            "algorithm",
            "encoding",
            "prefix",
            "id_header",
            "timestamp_header",
            "issuer",
            "audience",
            "subjects",
            "actors",
            "jwks_url",
            "jwks",
            "leeway_s",
            "client_names",
            "client_fingerprints",
            "headers",
            "max_body_bytes",
        )
    ),
}


def with_texts(manifest: dict[str, Any]) -> dict[str, Any]:
    """``manifest`` with label and help at the settings named in ``TEXTS``."""
    out = copy.deepcopy(manifest)
    provider = str(out["metadata"]["name"])
    spec = out["spec"]
    blocks = {str(t["name"]): t.get("config_schema", {}) for t in spec.get("triggers", [])} | {
        str(a["name"]): a.get("input_schema", {}) for a in spec.get("actions", [])
    }
    optional = OPTIONAL_TEXTS.get(provider, {})
    for (block, setting), (label_de, label_en, help_de, help_en) in (
        TEXTS.get(provider, {}) | optional
    ).items():
        if block not in blocks:
            continue
        props = blocks[block]["properties"]
        # An optional setting a stand-in of the provider does not have is passed over.
        if (block, setting) in optional and setting not in props:
            continue
        # A copy: a manifest may share one schema between several settings.
        prop = props[setting] = dict(props[setting])
        prop["x-title"] = {"de": label_de, "en": label_en}
        prop["x-description"] = {"de": help_de, "en": help_en}
        if (block, setting) in RARE.get(provider, frozenset()):
            prop["x-level"] = "more"
    for (block, setting), (words_de, words_en) in CHOICE_TEXTS.get(provider, {}).items():
        if block not in blocks or setting not in blocks[block]["properties"]:
            continue
        props = blocks[block]["properties"]
        prop = props[setting] = dict(props[setting])
        if len(words_de) != len(prop["enum"]) or len(words_en) != len(prop["enum"]):
            raise ValueError(
                f"choice words of {provider}/{block}/{setting} do not match its values"
            )
        prop["x-enum-titles"] = {"de": list(words_de), "en": list(words_en)}
    _with_output_texts(spec, OUTPUT_TEXTS.get(provider, {}))
    # The order of the settings as written here: the catalogue is stored as
    # jsonb, which keeps no key order, and the form shows "x-order" first.
    for schema in blocks.values():
        if isinstance(schema.get("properties"), dict) and schema["properties"]:
            schema["x-order"] = list(schema["properties"])
    return out


def _with_output_texts(spec: dict[str, Any], texts: dict[tuple[str, str], Texts]) -> None:
    """Label and help at what a block passes on: the output of an action,
    the data of each event of a trigger. A field a stand-in does not have
    is passed over."""
    schemas: list[tuple[str, dict[str, Any]]] = [
        (str(a["name"]), a) for a in spec.get("actions", []) if "output_schema" in a
    ]
    for trigger in spec.get("triggers", []):
        events = trigger.get("events", [])
        schemas += [(str(trigger["name"]), e) for e in events if "data_schema" in e]
    for block, holder in schemas:
        key = "output_schema" if "output_schema" in holder else "data_schema"
        if not any(name == block for name, _ in texts) or "properties" not in holder[key]:
            continue
        schema = holder[key] = dict(holder[key])
        props = schema["properties"] = dict(schema["properties"])
        for (name, setting), (label_de, label_en, help_de, help_en) in texts.items():
            if name != block or setting not in props:
                continue
            prop = props[setting] = dict(props[setting])
            prop["x-title"] = {"de": label_de, "en": label_en}
            prop["x-description"] = {"de": help_de, "en": help_en}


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
        "docx_fields": _block(
            (
                "Zeigt, welche Werte eine Word-Vorlage braucht.",
                "Shows which values a Word template needs.",
            ),
            (
                "Die Angebotsvorlage braucht einen Kunden und eine Summe.",
                "The offer template needs a customer and a total.",
            ),
            {"artifact": {"ref": "art-4711"}},
            {
                "schema": {
                    "type": "object",
                    "properties": {"kunde": {"type": "string"}, "summe": {"type": "number"}},
                    "required": ["kunde", "summe"],
                },
                "names": ["kunde", "summe"],
            },
        ),
        "docx_fill": _block(
            (
                "Füllt eine Word-Vorlage mit Werten und gibt das Dokument als Datei weiter.",
                "Fills a Word template with values and hands the document on as a file.",
            ),
            (
                "Aus der Angebotsvorlage wird ein Angebot für die Muster GmbH.",
                "The offer template becomes an offer for Muster GmbH.",
            ),
            {
                "artifact": {"ref": "art-4711"},
                "data": {
                    "kunde": "Muster GmbH",
                    "positionen": [{"text": "Beratung", "preis": 1250}],
                    "summe": 1250,
                },
            },
            {
                "artifact": {
                    "ref": "art-4712",
                    "sha256": "sha256:9f2c…",
                    "size": 18432,
                    "media_type": (
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                    ),
                },
                "missing": [],
            },
        ),
        "cited_text": _block(
            (
                "Prüft, ob die Zitate und Zahlen eines vom Modell geschriebenen Textes in den"
                " Fundstellen stehen, und nummeriert die Belege.",
                "Checks that the quotations and figures of a text a model wrote stand in the"
                " passages, and numbers the references.",
            ),
            (
                "Die Leistungsbeschreibung nennt die Laufzeit mit Verweis auf den Rahmenvertrag.",
                "The scope of work states the term with a reference to the framework contract.",
            ),
            {
                "sections": {
                    "leistung": [
                        {
                            "text": "Der Vertrag läuft zwei Jahre.",
                            "quotes": ["Mindestlaufzeit von 24 Monaten"],
                        }
                    ]
                },
                "passages": [
                    {
                        "payload": {
                            "text": "Es gilt eine Mindestlaufzeit von 24 Monaten.",
                            "title": "Rahmenvertrag",
                            "source": "vertraege/rahmenvertrag.pdf",
                        },
                        "page_start": 3,
                        "page_end": 3,
                    }
                ],
            },
            {
                "texts": {"leistung": "Der Vertrag läuft zwei Jahre. [1]"},
                "sources": [
                    {
                        "number": 1,
                        "title": "Rahmenvertrag",
                        "pages": "S. 3",
                        "label": "Rahmenvertrag, S. 3",
                        "source": "vertraege/rahmenvertrag.pdf",
                    }
                ],
                "unsupported": [],
                "supported": 1,
                "paragraphs": 1,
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
