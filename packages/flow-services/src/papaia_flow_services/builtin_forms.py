"""Settings forms of the built-in blocks for the editor (FL-04 no. 6, FLO-05-A1).

The catalogue serves a settings schema for every block; for a provider or a
link it is the manifest's ``input_schema`` or ``config_schema``. A built-in
block keeps its settings on the step itself, so its form schema lists the
step's own fields that a person sets in the standard view, each with a label
and a help text in German and English. The definition schema stays the
control: every field named here is a field of the block there, with the same
or a narrower type, and the check of ``POST /workflows/validate`` and of a
submission applies it on the server.

Fields a person cannot type as plain values carry a widget for the console:

* ``principals``: a person, a group or a role (``{"persons": [..]}``,
  ``{"groups": [..]}``, ``{"roles": [..]}``; addendum to ADR 0077);
* ``pairs``: named values, one name and one value per row;
* ``duration``: a number with a unit (``5m``, ``2h``, ``3d``, ``8bd``);
* ``reference``: a value taken from the trigger or an earlier step with the
  value picker;
* ``json``: a nested value written as JSON (schemas, test cases, escalation
  stages), checked by the console before it is applied.

:data:`EXPERT_FIELDS` adds the remaining fields of each step, so every field
the engine reads on a step can be set; they are optional and the console
shows them under "Weitere Einstellungen". ``x-level: main`` puts an optional
field into the first part of the form (``llm.prompt``).

:data:`OUTPUT_FORMS` is what a built-in step passes on to later steps.

Nested step lists (``steps``, branches, cases) are the canvas's and have no
field here.
"""

from __future__ import annotations

from typing import Any

from papaia_flow_definition.schema import (
    ANSWER_MEDIA_TYPES,
    BATCH_PARALLEL_MAX,
    BATCH_SIZE_MAX,
    IDENTITY_MODES,
    LLM_MAX_TOKENS,
    MAX_REPEAT,
    TOOL_ROUNDS_MAX,
)

# Where the settings of a built-in block live: on the step itself.
SETTINGS_ON_STEP = "step"

Text = tuple[str, str, str, str]  # label de, label en, help de, help en


def _texts(texts: Text) -> dict[str, Any]:
    label_de, label_en, help_de, help_en = texts
    return {
        "x-title": {"de": label_de, "en": label_en},
        "x-description": {"de": help_de, "en": help_en},
    }


def _text(texts: Text, **extra: Any) -> dict[str, Any]:
    return {"type": "string", **extra, **_texts(texts)}


def _int(texts: Text, minimum: int, maximum: int | None = None) -> dict[str, Any]:
    bounds = {"minimum": minimum} | ({} if maximum is None else {"maximum": maximum})
    return {"type": "integer", **bounds, **_texts(texts)}


def _bool(texts: Text, **extra: Any) -> dict[str, Any]:
    return {"type": "boolean", **extra, **_texts(texts)}


def _choice(
    texts: Text, values: tuple[str, ...], de: tuple[str, ...], en: tuple[str, ...]
) -> dict[str, Any]:
    titles = {"de": list(de), "en": list(en)}
    return {"enum": list(values), "x-enum-titles": titles, **_texts(texts)}


def _widget(name: str, texts: Text, kind: str) -> dict[str, Any]:
    """``kind``: the JSON type of the value, empty when any value fits."""
    typed = {"type": kind} if kind else {}
    return {**typed, "x-widget": name, **_texts(texts)}


def _form(properties: dict[str, dict[str, Any]], required: tuple[str, ...] = ()) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        out["required"] = list(required)
    return out


_ITEMS = (
    "Elemente",
    "Items",
    "Die Liste, deren Elemente nacheinander bearbeitet werden. Wählen Sie einen Wert aus.",
    "The list whose items are handled one by one. Pick a value.",
)
_DUE = (
    "Frist",
    "Due in",
    "Wie lange die Personen Zeit für ihre Entscheidung haben.",
    "How long the persons have for their decision.",
)
_SCOPE = _choice(
    (
        "Gültig für",
        "Valid for",
        "Ob der Wert nur in diesem Ablauf oder im ganzen Ordner gilt.",
        "Whether the value holds for this workflow only or for the whole folder.",
    ),
    ("workflow", "folder"),
    ("diesen Ablauf", "den Ordner"),
    ("this workflow", "the folder"),
)
_KEY = _text(
    (
        "Name des Werts",
        "Name of the value",
        "Unter diesem Namen wird der Wert gespeichert.",
        "The value is kept under this name.",
    ),
    maxLength=200,
)

# What the company keeps in the memory of the platform goes along with the call
# (ADR 0219). The editor switches it on for a new step; no `default` here,
# because a step without the setting has it off.
_COMPANY_MEMORY = _bool(
    (
        "Firmenwissen mitgeben",
        "Use company knowledge",
        "Das Modell kennt dann, was Ihr Unternehmen im Gedächtnis der Plattform festgehalten hat."
        " Schalten Sie es aus, wenn das Ergebnis nach außen geht.",
        "The model then knows what your company keeps in the memory of the platform."
        " Switch it off when the result goes to people outside.",
    ),
    **{"x-level": "main"},
)

TRIGGER_FORMS: dict[str, dict[str, Any]] = {
    # Built-in triggers take no settings in the standard view: a form's fields
    # are built in the form block (FL-04 no. 11), the others start by a call
    # (``webhook``: a person's call with their token, ADR 0169).
    "manual": _form({}),
    "api": _form({}),
    "mcp": _form({}),
    "form": _form({}),
    "workflow": _form({}),
    "webhook": _form({}),
}

