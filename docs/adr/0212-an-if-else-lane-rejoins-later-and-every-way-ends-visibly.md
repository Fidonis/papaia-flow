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
   run. Only if/else lanes have the handle; a switch of several cases, a
   `parallel` and a loop do not. HTML5 drag and drop on buttons, as in ADR
   0154; edges are not connectable.
5. **"Bei Fehler absichern …"** in the menu of a step wraps the step in a
   `try@1`, with an empty error path or one that ends the run with a
   failure. An error path that does not end reads "Bei Fehler (danach
   weiter)". "Absicherung aufheben" takes the step out again and asks only
   when steps of the error path would be lost.

## Consequences

- The definition schema, the validator, the planner and the error catalogue
  are unchanged; there is no jump edge, and AR-11 holds.
- A rejoin of a switch with several cases, and a rejoin into a list other
  than the one that holds the branch, are not offered.
- flow-api does not name a step that is never reached; the editor only
  marks it on the canvas.
