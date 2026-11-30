---
adr: draft (number assigned on acceptance)
title: Free positions, notes and frames as layout metadata outside the definition logic
status: Rejected
date: 2026-11-17
deciders:
  - WilhelmSebastian
tags:
  - editor
  - definition-format
supersedes: null
superseded_by: null
---

# Draft. Free positions, notes and frames as layout metadata outside the definition logic

> **Rejected by the client 2026-11-17 (error-prone).** After trying round 4
> the client found free moving error-prone: boxes could end up out of sight,
> and two ways to move a step (freely and in the logic) were easy to mix up.
> The client decided to take free positioning out again. The designs keep the
> computed layout (ADR 0003, FA-13 unchanged), the structural move via
> "⋯ › Verschieben" and dragging new blocks onto "+". Notes stay, attached to
> a step and placed beside it by the layout, without a position of their own
> (`spec.ui.notes`, non-behavioural). Frames are removed. The FA-13 rewording
> below is withdrawn. This file is kept as a record.

## Context

Round 2 of the M3 designs kept the arrangement structural only: steps move
from one insertion point to another, the layout is always computed (ADR 0003,
FA-13). The usability reviewer advised against free positions. After round 2
the client overruled that: blocks shall be freely movable, and sticky notes
are wanted ([`client-input.md`](client-input.md), round 2).

Constraints:

- **AR-11**: control flow is block-structured; the schema knows no jump
  target. Edges are derived from the structure, never drawn.
- **FA-13**: "Editor mit Round-Trip auf das Textformat; Layout berechnet.
  Abnahme: Für jede Vorlage aus FA-03: Laden und Speichern ohne Änderung
  ergibt denselben Definitions-Digest und erhält Kommentare."
- **ADR 0007 / SE-56 a**: the behaviour digest already excludes comments,
  descriptions and layout; releases are approved by digest.

### Conflict check with FA-13

There is a literal conflict with the words "Layout berechnet": a person can
now override where a step is drawn. There is no conflict with the acceptance
criterion: loading and saving without a change still gives the same digest
and keeps the comments, because positions are only written when someone
moves something, and they are not part of the logic.

The intent of "Layout berechnet" (spike d, MP-d) is that

1. the definition carries no drawing coordinates that make text diffs noisy
   or can drift from the structure,
2. every flow, including one written as text, has a readable picture without
   manual work, and
3. the picture can never contradict the logic (no edge drawn where no path
   exists).

Layout-only metadata keeps all three: (1) the coordinates live in their own
section outside the logic and are dropped by the canonical form, (2) the
computed layout stays the default and the fallback for every step without a
saved position, and (3) edges are still derived from the block structure and
follow the blocks; a position cannot create, remove or reorder a path.

## Decision

1. **Computed by default, free on request.** The computed layout (ADR 0003)
   places every step. A person may drag a step anywhere; the editor then
   stores an override for that step. Steps without an override keep their
   computed place. Snap to an 8 px grid, alignment guides and multi-select
   move are part of the editor.
2. **Layout in `spec.ui`.** Overrides, sticky notes and group frames are
   stored with the flow under `spec.ui.layout`. `spec/ui` is already in the
   closed list of non-behavioural fields (`NON_BEHAVIOURAL` in
   `papaia_flow_definition.schema`) and accepts any object, so no schema
   change and no new exception are needed (round 3 proposed a top-level
   `layout` section; the strict schema would reject it):

   ```yaml
   spec:
     ui:
       layout:
         positions: { wissen: [520, 380] }          # step id -> x, y
         notes:  [{ text: "…", colour: gelb, on: freigabe }]
         frames: [{ title: "Antwort", at: [80, 300], size: [420, 260] }]
   ```

   Keys refer to step ids. An override whose step no longer exists is
   ignored and dropped on the next save.
3. **Never logic.** Being non-behavioural, `spec.ui` leaves the behaviour
   digest unchanged; the engine never evaluates it. (It is part of the
   definition digest, so a layout change is a new version, recorded like any
   save.)
4. **Cosmetic change class.** A change that touches only `spec.ui` is
   cosmetic: it needs no new approval, and the release dialog says
   "Nur Anordnung, Notizen oder Rahmen geändert". The opposite is checked
   too: moving a step to another place in the order, reordering decision
   cases or parallel branches, and moving a step into or out of a container
   change the behaviour digest and are `behaviour`
   (`packages/flow-release/tests/test_structural_changes.py`).
5. **Structure stays block-based.** Moving a step to another place in the
   logic remains a structural operation (grip, "Verschieben …", insertion
   points); a free drag never changes the order or nesting. A structural
   move clears the override of the moved step.
6. **"Neu anordnen"** clears all position overrides and re-runs the computed
   layout. Notes and frames stay.
7. **Notes and frames.** Notes are coloured, resizable, markdown-light
   (bold, italic, lists), either free-standing or attached to a step (then
   they move with it). Frames are titled rectangles drawn behind the steps;
   they group visually and carry no meaning for the engine.
8. **Personal view settings stay personal.** Direction, density, collapsed
   blocks and the overview map remain per-person preferences (round 2), not
   part of `layout`.

## Consequences

- **Positive**: the client's request is met without touching AR-11 or the
  release rules; text-only authors are unaffected; notes document a flow
  where it is read.
- **Negative**: two sources of position (computed and override) make the
  editor more complex; a moved step can overlap others (alignment guides
  and "Neu anordnen" mitigate this); tools must preserve `spec.ui` on round
  trip.
- **Neutral**: FA-13 should be reworded (below); the round-trip test of
  FA-13 is extended by a case with `spec.ui.layout`.

## Proposed wording for FA-13

> Editor mit Round-Trip auf das Textformat; Layout standardmäßig berechnet,
> einzelne Positionen, Notizen und Rahmen als Layout-Metadaten außerhalb der
> Ablauflogik. Abnahme: unverändert; zusätzlich ändert eine reine
> Layout-Änderung den Verhaltens-Digest nicht, eine Umordnung der Logik
> immer.

## Alternatives considered

- **Structural arrangement only (round 2)**: rejected by the client.
- **Free coordinates in behavioural fields of `spec`**: rejected; every
  move would change the behaviour digest and need re-approval.
- **A top-level `layout` section**: rejected in round 4; the strict schema
  forbids extra top-level keys and `spec.ui` already is non-behavioural.
- **Positions only in the browser (per person)**: rejected; notes and a
  shared picture of the flow are meant for the whole team.
- **Free edges (draw connections)**: rejected; contradicts AR-11.

## Open questions

1. Settled in round 4: `spec.ui.layout` is part of the document and of the
   definition digest, but not of the behaviour digest; a layout-only change
   is a new cosmetic version adopted by one person.
2. Who may edit notes on an active flow: everyone with `bearbeiten`, or also
   reviewers (comment-only)?

## References

- FA-13, AR-11, SE-56 a; ADR 0003, ADR 0007
- Design (round 4, removed): `design/m3/src/layout.ts` (`applyFree`),
  `design/m3/src/logic.ts` (`changes`, `toText`)
- Rejection: [`client-input.md`](client-input.md), decisions after round 4