STEP_FORMS: dict[str, dict[str, Any]] = {
    "switch": _form({}),
    "for": _form(
        {
            "items": _widget("reference", _ITEMS, ""),
            "max_parallel": _int(
                (
                    "Gleichzeitig höchstens",
                    "At most at once",
                    "Wie viele Elemente gleichzeitig bearbeitet werden dürfen.",
                    "How many items may be handled at the same time.",
                ),
                1,
            ),
        },
        ("items",),
    ),
    "repeat": _form(
        {
            "until": _widget(
                "reference",
                (
                    "Fertig, wenn",
                    "Done when",
                    "Ein Ja/Nein-Wert; ist er „ja“, endet die Wiederholung.",
                    "A yes/no value; when it is yes the repetition ends.",
                ),
                "",
            ),
            "max": _int(
                (
                    "Höchstens so oft",
                    "At most this often",
                    "Nach so vielen Durchläufen endet die Wiederholung in jedem Fall.",
                    "The repetition ends after this many rounds in any case.",
                ),
                1,
                MAX_REPEAT,
            ),
        },
        ("until", "max"),
    ),
    "parallel": _form(
        {
            "join": _choice(
                (
                    "Weiter, wenn",
                    "Continue when",
                    "Ob alle Zweige oder der erste fertige Zweig den Ablauf fortsetzen.",
                    "Whether all branches or the first branch done continue the workflow.",
                ),
                ("all", "any"),
                ("alle Zweige fertig sind", "ein Zweig fertig ist"),
                ("all branches are done", "one branch is done"),
            )
        }
    ),
    "try": _form({}),
    "block": _form(
        {
            "as": _choice(
                (
                    "Handelt als",
                    "Acts as",
                    "Mit wessen Rechten die Schritte des Abschnitts handeln.",
                    "With whose rights the steps of the section act.",
                ),
                IDENTITY_MODES,
                ("Dienstkonto", "startende Person", "entscheidende Person", "Eigentümerin"),
                ("service account", "starting person", "deciding person", "owner"),
            )
        }
    ),
    "batch": _form(
        {
            "items": _widget("reference", _ITEMS, ""),
            "size": _int(
                (
                    "Zeilen je Paket",
                    "Rows per chunk",
                    "Wie viele Zeilen ein Paket umfasst.",
                    "How many rows one chunk holds.",
                ),
                1,
                BATCH_SIZE_MAX,
            ),
            "parallel": _int(
                (
                    "Pakete gleichzeitig",
                    "Chunks at once",
                    "Wie viele Pakete gleichzeitig bearbeitet werden.",
                    "How many chunks are handled at the same time.",
                ),
                1,
                BATCH_PARALLEL_MAX,
            ),
            "max_errors": _int(
                (
                    "Erlaubte Fehler",
                    "Errors allowed",
                    "Nach so vielen fehlerhaften Zeilen bricht der Stapel ab.",
                    "The batch stops after this many rows with an error.",
                ),
                0,
            ),
        },
        ("items",),
    ),
    "wait": _form(
        {
            "duration": _widget(
                "duration",
                (
                    "Dauer",
                    "Duration",
                    "So lange wartet der Ablauf, bevor er weitergeht.",
                    "The workflow waits this long before it continues.",
                ),
                "string",
            )
        },
    ),
    "wait_signal": _form(
        {
            "signal": _text(
                (
                    "Signal",
                    "Signal",
                    "Name des Signals, auf das der Ablauf wartet.",
                    "Name of the signal the workflow waits for.",
                ),
                pattern=r"^[a-z][a-z0-9_-]{0,62}$",
            ),
            "correlation": _widget(
                "reference",
                (
                    "Zuordnung",
                    "Correlation",
                    "Der Wert, an dem das Signal diesem Lauf zugeordnet wird.",
                    "The value by which the signal finds this run.",
                ),
                "",
            ),
        },
        ("signal", "correlation"),
    ),
    "subflow": _form(
        {
            "workflow": _text(
                (
                    "Ablauf",
                    "Workflow",
                    "Kurzname des Ablaufs, der als Teil dieses Ablaufs läuft.",
                    "Short name of the workflow that runs as part of this one.",
                ),
                pattern=r"^[a-z][a-z0-9-]{0,62}$",
            ),
            "channel": _text(
                (
                    "Freigabekanal",
                    "Release channel",
                    "Aus welchem Kanal der Installation die Version kommt, z. B. stable.",
                    "The channel of the installation the version comes from, for example stable.",
                ),
                pattern=r"^[a-z][a-z0-9-]{0,62}$",
            ),
        },
        ("workflow", "channel"),
    ),
    "validate": _form(
        {
            "input": _widget(
                "reference",
                (
                    "Zu prüfender Wert",
                    "Value to check",
                    "Der Wert, der gegen die Regeln geprüft wird.",
                    "The value that is checked against the rules.",
                ),
                "",
            ),
            "schema": _widget(
                "reference",
                (
                    "Regeln",
                    "Rules",
                    "Die Beschreibung, der der Wert entsprechen muss.",
                    "The description the value has to meet.",
                ),
                "",
            ),
            "on_reject": _choice(
                (
                    "Bei Abweichung",
                    "When it does not match",
                    "Was geschieht, wenn der Wert die Regeln nicht erfüllt.",
                    "What happens when the value does not meet the rules.",
                ),
                ("approval", "fail"),
                ("eine Person entscheidet", "Lauf scheitert"),
                ("a person decides", "the run fails"),
            ),
        },
        ("input", "schema", "on_reject"),
    ),
    "end": _form(
        {
            "outcome": _choice(
                (
                    "Ergebnis",
                    "Outcome",
                    "Mit welchem Ergebnis der Lauf hier endet.",
                    "The outcome the run ends with here.",
                ),
                ("succeeded", "skipped", "failed"),
                ("erfolgreich", "übersprungen", "gescheitert"),
                ("succeeded", "skipped", "failed"),
            ),
            "message": _text(
                (
                    "Meldung",
                    "Message",
                    "Warum der Lauf hier scheitert; steht beim Lauf. Werte einfügen geht.",
                    "Why the run fails here; shown with the run. Values can be inserted.",
                ),
                maxLength=1000,
            ),
        },
        ("outcome",),
    ),
    "set": _form(
        {
            "values": _widget(
                "pairs",
                (
                    "Werte",
                    "Values",
                    "Je Zeile ein Name und sein Wert; spätere Schritte lesen sie unter dem Namen.",
                    "One name and its value per row; later steps read them by the name.",
                ),
                "object",
            )
        },
        ("values",),
    ),
    "transform": _form(
        {
            "output": _widget(
                "reference",
                (
                    "Ergebnis",
                    "Result",
                    "Der Wert, den dieser Schritt weitergibt.",
                    "The value this step passes on.",
                ),
                "",
            )
        },
        ("output",),
    ),
    "data": _form(
        {
            "input": _widget(
                "reference",
                (
                    "Liste",
                    "List",
                    "Die Liste, auf die die Schritte unten angewendet werden.",
                    "The list the operations below work on.",
                ),
                "",
            ),
            "ops": _widget(
                "json",
                (
                    "Arbeitsschritte",
                    "Operations",
                    "Der Reihe nach: filter, sort, limit, dedupe, group, split, pick, join,"
                    " compare. In einem Ausdruck ist item das Element, um das es gerade geht.",
                    "In order: filter, sort, limit, dedupe, group, split, pick, join, compare."
                    " In an expression, item is the element at hand.",
                ),
                "array",
            ),
        },
        ("input", "ops"),
    ),
    "mcp": _form(
        {
            "server": _text(
                (
                    "Funktionsdienst",
                    "Function service",
                    "Name des angebundenen Funktionsdienstes.",
                    "Name of the connected function service.",
                ),
                maxLength=200,
            ),
            "tool": _text(
                (
                    "Funktion",
                    "Function",
                    "Name der Funktion, die aufgerufen wird.",
                    "Name of the function that is called.",
                ),
                maxLength=200,
            ),
        },
        ("server", "tool"),
    ),
    "llm": _form(
        {
            "model": _text(
                (
                    "Modell",
                    "Model",
                    "Name des Modells aus der Liste der Installation.",
                    "Name of the language model from the list of the installation.",
                ),
                maxLength=200,
            ),
            "prompt": _text(
                (
                    "Auftrag",
                    "Instruction",
                    "Was das Modell tun soll; Werte fügen Sie mit der Werteauswahl ein.",
                    "What the model is to do; insert values with the value picker.",
                ),
                maxLength=20000,
                **{"x-level": "main"},
            ),
            "system": _text(
                (
                    "Rahmen",
                    "Frame",
                    "Feste Vorgaben für jede Antwort des Modells.",
                    "Fixed rules for every answer of the model.",
                ),
                maxLength=20000,
            ),
            "company_memory": _COMPANY_MEMORY,
            "max_tokens": _int(
                (
                    "Länge der Antwort",
                    "Length of the answer",
                    "Höchstzahl der Wortteile der Antwort.",
                    "Largest number of tokens of the answer.",
                ),
                1,
                LLM_MAX_TOKENS,
            ),
        },
        ("model",),
    ),
    "llm.tools": _form(
        {
            "model": _text(
                (
                    "Modell",
                    "Model",
                    "Name des Modells aus der Liste der Installation.",
                    "Name of the language model from the list of the installation.",
                ),
                maxLength=200,
            ),
            "prompt": _text(
                (
                    "Auftrag",
                    "Instruction",
                    "Was das Modell mit den Funktionen erledigen soll.",
                    "What the model is to do with the functions.",
                ),
                maxLength=20000,
                **{"x-level": "main"},
            ),
            "system": _text(
                (
                    "Rahmen",
                    "Frame",
                    "Feste Vorgaben für jede Runde des Modells.",
                    "Fixed rules for every round of the model.",
                ),
                maxLength=20000,
            ),
            "company_memory": _COMPANY_MEMORY,
            "max_rounds": _int(
                (
                    "Runden",
                    "Rounds",
                    "Höchstzahl der Runden; danach scheitert der Schritt mit dem Verlauf.",
                    "Largest number of rounds; after it the step fails with the transcript.",
                ),
                1,
                TOOL_ROUNDS_MAX,
            ),
            "max_tokens": _int(
                (
                    "Länge einer Antwort",
                    "Length of an answer",
                    "Höchstzahl der Wortteile je Runde.",
                    "Largest number of tokens per round.",
                ),
                1,
                LLM_MAX_TOKENS,
            ),
            "max_total_tokens": _int(
                (
                    "Budget aller Runden",
                    "Budget of all rounds",
                    "Höchstzahl der Wortteile aller Runden zusammen, Auftrag und Antworten;"
                    " danach scheitert der Schritt mit dem Verlauf.",
                    "Largest number of tokens of all rounds together, prompts and answers;"
                    " after it the step fails with the transcript.",
                ),
                1,
                LLM_MAX_TOKENS * TOOL_ROUNDS_MAX,
            ),
            "tools": _widget(
                "json",
                (
                    "Funktionen",
                    "Functions",
                    "Die feste Liste: je Funktion Name, Typ, Wirkung, feste Felder und die"
                    " Form der Argumente. Das Modell wählt nur daraus.",
                    "The fixed list: per function name, type, effect, fixed fields and the shape"
                    " of the arguments. The model chooses only from it.",
                ),
                "array",
            ),
            "assignees": _widget(
                "principals",
                (
                    "Wer Schreibendes freigibt",
                    "Who approves writing calls",
                    "Eine Funktion, die schreibt oder sendet, wird erst nach dieser Freigabe"
                    " aufgerufen.",
                    "A function that writes or sends is called only after this approval.",
                ),
                "object",
            ),
        },
        ("model", "prompt", "tools"),
    ),
    "approval": _form(
        {
            "assignees": _widget(
                "principals",
                (
                    "Wer entscheidet",
                    "Who decides",
                    "Eine Person, eine Gruppe des Verzeichnisses oder eine Rolle von Flow, die"
                    " über den Schritt entscheidet. Eine Rolle ist nie eine Gruppe gleichen"
                    " Namens.",
                    "A person, a group of the directory or a role of Flow that decides on the"
                    " step. A role is never a group of the same name.",
                ),
                "object",
            ),
            # What the person decides on (#123 follow-up): each row a label and
            # its value, values from the trigger or earlier steps inserted.
            "details": _widget(
                "pairs",
                (
                    "Angaben für die Entscheidung",
                    "Details for the decision",
                    "Je Zeile eine Bezeichnung und ihr Wert, etwa Name und Zeitraum aus dem"
                    " Antrag. Die entscheidende Person sieht sie in ihrer Aufgabe.",
                    "One label and its value per row, for example the name and dates from the"
                    " request. The deciding person sees them in the task.",
                ),
                "object",
            ),
            "outcomes": {
                "type": "array",
                "items": {"type": "string", "pattern": r"^[a-z][a-z0-9_-]{0,62}$"},
                "minItems": 1,
                "default": ["approve", "reject"],
                **_texts(
                    (
                        "Mögliche Entscheidungen",
                        "Possible decisions",
                        "Die Antworten, zwischen denen die Person wählt, durch Komma getrennt,"
                        " etwa „Genehmigen, Ablehnen, Rückfrage“. Eigene Wörter speichert Flow"
                        " klein und ohne Umlaute (rueckfrage).",
                        "The answers the person chooses from, separated by commas, such as"
                        ' "Approve, Reject, Query". Flow stores words of its own in small'
                        " letters (query).",
                    )
                ),
            },
            "quorum": _int(
                (
                    "Nötige Zustimmungen",
                    "Approvals needed",
                    "Wie viele Personen zustimmen müssen.",
                    "How many persons have to approve.",
                ),
                1,
            ),
            "due": _widget("duration", _DUE, "string"),
            # The block 'Studio-App' (FL-24, FLO-37-A6): the console offers
            # only the apps Studio answers for the person; standalone the
            # field is locked and the check refuses it.
            "studio_app": _widget(
                "studio_app",
                (
                    "Studio-App",
                    "Studio app",
                    "Die App in papaia Studio, in der die Person entscheidet. Zur Wahl stehen"
                    " nur Apps, die Sie in Studio nutzen dürfen.",
                    "The app in papaia Studio in which the person decides. Only apps you may"
                    " use in Studio are offered.",
                ),
                "object",
            ),
        },
        ("assignees", "outcomes"),
    ),
    "notify": _form(
        {
            "to": _widget(
                "principals",
                (
                    "Empfänger",
                    "Recipients",
                    "Eine Person, eine Gruppe des Verzeichnisses oder eine Rolle von Flow, die"
                    " benachrichtigt wird.",
                    "A person, a group of the directory or a role of Flow that is notified.",
                ),
                "object",
            ),
            "text": _text(
                (
                    "Nachricht",
                    "Message",
                    "Der Text der Benachrichtigung; Werte fügen Sie mit der Werteauswahl ein.",
                    "The text of the notification; insert values with the value picker.",
                ),
                maxLength=4000,
            ),
            "subject": _text(
                (
                    "Betreff",
                    "Subject",
                    "Kurzer Betreff der Benachrichtigung.",
                    "Short subject of the notification.",
                ),
                maxLength=200,
            ),
            "urgency": _choice(
                (
                    "Dringlichkeit",
                    "Urgency",
                    "Wie dringend die Benachrichtigung ist.",
                    "How urgent the notification is.",
                ),
                ("info", "action", "urgent"),
                ("zur Information", "Handlung nötig", "dringend"),
                ("for information", "action needed", "urgent"),
            ),
            "on_undeliverable": _choice(
                (
                    "Wenn nicht zustellbar",
                    "When undeliverable",
                    "Ob der Lauf weitergeht, wenn die Nachricht niemanden erreicht.",
                    "Whether the run goes on when the message reaches nobody.",
                ),
                ("continue", "fail"),
                ("weiter", "Lauf scheitert"),
                ("continue", "the run fails"),
            ),
        },
        ("to", "text"),
    ),
    "artifact.put": _form(
        {
            "content": _text(
                (
                    "Inhalt",
                    "Content",
                    "Was in der Datei steht; Werte fügen Sie mit der Werteauswahl ein.",
                    "What the file holds; insert values with the value picker.",
                ),
                maxLength=20000,
            ),
            "name": _text(
                (
                    "Dateiname",
                    "File name",
                    "Name, unter dem die Datei beim Lauf abgelegt wird.",
                    "Name under which the file is kept with the run.",
                ),
                maxLength=200,
            ),
            "media_type": _choice(
                (
                    "Art des Inhalts",
                    "Kind of content",
                    "Ob die Datei Text oder strukturierte Daten enthält.",
                    "Whether the file holds text or structured data.",
                ),
                ("text/plain", "application/json"),
                ("Text", "strukturierte Daten"),
                ("text", "structured data"),
            ),
        },
        ("content",),
    ),
    "artifact.get": _form(
        {
            "ref": _widget(
                "reference",
                (
                    "Datei",
                    "File",
                    "Die Datei eines früheren Schritts, die gelesen wird.",
                    "The file of an earlier step that is read.",
                ),
                "string",
            )
        },
        ("ref",),
    ),
    "state.get": _form({"scope": _SCOPE, "key": _KEY}, ("scope", "key")),
    "state.set": _form(
        {
            "scope": _SCOPE,
            "key": _KEY,
            "value": _text(
                (
                    "Wert",
                    "Value",
                    "Der Wert, der gespeichert wird.",
                    "The value that is kept.",
                ),
                maxLength=4000,
            ),
        },
        ("scope", "key", "value"),
    ),
    "emit": _form(
        {
            "event_type": _text(
                (
                    "Art des Ereignisses",
                    "Kind of event",
                    "Kleingeschriebene Wörter mit Punkten, z. B. antrag.entschieden.",
                    "Lower-case words with dots, for example request.decided.",
                ),
                pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)*$",
                maxLength=100,
            ),
            "data": _widget(
                "reference",
                (
                    "Daten",
                    "Data",
                    "Die Werte, die das Ereignis mitbringt.",
                    "The values the event carries.",
                ),
                "",
            ),
            "subject": _text(
                (
                    "Betrifft",
                    "Concerns",
                    "Worauf sich das Ereignis bezieht, z. B. eine Antragsnummer.",
                    "What the event is about, for example a request number.",
                ),
                maxLength=200,
            ),
        },
        ("event_type", "data"),
    ),
    "answer": _form(
        {
            "media_type": _choice(
                (
                    "Art der Antwort",
                    "Kind of answer",
                    "Ob die Antwort Text oder strukturierte Daten ist.",
                    "Whether the answer is text or structured data.",
                ),
                ANSWER_MEDIA_TYPES,
                ("strukturierte Daten", "Text"),
                ("structured data", "text"),
            ),
            "body": _widget(
                "reference",
                (
                    "Inhalt der Antwort",
                    "Content of the answer",
                    "Der Wert, den der Absender als Antwort erhält.",
                    "The value the caller gets as the answer.",
                ),
                "",
            ),
        }
    ),
}


