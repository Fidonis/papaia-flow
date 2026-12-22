---
adr: 0213
title: The settings of a step open as a focus view, grouped by meaning
status: Proposed
date: 2026-12-22
deciders:
  - WilhelmSebastian
tags:
  - editor
  - console
supersedes: null
superseded_by: null
---

# ADR 0213: The settings of a step open as a focus view, grouped by meaning

> Amends ADR 0179 and the editor's part of FLO-13-A3: the settings of a
> step no longer take a narrow column beside the full canvas.

## Context

In a browser check with real drafts, authors found the settings of a step
too narrow to work in, with the canvas taking most of the window while a
step was being set up. "Bezeichnung" and the condition were shown for every
step, also where a condition means nothing. The settings that every step
has (condition, time limit, failure, attempts, key) were behind one switch
"Bedingung, Zeitlimit und Fehler", and the block's own optional fields
behind "Weitere Einstellungen", so authors could not tell what a block
needs and what it does. A block had no example of what goes in and what
comes out.

## Decision

1. **Focus view.** Opening a step (its menu, "Zum Feld", a new branch, a
   block picked from the palette in the focus view) shows its settings over
   most of the editor. The canvas narrows to a column of context
   (`clamp(17rem, 22vw, 20rem)`) with the open step and the steps before
   and after it, drawn at a scale of at least 0.92, where the kit's
   smallest text of a card (12 px) is at least 11 px on screen. The zoom
   strip and the map are hidden there. A column too narrow for a card at
   that scale shows the outline instead. The problem list stays below the
   canvas in that column.
2. **The palette folds to its rail** while the focus view is open, without
   changing the folding the person chose; its "+" lays the palette over the
   context column for a while (Escape closes it). A block picked there goes
   after the open step and opens in the focus view. This deviates from
   FLO-13-A3 as written for ADR 0179 (catalogue, canvas and settings side by
   side); the requirement now reads: catalogue rail, context column and
   settings in the window at once, none of their controls covered, the
   catalogue on demand over the context column.
3. **No size switch.** The narrow side panel and "Vergrößern/Verkleinern"
   go; the focus view is the size. The preview of a form is a part of the
   focus view of its form trigger or form step; the preview button on the
   card opens it, and pressed again closes it.
4. **The name is edited in the head**, as the heading of the view, with the
   block's name as its placeholder, the kind ("Schritt · …", "Auslöser ·
   …"), the block's sentence from the catalogue, the step before and after
   it as links and a button for the note. "‹ Voriger" and "Nächster ›" at
   the foot walk the triggers, then the steps as written.
5. **Leaving with changes asks.** Every way out of a form with changes not
   applied yet (another step, "‹ ›", the source view, Escape, a pick in the
   palette, "Zum Feld" of a finding of another step or of the workflow, a
   new branch or end) asks "Änderungen übernehmen?" with "Übernehmen",
   "Verwerfen" and "Zurück"; "Zurück" has the default focus. "Zum Feld" of
   a finding of the open step goes to the field and keeps what was typed.
   "Übernehmen" applies the form and closes the view, with the focus on the
   step's card, as Escape does. Undo and redo keep the view on its step
   while the step is there and start its form afresh from the restored
   step; changes not applied yet are dropped then, as undo is the way back.
6. **The condition follows the rules of interface spec C 3.2.** Hidden for
   a branch (`switch`), `parallel`, `batch`, `for`, `repeat`, `end`, `wait`,
   `wait_signal` and for a step directly in a case or in "Sonst"; a closed
   row "Nur ausführen, wenn …" at the end of the inputs elsewhere; open as a
   sentence when the step has one. A stored condition is always shown, with
   the note that a step in a case already runs only there. A trigger keeps
   the closed row "Nur starten, wenn …" over its own data (deviation from
   3.2, which had no condition for triggers before the trigger's condition
   became formable in ADR 0211).
7. **No expert bucket.** The settings are grouped by meaning: "Das braucht
   dieser Schritt" (the inputs, then the condition), "Wenn etwas
   schiefgeht" (failure, time limit, attempts, key; closed, with one line
   of what holds), "Das liefert dieser Schritt" and "Beispiel". Required
   fields, fields the block marks main and fields with a value stand first,
   the other optional fields after them. Only optional fields that the
   block fills itself when left empty (a `default` in the block's schema)
   wait behind "n weitere Angaben, wie vorgegeben", a real button whose
   name is its text; it opens by itself for a finding inside it.
8. **Failure settings follow the block's effect.** The catalogue says a
   block's `effect` (`read`, `write`, `send`) and `repeatability` (`safe`,
   `idempotent`, `at_most_once`). A second attempt is offered for what
   reads or may run again; for what may act only once a note says why
   not. The key against a double effect is offered for what writes or
   sends. A block that says neither keeps everything. A trigger, an end and
   a branch have no such section. Stored values are always shown.
9. **Examples from the catalogue.** A block has a sentence and an example
   (`title`, `input`, `output`) in the catalogue, written for the built-in
   blocks and the providers the templates use (the texts of providers
   beside their manifests, read by flow-api). The example shows as two
   tables, with the inputs' and outputs' labels; the sample data of the
   test run stand in the same section.
10. **Description and notes.** The person's own explanation of a step
    belongs in its note (`spec.ui.notes`), which the head opens. A stored
    `description` stays as it is (it round-trips unchanged), is shown and
    editable only when it has text, and says that explanations belong in
    the note; the editor offers no new one.
11. **A person's start fields.** A trigger a person starts (`manual@1`,
    `api@1`, `mcp@1`) has a builder of its start fields (`input_schema`) in
    its focus view: add, name, type, order and remove, without the source
    view. Keywords it does not cover stay as stored.

## Consequences

- The definition schema, the validator and the planner are unchanged. The
  catalogue gains `example`, `effect` and `repeatability` per block;
  consumers that do not know them ignore them.
- FLO-13-A3 in the traceability matrix is reworded as in point 2, and its
  browser check is changed with it.
- The lane names of error paths read alike: "Bei Fehler: weiter" and "Bei
  Fehler: danach weiter" (ADR 0212 point 5 is reworded with them).
- A form that holds changes is not applied by a move on the canvas: the
  person decides each time.
- Saving a note does not reset an open form; undo and redo do (point 5).
