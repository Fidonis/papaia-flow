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
   step's card, as Escape does. Undo and redo on the canvas (Strg+Z,
   Strg+Umschalt+Z, the buttons) ask first as well; "Verwerfen" then undoes,
   "Übernehmen" applies the form and leaves the history as it is. Strg+Z in
   a text field keeps the browser's own undo of that field. Replacing the
   open trigger, "Bei Fehler absichern …" and "Absicherung aufheben" on the
   open step ask first, as they change its own settings; the guard is taken
   away on the state the answer leaves. A change on the canvas to the steps inside
   the open step (a step removed, a lane ended or rejoined) does not ask:
   the form keeps what was typed and, when applied, writes only its own
   settings onto the step as it is then, so both stay ("Sonst" taken away
   in the form stays when steps were moved into it meanwhile); a form without
   changes shows the changed step at once. The form is identified by the
   step and the request that opened it, never by the step's content.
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
8. **Failure settings follow the planner.** They offer what has an effect
   in a run, not what the catalogue says. "Bei Fehler" is offered only where
   the run honours `on_error` (as for the guard of ADR 0212). A time limit
   and attempts are offered only for steps the planner plans on their own
   (not for a branch, a loop, `parallel`, `try`, `block`, `set`,
   `transform`, `data` and `end`); a wait, an approval, a review, a batch
   and a subflow (whose start the planner marks as at most once, so a key
   does not help) always run with one attempt. A wait and a review have no
   time limit of their own (a wait runs for its duration or until its time,
   a review until its due time). The planner repeats a step only when
   its kind is safe (`SAFE` in planner.py, mirrored in the console and
   compared by a test, as are the kinds that bypass the step plan or always
   run once) or when it has an idempotency key; for every other
   step, a read included, the key is offered beside the attempts ("Schlüssel,
   damit Versuche wirken" for a read), and attempts without a key are named
   as having no effect. A stored value is always shown, with a note when it
   has no effect for the block. A trigger has no such section. Catalogue
   errors per block are not shown: flow-api delivers none yet, and the
   console does not read them until it does.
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
    the note. A step without a description gets none in the editor: there
    is deliberately no way to add one there (the source view still can).
11. **A person's start fields.** A trigger a person starts (`manual@1`,
    `api@1`, `mcp@1`) has a builder of its start fields (`input_schema`) in
    its focus view: add, name, type, order and remove, without the source
    view. Keywords it does not cover stay as stored.

12. **A person's run that takes too long** (`FLOW-IDENTITY-SECTION-TOO-LONG`)
    is not checked by the editor: flow-api checks it only where the
    installation does not continue a person's runs (`delegated_person_runs`),
    which the console does not know. Once a save is refused for it, the
    editor names it as a problem in plain words with what helps, and the
    status line gives it as its own reason ("dauert für eine Person zu
    lange"), not as a missing account.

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
- Saving a note does not reset an open form; undo and redo ask first (point 5).
- The step-time limits of `set`, `transform` and `data` are not offered.
  flow-api's check of a person's run (point 12) counted every step without
  one with 300 s; with #106 it counts only the steps the planner plans, so
  value steps, ends and containers (and a guard made of them) no longer make
  such a run too long.

## Addendum 1 (2026-12-23): the form takes the whole width, the context on demand

In use, the context column cost room the settings needed, and a new block
first showed its problems instead of its fields. Amended:

- The focus view gives the settings the whole width. The canvas stays
  mounted but hidden, so the person's own view of it is unchanged after the
  form closes; "Ablauf daneben zeigen" brings back the context column of
  point 1 for as long as the form is open.
- A block inserted from the palette or the block choice opens its settings
  at once (a branch with its condition, as before).
- A draft with its trigger alone is valid (`spec.steps` may be empty; the
  step lists inside blocks and branches stay non-empty). It is saved and can
  be tested; the run ends at once with success.
- The editor uses the kit's small size for buttons and fields (2 rem; every
  target still at least 24 px) and lower step cards.