def _json(texts: Text, kind: str = "") -> dict[str, Any]:
    return _widget("json", texts, kind)


# The fields not asked for in the standard view, by step: optional, shown under
# the expert settings. The definition schema checks each value on the server.
EXPERT_FIELDS: dict[str, dict[str, dict[str, Any]]] = {
    "block": {
        "of": _text(
            (
                "Im Namen des Schritts",
                "On behalf of the step",
                "Bei „Person, die freigegeben hat“: die Freigabe, deren Person gemeint ist.",
                "With “approver”: the approval whose person is meant.",
            ),
            pattern=r"^[a-z][a-z0-9_-]{0,62}$",
        )
    },
    "wait": {
        "until": _widget(
            "reference",
            (
                "Bis zum Zeitpunkt",
                "Until the time",
                "Statt einer Dauer: der Zeitpunkt, bis zu dem der Ablauf wartet.",
                "Instead of a duration: the time the workflow waits for.",
            ),
            "string",
        )
    },
    "wait_signal": {
        "signals": {
            "type": "array",
            "items": {"type": "string", "pattern": r"^[a-z][a-z0-9_-]{0,62}$"},
            **_texts(
                (
                    "Eines von mehreren Signalen",
                    "One of several signals",
                    "Statt eines Signals: 2 bis 16 Namen mit Komma; das erste gewinnt.",
                    "Instead of one signal: two to 16 names, separated by commas; the first wins.",
                )
            ),
        }
    },
    "subflow": {
        "input": _widget(
            "pairs",
            (
                "Eingaben",
                "Inputs",
                "Je Zeile ein Name und sein Wert, die der Unterablauf als Daten erhält.",
                "One name and its value per row that the subflow gets as its data.",
            ),
            "object",
        ),
        "digest": _text(
            (
                "Feste Fassung",
                "Fixed version",
                "Prüfsumme einer freigegebenen Fassung; leer heißt: die aktuelle des Kanals.",
                "Checksum of a released version; empty means the channel's current one.",
            ),
            pattern=r"^sha256:[0-9a-f]{64}$",
        ),
    },
    "validate": {
        "rules": {
            "type": "array",
            "items": {"type": "string"},
            **_texts(
                (
                    "Zusätzliche Bedingungen",
                    "Further conditions",
                    "Ausdrücke, die alle zutreffen müssen, durch Komma getrennt.",
                    "Expressions that must all hold, separated by commas.",
                )
            ),
        },
        "review": _json(
            (
                "Prüfung durch Personen",
                "Review by persons",
                "Wer bei einer Abweichung entscheidet, bis wann und mit welcher Eskalation.",
                "Who decides on a mismatch, by when and with which escalation.",
            ),
            "object",
        ),
    },
    "transform": {
        "input": _widget(
            "reference",
            (
                "Ausgangswert",
                "Starting value",
                "Der Wert, den das Ergebnis umformt; im Ergebnis heißt er input.",
                "The value the result reshapes; in the result it is called input.",
            ),
            "",
        )
    },
    "mcp": {
        "input": _widget(
            "pairs",
            (
                "Argumente",
                "Arguments",
                "Je Zeile ein Name und sein Wert für die Funktion.",
                "One name and its value per row for the function.",
            ),
            "object",
        ),
        "allow": {
            "type": "array",
            "items": {"type": "string"},
            **_texts(
                (
                    "Erlaubte Funktionen",
                    "Allowed functions",
                    "Nur diese Funktionen darf der Schritt aufrufen, durch Komma getrennt.",
                    "The step may call only these functions, separated by commas.",
                )
            ),
        },
    },
    "llm": {
        "input": _widget(
            "pairs",
            (
                "Daten für die Anweisung",
                "Data for the prompt",
                "Je Zeile ein Name und sein Wert; die Anweisung liest sie als input.<Name>.",
                "One name and its value per row; the prompt reads them as input.<name>.",
            ),
            "object",
        ),
        "output_schema": _json(
            (
                "Form der Antwort",
                "Shape of the answer",
                "JSON-Schema, dem die Antwort entsprechen muss; sonst scheitert der Schritt.",
                "JSON schema the answer has to meet; otherwise the step fails.",
            ),
            "object",
        ),
        "tests": _json(
            (
                "Testfälle",
                "Test cases",
                "Fälle mit Eingabe und Erwartung vor der Freigabe; Anteil, der bestehen muss.",
                "Cases with input and expectation before release; share that must pass.",
            ),
            "object",
        ),
    },
    "approval": {
        "form": _json(
            (
                "Eigenes Formular",
                "Own form",
                "Felder, die die Person beim Entscheiden ausfüllt (JSON-Schema, Startwerte).",
                "Fields the person fills in when deciding, as a JSON schema with initial values.",
            ),
            "object",
        ),
        "escalation": _json(
            (
                "Eskalation",
                "Escalation",
                "Stufen nach einer Zeit: erinnern, Personen hinzunehmen oder neu zuweisen.",
                "Stages after a time: remind, add persons or reassign.",
            ),
            "array",
        ),
    },
    "notify": {
        "channel": _text(
            (
                "Kanal",
                "Channel",
                "Ein eingerichteter Zustellweg; leer heißt: der übliche.",
                "A configured way of delivery; empty means the usual one.",
            ),
            pattern=r"^[a-z][a-z0-9_-]{0,62}$",
        )
    },
    "state.set": {
        "expected": _widget(
            "reference",
            (
                "Nur wenn bisher",
                "Only if so far",
                "Der Wert wird nur geschrieben, wenn der gespeicherte noch diesem entspricht.",
                "The value is written only while the kept one still equals this.",
            ),
            "",
        )
    },
    "answer": {
        "status": _int(
            (
                "Statuscode",
                "Status code",
                "200, 201, 202, 204, 400, 404, 409 oder 422; leer heißt 200.",
                "200, 201, 202, 204, 400, 404, 409 or 422; empty means 200.",
            ),
            200,
            422,
        ),
        "headers": _widget(
            "pairs",
            (
                "Kopfzeilen",
                "Headers",
                "content-language, etag, last-modified oder retry-after, je Zeile Name=Wert.",
                "content-language, etag, last-modified or retry-after, name=value per row.",
            ),
            "object",
        ),
    },
}
for _name, _extra in EXPERT_FIELDS.items():
    STEP_FORMS[_name]["properties"].update(_extra)


