---
adr: 0223
title: The editor has a compact mode instead of an outline toggle
status: Accepted
date: 2026-12-29
deciders:
  - WilhelmSebastian
tags:
  - editor
  - console
  - accessibility
supersedes: null
superseded_by: null
---

# ADR 0223: The editor has a compact mode instead of an outline toggle

> Changes the toolbar of ADR 0154. The outline stays as the narrow context
> column of the focus view (ADR 0213).

## Context

The toolbar of the editor had a toggle "Gliederung" that replaced the canvas
by nested lists in workflow order (interface spec 6.1 no. 9). In the review of
2026-12-29 the product owner found the outline of no use and asked to remove
it. Since ADR 0154 the canvas itself is the keyboard path: every insert point,
menu and move target is a button named by its place in the workflow, and the
tests build and move steps on the canvas by keyboard alone.

Those who click through a workflow fast asked on 2026-12-25 and again on
2026-12-29 for a compact editor with less room, less ornament and less
scrolling. The compact step settings of 2026-12-25 made the forms denser for
everyone; the canvas and the palette stayed as they were.

## Decision

1. **No outline toggle.** The toolbar has no "Gliederung". The outline
   component stays only where the context column beside an open step is too
   narrow for cards (ADR 0213).
2. **A toggle "Kompakt".** It sets `data-compact` on the editor. The canvas
   draws lower cards (40 instead of 56 pixels) with smaller gaps; the width of
   the cards stays, so the names keep their room. The cards drop the colour
   bar, the shadow and the kind line; the palette becomes a plain list; the
   settings of a step get smaller gaps and headings.
3. **Kept per browser.** The choice is stored under `flow.editor.compact` in
   the local storage, like the folding of the palette, and is off at first.
4. **Accessibility.** Only tokens of the kit; the targets keep the kit's
   height. The axe checks and the keyboard tests of the editor run in both
   modes.

## Consequences

- A long workflow needs about a third less scrolling in the compact editor.
- Screen reader users work on the canvas, as everyone else; no second view
  has to be kept equal to it.
- Help and hints of the step settings are not hidden by the compact mode; how
  they show is decided for the whole console with the help on demand.
