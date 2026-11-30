"""Every expression of the example flows R1 and X1 with the hand-written list of
data paths it reads from `trigger` and `steps` (AR-47, AR-07).

Path notation: dotted fields, constant list indexes as ``[n]``, constant map
keys as fields. A path ends where a non-constant index or a function result
begins. ``has(x.y)`` reads ``x.y``.
"""

from __future__ import annotations

# (where, expression, expected paths)
R1: list[tuple[str, str, set[str]]] = [
    ("spec.concurrency.key", "trigger.data.thread_id", {"trigger.data.thread_id"}),
    ("triggers.mail-in.when", "!trigger.data.auto_submitted", {"trigger.data.auto_submitted"}),
    ("steps.classify.model", "env.default_model", set()),
    ("steps.classify.input.subject", "trigger.data.subject", {"trigger.data.subject"}),
    ("steps.classify.input.body", "trigger.data.text", {"trigger.data.text"}),
    (
        "steps.route.cases[0].when",
        "steps.classify.output.intent == 'spam'",
        {"steps.classify.output.intent"},
    ),
    ("steps.archive.input.message", "trigger.data.ref", {"trigger.data.ref"}),
    ("steps.locate.input.need", "steps.classify.output.need", {"steps.classify.output.need"}),
    ("steps.lookup.when", "size(steps.locate.output.sources) > 0", {"steps.locate.output.sources"}),
    (
        "steps.lookup.server",
        "steps.locate.output.sources[0].access[0].target",
        {"steps.locate.output.sources[0].access[0].target"},
    ),
    (
        "steps.lookup.tool",
        "steps.locate.output.sources[0].access[0].key_tools[0]",
        {"steps.locate.output.sources[0].access[0].key_tools[0]"},
    ),
    ("steps.draft.input.context", "steps.lookup.output", {"steps.lookup.output"}),
    ("steps.release.title", "trigger.data.from", {"trigger.data.from"}),
    ("steps.release.form.initial.draft", "steps.draft.output.text", {"steps.draft.output.text"}),
    (
        "steps.send.when",
        "steps.release.output.decision == 'approved'",
        {"steps.release.output.decision"},
    ),
    ("steps.send.input.in_reply_to", "trigger.data.message_id", {"trigger.data.message_id"}),
    (
        "steps.send.input.body",
        "steps.release.output.form.draft",
        {"steps.release.output.form.draft"},
    ),
    ("steps.feedback.when", "has(steps.lookup.output)", {"steps.lookup.output"}),
    (
        "steps.feedback.input.source_id",
        "steps.locate.output.sources[0].id",
        {"steps.locate.output.sources[0].id"},
    ),
    (
        "steps.feedback.input.outcome",
        "steps.release.output.decision == 'approved' ? 'answered' : 'partial'",
        {"steps.release.output.decision"},
    ),
]

X1: list[tuple[str, str, set[str]]] = [
    (
        "triggers.alarm.when",
        "trigger.data.value == true && trigger.data.status == 'Good'",
        {"trigger.data.value", "trigger.data.status"},
    ),
    ("steps.machine.input.params.n", "trigger.subject", {"trigger.subject"}),
    ("steps.gate.input.raised_at", "trigger.time", {"trigger.time"}),
    ("steps.gate.input.key", "trigger.id", {"trigger.id"}),
    (
        "steps.gate.input.machine_id",
        "steps.machine.output.rows[0].id",
        {"steps.machine.output.rows[0].id"},
    ),
    ("steps.gate.input.hits", "size(steps.machine.output.rows)", {"steps.machine.output.rows"}),
    ("steps.gate.rules[0]", "timestamp(input.raised_at) > now - duration('1h')", set()),
    (
        "steps.ticket.input.params.m",
        "steps.gate.output.machine_id",
        {"steps.gate.output.machine_id"},
    ),
    ("steps.ticket.input.params.t", "steps.gate.output.raised_at", {"steps.gate.output.raised_at"}),
    ("steps.ticket.input.params.k", "steps.gate.output.key", {"steps.gate.output.key"}),
    (
        "steps.tell.text",
        "steps.ticket.output.rowcount > 0 ? 'angelegt' : 'vorhanden'",
        {"steps.ticket.output.rowcount"},
    ),
]

# Extra cases for the path analysis beyond R1/X1 (not part of the threshold).
EXTRA: list[tuple[str, str, set[str]]] = [
    (
        "map-index",
        "trigger.data['subject'] + steps.a.output.x",
        {"trigger.data.subject", "steps.a.output.x"},
    ),
    (
        "dynamic-index",
        "steps.a.output.rows[trigger.data.n].id",
        {"steps.a.output.rows", "trigger.data.n"},
    ),
    ("comprehension", "steps.a.output.rows.all(r, r.id > 0)", {"steps.a.output.rows"}),
]

ALL_EXPRESSIONS = sorted({e for _, e, _ in R1 + X1})