def form_of(kind: str, name: str) -> dict[str, Any]:
    """The settings schema of the built-in block ``name`` of ``kind``
    (``trigger`` or ``action``)."""
    forms = TRIGGER_FORMS if kind == "trigger" else STEP_FORMS
    return forms[name]


# -- outputs -------------------------------------------------------------------------
#
# What a built-in step hands to later steps under ``steps.<id>.output``, for the
# editor's value picker and the list of a step's outputs. Each schema is taken
# from the code that writes the output, never guessed:
#
# * ``llm``: ``language_model`` (text, data, model, usage);
# * ``llm.tools``: ``planner.Interpreter._llm_tools`` (text, data, rounds,
#   tokens, transcript);
# * ``approval``: ``approvals.Approvals._deliver`` (decision, form, decided_by);
# * ``validate``: ``planner.Interpreter._validate`` (valid, value, approved);
# * ``artifact.put`` / ``artifact.get``: ``run_artifacts``;
# * ``state.get`` / ``state.set``: ``state_store`` (value);
# * ``batch``: ``batches`` (the summary of the batch).
#
# A step whose output has no fixed fields (``transform``, ``data``,
# ``subflow``, ``mcp``, ``wait_signal``) is offered as one whole value. The
# output of ``set`` holds the names of its own ``values``
# (``x-properties-from``). A block without an output (the control blocks,
# ``notify``, ``emit``, ``answer``, ``end``) has none here.


