---
adr: 0211
title: A trigger is removed and replaced in the editor, and the check names a draft without one
status: Proposed
date: 2026-12-22
deciders:
  - WilhelmSebastian
tags:
  - editor
  - console
  - validation
supersedes: null
superseded_by: null
---

# ADR 0211: A trigger is removed and replaced in the editor, and the check names a draft without one

> Amends ADR 0161 (decision 3 and 4: the editor's own check codes) and
> ADR 0154 (the canvas): a trigger added to a workflow could no longer be
> removed or exchanged; only the text view was left.

## Context

The definition schema asks for at least one trigger (`spec.triggers`,
`minItems: 1`), but a new draft starts with none and a draft may be invalid
until it is submitted. The editor nevertheless treated a trigger as fixed:
its menu offered only the settings, `insertTrigger` refused a second
trigger, the insert point of the trigger was drawn only while there was none,
and a click on a trigger in the palette ended in "lässt sich hier nicht
einfügen". The approved M3 design had "Auslöser entfernen". The steps of a
workflow read the trigger's data (`${trigger.data.<field>}`); the editor's
check looked only at reads of steps (`FLOW-REF-MISSING` for
`steps.<id>`), so removing or replacing a trigger would have broken those
reads silently.

The trigger's own condition (`when`) and its connection (the account or
secret of a trigger of a provider, e.g. a signed webhook) are part of the
schema of a trigger but could not be set in the editor.

## Decision

1. **Menu of a trigger.** "Einstellungen …", "Auslöser ersetzen …",
   "Notiz …", "Auslöser entfernen". A trigger is not moved. The outline
   shows the same menu.
2. **Removing** takes the trigger and its note out of `spec.triggers`. A
   draft may be left without a trigger; the insert point "Auslöser
   einfügen" returns and takes the focus.
3. **Replacing** puts the new trigger at the index of the old one in one
   change of the history; the note moves to the new id. Start fields
   (`input_schema`) move along between triggers a person starts (`manual`,
   `api`, `mcp`, `form`, `webhook`), as they mean the same there (ADR 0202).
   A block dropped on the trigger's card replaces that trigger; the palette
   replaces the trigger only when the workflow has exactly one, and with
   several it says to use the card instead of guessing. Choosing the block
   the trigger already is changes nothing and says so. A step block dropped
   on the card is not taken and the editor says why. `insertTrigger` stays
   strict.
4. **Asked only when something is lost.** Before a removal or replacement
   the editor asks only if steps read a field the workflow would no longer
   have, or start fields would be lost, or (on a replacement) the trigger's
   own settings would be lost: its name, description, examples,
   configuration (address, profile, schedule), condition, connection,
   answer or signal, since the new trigger starts without them. The question
   names the number of such steps and the label of one field; the count is
   taken from the check itself, so the question and the problem list agree.
   When the new trigger needs another identity of the workflow (point 7),
   the question says so. Undo takes the change back.
5. **The editor's check gets a third code.** `FLOW-TRIGGER-MISSING` names a
   draft without a trigger ("Kein Auslöser"); its "Zum Feld" opens the block
   choice at the trigger's insert point; its button reads "Auslöser
   wählen". `FLOW-REF-MISSING` also names a read of `trigger.data.<field>`
   (in a step's fields, its name, its condition or a branch's cases) by the
   label of the field, when the workflow has no trigger, or when the field
   is not among those every declaring trigger brings. The rule is the one of
   flow-api's trigger field check (`FLOW-TRIGGER-FIELD-UNKNOWN`,
   `flow-release`): the intersection of the declared fields (start fields or
   the output of the block; of every variant of an `anyOf`) over the
   triggers that declare them; a trigger with open data is left out; when
   none declares, no read is named, so existing workflows do not turn red.
   Where flow-api checks the same itself (every trigger is a provider's),
   the finding blocks the submission like the server's; where it does not
   (a built-in trigger with start fields, or no trigger), it is shown as a
   warning whose consequence is "Ihre Änderung bleibt gespeichert."
   `trigger.id` and `trigger.started_by` are not checked.
   `papaia_flow_definition.codes.EDITOR_CODES` lists the three codes; the
   console and the error catalogue carry a text for each.
6. **Settings of a trigger.** The condition "Nur starten, wenn …" is part of
   the trigger's form, beside its own fields and not behind the expert
   settings; it offers the trigger's own data. A trigger of a provider or a
   link (not a built-in trigger, not the schedule) offers the connections of
   the folder like a step. The expert settings of a step (time limit, errors,
   attempts, key) are not offered: the schema of a trigger does not have them.
7. **Identity of the trigger.** The editor names what flow-api's check of
   `run_as` refuses for a trigger, with flow-api's codes and texts: a
   schedule (`FLOW-SCHEDULE-NO-SA`) or another event of a provider
   (`FLOW-EVENT-NO-SA`) without a service account, a provider's webhook or
   `workflow@1` in mode `caller` (`FLOW-IDENTITY-SERVICE-REQUIRED`), a
   person's webhook (`webhook@1`)
   (`FLOW-IDENTITY-WEBHOOK-PERSON`) in any mode but `caller`. Without
   `run_as` nothing is named, as in flow-api. "Zum Feld" of these findings
   opens "Weitere Einstellungen" at the identity of the workflow.

## Consequences

- The definition schema and the server's validation are unchanged; a draft
  without a trigger is still refused on submission with the schema's
  finding.
- A workflow still has one trigger in the editor. Adding a second one
  ("Weiteren Auslöser hinzufügen") is open.
- A replacement between two triggers that both declare no data (e.g.
  `manual@1` without start fields by `api@1`) is not detected as a change
  of the data: the reads stay unchecked before and after.
- A step that answers a webhook (`answer@1`) after the webhook was replaced
  is refused by flow-api (`FLOW-ANSWER-NO-WAITING-TRIGGER`); the editor does
  not name it yet, but the question before the replacement says the
  trigger's settings (its answer) are lost.
- Not decided here: the start fields of built-in triggers in the editor, the
  declared outputs of built-in triggers, the answer of a webhook trigger.
