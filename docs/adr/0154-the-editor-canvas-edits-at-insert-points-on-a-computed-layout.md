---
adr: 0154
title: The editor canvas edits at insert points on a computed layout
status: Accepted
date: 2026-11-22
deciders:
  - WilhelmSebastian
tags:
  - console
  - editor
  - dependencies
supersedes: []
superseded_by: null
---

# ADR 0154: The editor canvas edits at insert points on a computed layout

> First part of the editor of the console (FL-04, FLO-04; interface spec 6.1
> no. 3, 4, 5, 9). Builds on ADR 0003 (graph library) and ADR 0148 (frame).
> The catalog palette and the forms per block follow with their own ticket.

> Amended by ADR 0211 on 2026-12-22: a trigger has a menu on the canvas; it
> is removed and replaced there, a block dropped on its card replaces it, and
> the insert point of the trigger returns once it is removed.

> Amended by ADR 0212 on 2026-12-22: every way ends visibly (end node, end
> card, "Wird nie erreicht"), the end of an if/else lane is a handle that
> rejoins the lane later by a reorder of the steps or ends the run, and a
> step is guarded by an error path (`try@1`).

## Context

People who are not developers build workflows in the console. The interface
spec rules out free positions and hand-drawn edges for good: a step goes to
an insert point, the console computes where it is drawn, and the edges follow
from the order of the step lists. The same workflow must be buildable with the
keyboard alone, and moving a step changes the behaviour while a note does not.

## Decision

- **Model** (`apps/console/src/editor/structure.ts`): the editor changes a
  definition only through pure functions (insert, set trigger, delete, move,
  note). Each returns a new definition and leaves its input untouched. Insert
  points are the start of every step list and the place after every step; the
  nested lists are the places the definition's walk knows (`steps`, `cases`,
  `default`, `catch`, `finally`, `branches`, `compensate`). A new step gets an
  id from its block type that is not yet taken, so the same building order
  gives the same definition by mouse and by keyboard. A step cannot move into
  itself. A block type must have one of the two forms the definition schema
  accepts: built-in `<name>@<major>` or provider `<namespace>/<name>@<major>`;
  a test keeps the editor's patterns equal to `workflow-v1beta1.json`. A block
  the editor cannot insert leaves the definition as it is and is named in the
  status message. Notes live in `spec.ui.notes[<step id>]` (at most 2000
  characters), which the behaviour digest leaves out (pinned by a test of the
  definition package); deleting a step deletes the notes of the step and of
  its nested steps. Saving an unchanged note is no change and does not enter
  the undo history.
- **Layout** (`layout.ts`): computed from the structure alone, top to bottom,
  the nested lists of a step next to each other, centred under it. The layout
  is never stored. The definition holds no coordinate.
- **Drawing** (`Canvas.tsx`): React Flow (`@xyflow/react` 12.12.1, MIT, as in
  ADR 0003) draws the computed nodes and the derived edges. Nodes cannot be
  dragged to a position, connected, selected or deleted by the library; the
  buttons inside them take the pointer. The attribution stays visible. The
  layout does not use dagre: the structure is a tree of lists, whose layout is
  a few lines and needs no general graph layout.
- **Operation**: an insert point is a button (`Schritt nach <Schritt>
  einfügen`); Enter or a click opens the choice of blocks, the arrow keys move
  through it, Escape returns to the point. Each step has a menu (`Aktionen für
  <Schritt>`: Verschieben …, Notiz …, Löschen). "Verschieben" turns the insert
  points outside the step into targets (`„<Schritt>“ nach <Schritt>
  verschieben`). A block or a step dropped on an insert point is inserted or
  moved there; a drop anywhere else changes nothing. Undo and redo with
  Ctrl/Cmd+Z and Shift+Ctrl/Cmd+Z and with buttons, at most 100 states. A
  status line tells assistive technology what changed.
- **Read-only**: while another person edits the draft the editor shows
  "Wird von <Name> bearbeitet. Sie sehen den Ablauf nur lesend." and offers no
  insert point, no menu and no undo.
- **Styles**: the console imports the library's base stylesheet and points its
  variables at the kit's tokens; the console defines no colour, radius or font
  of its own. flow-api links the stylesheets the Vite manifest names for the
  entry (`assets/<name>.css`, at most 8) before the entry script; the content
  policy stays `style-src 'self'`.

## Consequences

- **Positive**: every change is a pure function of the definition, so undo,
  redo, the comparison of a mouse-built and a keyboard-built workflow, and the
  layout are tested without a browser.
- **Negative**: the library's base stylesheet ships with the console bundle;
  its own default colours are overridden by the kit's tokens on the canvas.

## Open points

- Saving the draft (`PUT /api/v1/workflows/{id}/draft` with `If-Match`, FL-04
  no. 14), the lock of a draft that names the editing person (FLO-04-A8), the
  route `/workflows/{id}/edit` and the 403 for a draft with a block the person
  may not use (FLO-04-A4) are server work; the editor takes the lock holder and
  hands every change to its caller.
- The catalog palette with search and counted hidden blocks (FLO-04-A3, A4)
  and the forms per block follow with the palette ticket; the canvas takes the
  blocks the palette offers.
- The outline view (interface spec 6.1 no. 9) and the narrow view follow with
  the accessibility ticket.
- The browser test of RA1 by mouse and by keyboard (FLO-04-A1, A2) runs with
  the editor route.

## References

- Specification: interface spec 6.1 (editor no. 3, 4, 5, 9); module spec Flow
  FL-04 (1.4); FLO-04-A1, A2, A5, A6, A7, A9
- ADR 0003, ADR 0148