def _out(texts: Text, kind: str = "", **extra: Any) -> dict[str, Any]:
    typed = {"type": kind} if kind else {}
    return {**typed, **extra, **_texts(texts)}


def _outputs(
    properties: dict[str, dict[str, Any]], required: tuple[str, ...] = (), **extra: Any
) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "object", **extra, "properties": properties}
    if required:
        out["required"] = list(required)
    return out


def _whole(texts: Text) -> dict[str, Any]:
    """An output without fixed fields: later steps take it as one value."""
    return _texts(texts)


_MODEL_TEXT = _out(
    (
        "Antwort",
        "Answer",
        "Der Text, mit dem das Modell geantwortet hat.",
        "The text the model answered with.",
    ),
    "string",
    examples=["Die Rechnung stammt von der Muster GmbH."],
)
_MODEL_DATA = _out(
    (
        "Antwort als Daten",
        "Answer as data",
        "Die Antwort in der vorgegebenen Form; leer ohne Vorgabe der Form.",
        "The answer in the shape asked for; empty without such a shape.",
    ),
)
_REF = _out(
    (
        "Kennung der Datei",
        "Identifier of the file",
        "Unter dieser Kennung lesen spätere Schritte die Datei.",
        "Later steps read the file by this identifier.",
    ),
    "string",
)
_SHA = _out(
    ("Prüfsumme", "Checksum", "Die Prüfsumme des Inhalts.", "The checksum of the content."),
    "string",
)
_SIZE = _out(
    ("Größe", "Size", "Die Größe der Datei in Byte.", "The size of the file in bytes."),
    "integer",
    examples=[2048],
)
_MEDIA = _out(
    (
        "Art des Inhalts",
        "Kind of content",
        "Ob die Datei Text oder strukturierte Daten enthält.",
        "Whether the file holds text or structured data.",
    ),
    "string",
    examples=["text/plain"],
)
_FILE = (
    "Datei",
    "File",
    "Die Datei dieses Schritts; spätere Schritte nehmen sie als Ganzes.",
    "The file of this step; later steps take it as a whole.",
)
_STATE_VALUE = _out(
    (
        "Gespeicherter Wert",
        "Kept value",
        "Der Wert, der unter dem Namen gespeichert ist.",
        "The value kept under the name.",
    )
)
_RESULT = ("Ergebnis", "Result")

