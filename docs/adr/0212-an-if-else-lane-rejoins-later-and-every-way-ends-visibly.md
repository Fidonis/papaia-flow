---
adr: 0212
title: An if/else lane rejoins later by a reorder, and every way ends visibly in the editor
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

# ADR 0212: An if/else lane rejoins later by a reorder, and every way ends visibly in the editor

> Amends ADR 0154 (the canvas): a branch had no visible end, and a lane
> could only rejoin right after the branch.

## Context

Authors want a branch for the handling of a failure ("Wenn die Datei ein
PDF ist, PDF lesen, sonst Abbruch"), want to see where a run can end, and
want a lane to rejoin the main line by drag and drop. The definition is
block-structured: `switch@1` rejoins right after the branch, `end@1` ends
the whole run, `try@1` has an error path (`catch`). There is no jump edge
(AR-11), and nothing here changes that.

## Decision

1. **Visible ends.** The main line ends in an end node ("Ende ·
   erfolgreich"), unless every way ends before it. An `end@1` step is drawn
   as an end card with its outcome and message, with no edge out and no
   insert point after it. Steps after a step that ends the run (only from
   the text view) are marked "Wird nie erreicht". A branch without "Sonst"
   has a dashed way past it ("Kein Fall trifft zu"). The insert point where
   lanes come together is marked as their join.
2. **A new branch is an if/else.** It has one case and "Sonst". An empty
   "Sonst" reads "Sonst: weiter" and is no finding; a case without a
   condition or without a step is a finding (`FLOW-REQUIRED-MISSING`).
3. **An empty "Sonst" is not stored.** A step list has at least one step
   (`minItems: 1`), and flow-api's draft check refuses an empty one. The
   editor leaves an empty `default` out of every definition it sends and
   adds it back to every if/else when a draft is opened. A switch without
   `default` goes on after the branch when no case applies, so both mean
   the same.
4. **Rejoining later is a reorder.** The end of an if/else lane (a switch
   with exactly one case) is a handle. Dropped on a later insert point of
   the list that holds the branch, the lane rejoins there: the steps
   between the branch and that point move to the end of the other lane
   ("Sonst" is created if missing). Dropped on the end node, the lane ends
   the run (succeeded or failed, as `end@1`). The same choices are a menu
   of the handle, for the keyboard and in the outline. A rejoin is refused
   when either lane ends the run, since the moved steps would then never
   run. A place is also not offered when the rejoin would break a read
   (`steps.<id>`): a moved step that reads a step of the lane that rejoins
   later, or a step from the place on that reads a moved step. The menu
   names the first such read ("„Ablegen“ verwendet „PDF lesen“, das im
   Zweig „Sonst“ nicht läuft"). The editor's own check also names a read of
   a later step in document order (`FLOW-EXPR-FORWARD-REFERENCE`), as
   flow-api's validator does, also for an expression outside the steps (a
   trigger's condition, `spec.concurrency`, `spec.on_failure`; not the
   reply into the conversation and `spec.notes`, which flow-api renders
   after the last step and checks on their own), so a draft
   the editor shows as fine is not refused on submission. Readers are
   looked for after the branch and after every container around it. Only if/else lanes have the handle; a switch of several cases, a
   `parallel` and a loop do not. HTML5 drag and drop on buttons, as in ADR
   0154; edges are not connectable.
5. **"Bei Fehler absichern …"** in the menu of a step offers three ways:
   end the run with a failure (a `try@1` whose error path is an `end@1`),
   go on as if nothing happened, or add the steps of
   the error path oneself (a `try@1` with an empty error path; the dialog
   says that it needs a step before the draft is stored). Going on is
   `on_error: continue` on the step only where the planner evaluates it
   (effects and waits, `validate`, `batch`, `llm.tools`); a branch, a loop,
   `parallel`, `try`, `block`, `set`, `transform`, `data` and `subflow`
   ignore their `on_error`, so they are put into a `try@1` whose error path
   is one `set@1` without values ("Weitermachen"), as an error path cannot
   be empty. `on_error: continue` on such a step does not count as a guard. That
   `set@1` is a step like any other: it counts toward the length of a
   section of steps (for example in a workflow that calls others). On the
   canvas that error path has no lane and no card: the lane of the guarded
   step reads "Bei Fehler weiter". The editor takes its
   `values: {}` as given, as flow-api does (a present empty object meets
   `required` unless the schema asks for properties, as `minProperties: 1`
   does for who decides or is notified). The `try@1` is
   named by the step it guards ("Abgesichert: PDF-Text lesen"). An error
   path that does not end reads "Bei Fehler (danach weiter)". "Absicherung
   aufheben" is in the menu of the guarded step and of its `try@1`, takes
   the step out again and asks only when steps of the error path would be
   lost.
6. **A condition makes an end conditional.** A step that ends the run
   (`end@1`, or a branch, try or block in which every way ends) with a
   non-empty `when` ends it only when the condition holds. Its card says
   so ("Ablauf endet · übersprungen, wenn …", the condition in words when
   the form can read it), it keeps its edge to the next step and the
   insert point after it, and the steps after it are reached. With
   `parallel` and `join: all` an end in any lane ends the run (the lanes
   run one after the other); with `join: any` only an end in every lane
   does.

## Consequences

- The definition schema, the validator, the planner and the error catalogue
  are unchanged; there is no jump edge, and AR-11 holds.
- A rejoin of a switch with several cases, and a rejoin into a list other
  than the one that holds the branch, are not offered.
- flow-api does not name a step that is never reached; the editor only
  marks it on the canvas.
