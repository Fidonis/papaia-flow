---
adr: 0003
title: Graph library for the editor and its attribution
status: Accepted
date: 2026-11-15
deciders:
  - WilhelmSebastian
tags:
  - editor
  - dependencies
supersedes: null
superseded_by: null
---

# 0003. Graph library for the editor and its attribution

## Context

The drag-and-drop editor (D3) needs a graph library. Candidates under MIT: React Flow / xyflow, Svelte Flow, Rete.js, LiteGraph.js with dagre for layout. JointJS (MPL-2.0 with commercial add-on) and elkjs (EPL-2.0) are avoided (4.7).

## Decision

- Proposed: React Flow (xyflow, MIT) with a computed layout (dagre, MIT); edges are derived from the block structure, steps are inserted via a menu (AR-11).
- The attribution notice stays visible by default. No code from paid examples (OS-55).
- Final choice after spike M0 (d).

## Consequences

- **Positive**: widely used, MIT, keyboard focus and live region available.
- **Negative**: creating and connecting steps by keyboard must be built by the application.

## References

- Specification: 4.7; 4.15 no. 7; FA-13, FA-28; M0 (d)

## Spike result (M0)

Spike (d), record [MP-d](../m0/MP-d.md), 2026-11-16: React Flow (`@xyflow/react`
12.12.1, MIT) with a computed `@dagrejs/dagre` 3.1.3 layout (MIT) and derived
edges carried the prototype. Layout of 500 steps: 44–48 ms in Chromium, at most
77 ms in Node (threshold 1 s). R1 up to the switch was built by keyboard only
(automated test) without changing the library: node focus and the live region
come from React Flow; insert menu, dialogs and focus return are application
code. The attribution notice stays visible. Proposed for acceptance with the
M0 closure; WCAG 2.1 AA is not yet assessed.

## Decision record

Accepted on 2026-11-16 by the client on the basis of the M0 spike result above; the conditions listed there remain open items.