OUTPUT_FORMS: dict[str, dict[str, Any]] = {
    "llm": _outputs(
        {
            "text": _MODEL_TEXT,
            "data": _MODEL_DATA,
            "model": _out(
                ("Modell", "Model", "Das Modell, das geantwortet hat.", "The model that answered."),
                "string",
            ),
            "usage": _out(
                (
                    "Verbrauch",
                    "Usage",
                    "Wie viele Wortteile Auftrag und Antwort gebraucht haben.",
                    "How many tokens the prompt and the answer used.",
                ),
                "object",
            ),
        }
    ),
    "llm.tools": _outputs(
        {
            "text": _MODEL_TEXT,
            "data": _MODEL_DATA,
            "rounds": _out(
                (
                    "Runden",
                    "Rounds",
                    "Wie viele Runden das Modell gebraucht hat.",
                    "How many rounds the model needed.",
                ),
                "integer",
                examples=[2],
            ),
            "tokens": _out(
                (
                    "Verbrauch",
                    "Usage",
                    "Wie viele Wortteile alle Runden zusammen gebraucht haben.",
                    "How many tokens all rounds used together.",
                ),
                "integer",
            ),
            "transcript": _out(
                (
                    "Funktionsaufrufe",
                    "Function calls",
                    "Die Aufrufe der Funktionen in jeder Runde.",
                    "The calls of the functions in each round.",
                ),
                "array",
            ),
        }
    ),
    "approval": _outputs(
        {
            "decision": _out(
                (
                    "Entscheidung",
                    "Decision",
                    "Die Antwort, die die Personen gewählt haben.",
                    "The answer the persons chose.",
                ),
                "string",
                examples=["approve"],
            ),
            "form": _out(
                (
                    "Angaben im Formular",
                    "Entries of the form",
                    "Was die Person beim Entscheiden ins Formular eingetragen hat.",
                    "What the person entered into the form when deciding.",
                ),
                "object",
            ),
            "decided_by": _out(
                (
                    "Entschieden von",
                    "Decided by",
                    "Die Personen, die so entschieden haben.",
                    "The persons who decided so.",
                ),
                "array",
                items={"type": "string"},
            ),
        },
        ("decision",),
    ),
    "validate": _outputs(
        {
            "valid": _out(
                (
                    "Erfüllt die Regeln",
                    "Meets the rules",
                    "Ja, wenn der Wert die Regeln erfüllt hat.",
                    "Yes when the value met the rules.",
                ),
                "boolean",
            ),
            "value": _out(
                (
                    "Geprüfter Wert",
                    "Checked value",
                    "Der Wert, der geprüft wurde.",
                    "The value that was checked.",
                )
            ),
            "approved": _out(
                (
                    "Von einer Person zugelassen",
                    "Allowed by a person",
                    "Ja, wenn eine Person den abweichenden Wert zugelassen hat.",
                    "Yes when a person allowed the value that did not match.",
                ),
                "boolean",
            ),
        },
        ("valid", "value"),
    ),
    "artifact.put": _outputs(
        {
            "ref": _REF,
            "sha256": _SHA,
            "size": _SIZE,
            "media_type": _MEDIA,
            "expires_at": _out(
                (
                    "Aufbewahrt bis",
                    "Kept until",
                    "Bis dann bleibt die Datei erhalten, wenn kein Schritt sie weitergibt.",
                    "The file is kept until then unless a step passes it on.",
                ),
                "string",
                format="date-time",
            ),
            "name": _out(
                (
                    "Dateiname",
                    "File name",
                    "Der Name, unter dem die Datei abgelegt wurde.",
                    "The name the file was stored under.",
                ),
                "string",
            ),
        },
        ("ref", "sha256", "size", "media_type", "expires_at"),
        **{"x-kind": "file"},
        **_texts(_FILE),
    ),
    "artifact.get": _outputs(
        {
            "ref": _REF,
            "sha256": _SHA,
            "size": _SIZE,
            "media_type": _MEDIA,
            "content": _out(
                (
                    "Inhalt",
                    "Content",
                    "Was in der Datei steht, als Text oder als Daten.",
                    "What the file holds, as text or as data.",
                )
            ),
        },
        ("ref", "sha256", "size", "media_type", "content"),
        **{"x-kind": "file"},
        **_texts(_FILE),
    ),
    # A lookup table also names the folder and version it was read from
    # (state_store._lookup); a stored value has neither.
    "state.get": _outputs(
        {
            "value": _STATE_VALUE,
            "folder": _out(
                (
                    "Ordner der Tabelle",
                    "Folder of the table",
                    "Bei einer Nachschlagetabelle: der Ordner, aus dem sie gelesen wurde.",
                    "For a lookup table: the folder it was read from.",
                ),
                "string",
            ),
            "version": _out(
                (
                    "Version der Tabelle",
                    "Version of the table",
                    "Bei einer Nachschlagetabelle: die freigegebene Version, die gelesen wurde.",
                    "For a lookup table: the approved version that was read.",
                ),
                "integer",
            ),
        },
        ("value",),
    ),
    "state.set": _outputs({"value": _STATE_VALUE}, ("value",)),
    "batch": _outputs(
        {
            "batch_id": _out(
                (
                    "Nummer des Stapels",
                    "Number of the batch",
                    "Unter dieser Nummer steht der Stapel beim Lauf.",
                    "The batch is listed with the run under this number.",
                ),
                "integer",
            ),
            "total": _out(
                (
                    "Zeilen",
                    "Rows",
                    "Wie viele Zeilen der Stapel hatte.",
                    "How many rows the batch had.",
                ),
                "integer",
            ),
            "processed": _out(
                (
                    "Bearbeitet",
                    "Processed",
                    "Wie viele Zeilen ohne Fehler bearbeitet wurden.",
                    "How many rows were handled without an error.",
                ),
                "integer",
            ),
            "failed": _out(
                (
                    "Mit Fehler",
                    "With an error",
                    "Wie viele Zeilen einen Fehler hatten.",
                    "How many rows had an error.",
                ),
                "integer",
            ),
            "skipped": _out(
                (
                    "Ausgelassen",
                    "Skipped",
                    "Wie viele Zeilen nicht mehr bearbeitet wurden.",
                    "How many rows were no longer handled.",
                ),
                "integer",
            ),
            "errors": _out(
                (
                    "Fehler",
                    "Errors",
                    "Die ersten Zeilen mit Fehler, je mit Zeile, Schritt und Fehler.",
                    "The first rows with an error, each with row, step and error.",
                ),
                "array",
            ),
            "errors_more": _out(
                (
                    "Weitere Fehler",
                    "More errors",
                    "Ja, wenn es mehr Fehler gab, als die Liste zeigt.",
                    "Yes when there were more errors than the list shows.",
                ),
                "boolean",
            ),
        },
        ("batch_id", "total", "processed", "failed", "skipped", "errors", "errors_more"),
    ),
    "set": {
        "type": "object",
        # The names of the step's own ``values`` (planner: ``_render(values)``).
        "x-properties-from": "values",
        **_texts(
            (
                "Gesetzte Werte",
                "Values set",
                "Die Werte dieses Schritts unter ihren Namen.",
                "The values of this step under their names.",
            )
        ),
    },
    "transform": _whole(
        (*_RESULT, "Der umgeformte Wert dieses Schritts.", "The reshaped value of this step.")
    ),
    "data": _whole(
        (*_RESULT, "Die bearbeitete Liste dieses Schritts.", "The list this step worked on.")
    ),
    "subflow": _whole(
        (
            *_RESULT,
            "Was der Unterablauf am Ende weitergibt.",
            "What the subflow passes on at its end.",
        )
    ),
    "mcp": _whole((*_RESULT, "Was die Funktion zurückgegeben hat.", "What the function returned.")),
    "wait_signal": _whole(
        (
            "Daten des Signals",
            "Data of the signal",
            "Was mit dem Signal mitgeschickt wurde; bei mehreren Signalen auch dessen Name.",
            "What was sent with the signal; with several signals also its name.",
        )
    ),
}


def output_of(name: str) -> dict[str, Any] | None:
    """The output schema of the built-in step ``name``; None when it has none."""
    return OUTPUT_FORMS.get(name)
