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
   The palette and a block dropped on the trigger's card replace the trigger
   when the workflow has one. `insertTrigger` stays strict.
4. **Asked only when something is lost.** Before a removal or replacement
   the editor asks only if steps read a field the workflow would no longer
   have, or start fields would be lost. The question names the number of
   such steps and one field; the count is taken from the check itself, so
   the question and the problem list agree. Undo takes the change back.
5. **The editor's check gets a third code.** `FLOW-TRIGGER-MISSING` names a
   draft without a trigger ("Kein Auslöser"); its "Zum Feld" opens the block
   choice at the trigger's insert point. `FLOW-REF-MISSING` also names a read
   of `trigger.data.<field>` when the workflow has no trigger, or when every
   trigger declares its data (start fields or the output of its block) and
   none brings the field. A trigger that declares no data (a built-in trigger
   without start fields) gives no finding, so existing workflows do not turn
   red. `trigger.id` and `trigger.started_by` are not checked.
   `papaia_flow_definition.codes.EDITOR_CODES` lists the three codes; the
   console and the error catalogue carry a text for each.
6. **Settings of a trigger.** The condition "Nur starten, wenn …" is part of
   the trigger's form, beside its own fields and not behind the expert
   settings; it offers the trigger's own data. A trigger of a provider or a
   link (not a built-in trigger, not the schedule) offers the connections of
   the folder like a step. The expert settings of a step (time limit, errors,
   attempts, key) are not offered: the schema of a trigger does not have them.

## Consequences

- The definition schema and the server's validation are unchanged; a draft
  without a trigger is still refused on submission with the schema's
  finding.
- A workflow still has one trigger in the editor. Adding a second one
  ("Weiteren Auslöser hinzufügen") is open.
- Not decided here: the start fields of built-in triggers in the editor, the
  declared outputs of built-in triggers, the answer of a webhook trigger, the
  check of the identity (`run_as`) when a person's trigger is replaced by a
  system trigger or the other way round.
