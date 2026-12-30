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
2. **A toggle "Kompakt" that differs at a glance.** It sets `data-compact`
   on the editor (round 2 of the review of 2026-12-29: the first version
   was "only a frame"):
   - Canvas: one slim line per step, 30 instead of 56 pixels high and 216
     instead of 280 wide, 4 instead of 14 pixels between rows and 28
     instead of 64 between columns; no colour bar beyond a thin edge, no
     shadow, no kind line, a small symbol; a problem stays on the line.
     Insert points shrink to 24 × 24 pixels (WCAG 2.5.8) without the name
     beside them.
   - Palette: one line per block, without hints, descriptions and kinds.
   - Toolbar and head: smaller buttons and title.
   - Settings of a step: the labels stand left of their fields in a column
     of 10 rem; "Pflichtfeld" becomes an asterisk after the label (the
     field keeps `aria-required`); the kind line and the description of the
     block are left out; smaller gaps and headings.
3. **Kept per browser.** The choice is stored under `flow.editor.compact` in
   the local storage, like the folding of the palette, and is off at first.
4. **Accessibility.** Only tokens of the kit; the targets keep the kit's
   least target of 24 pixels. The axe checks and the keyboard tests of the
   editor run in both modes.

## Consequences

- A long workflow needs less than two thirds of the height in the compact
  editor; a browser test measures cards of at most 32 pixels.
- Screen reader users work on the canvas, as everyone else; no second view
  has to be kept equal to it.
- Help and hints of the step settings are not hidden by the compact mode; how
  they show is decided for the whole console with the help on demand.
