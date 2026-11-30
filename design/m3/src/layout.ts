// Computed layout. Steps run top to bottom, or left to right; branches sit
// side by side and join again after the block. Insertion points ("+") sit
// between steps; edges follow from the block structure. Orientation, density
// and collapsed blocks are view preferences of the person.
//
// There are no free positions: the client withdrew free arrangement after
// round 4. Notes sit beside the step they belong to.

import type { Edge, Node } from "@xyflow/react";
import { blockOf } from "./catalogue";
import type { Slot } from "./model";
import { allRules, pillLabel } from "./rules";
import { rulesOf } from "./model";
import type { Pos, StickyNote, Step, Workflow } from "./types";

export interface LayoutOpts {
  orientation: "senkrecht" | "waagrecht";
  density: "bequem" | "kompakt";
  collapsed: string[];
  /** Labels of the values a branch condition can use, keyed by ref. */
  labelOf: (ref: string) => string;
  /** Notes on steps, placed beside their step. */
  notes?: StickyNote[];
}

export type NoteNodeData = { id: string };

export type StepNodeData = { step: Step; trigger: boolean; lr: boolean };
export type DropNodeData = { slot: Slot; persistent: boolean; lr: boolean };
export type BranchNodeData = {
  label: string;
  condition: string | null;
  stepId: string;
  index: number;
  otherwise: boolean;
  container: string;
  lr: boolean;
};
export type SummaryNodeData = { stepId: string; count: number; ways: number; lr: boolean };

export const sizes = (density: LayoutOpts["density"]) => (density === "kompakt" ? { W: 220, H: 58 } : { W: 268, H: 76 });

const DZ = 28;

const countSteps = (s: Step): number => (s.branches ?? []).reduce((a, b) => a + b.steps.reduce((x, y) => x + 1 + countSteps(y), 0), 0);

export const layout = (wf: Workflow, o: LayoutOpts): { nodes: Node[]; edges: Edge[] } => {
  const lr = o.orientation === "waagrecht";
  const compact = o.density === "kompakt";
  const { W, H } = sizes(o.density);
  const NM = lr ? W : H; // node size along the flow
  const NC = lr ? H : W; // node size across
  const GAP = lr ? 64 : compact ? 46 : 56;
  const CG = lr ? 26 : compact ? 22 : 36;
  const PW = 184;
  const PH = 30;
  const PM = lr ? PW : PH;
  const PC = lr ? PH : PW;
  const SUM = 34;
  const collapsed = new Set(o.collapsed);
  // Notes sit beside their step (right of it, or below it left to right);
  // the step's column is widened on both sides so they never cover another box.
  const noteCount = new Map<string, number>();
  for (const n of o.notes ?? []) noteCount.set(n.attachedTo, (noteCount.get(n.attachedTo) ?? 0) + 1);
  const noteRoom = (id: string) => (noteCount.get(id) ?? 0) * (lr ? NOTE_H + NOTE_GAP : NOTE_W + NOTE_GAP);

  const nodes: Node[] = [];
  const edges: Edge[] = [];
  /** Container step a node sits in (for moving block contents along). */
  const parent = new Map<string, string | null>();
  /** Neighbours of each insertion point (for re-centring). */
  const dzMeta = new Map<string, { prev: string | null; next: string | null }>();
  let owner: string | null = null;
  /** Top-left from a position along the flow and the centre across it. */
  const at = (m: number, cc: number, cs: number) => (lr ? { x: m, y: cc - cs / 2 } : { x: cc - cs / 2, y: m });
  const edge = (source: string, target: string, dashed = false) =>
    edges.push({
      id: `e:${source}->${target}`,
      source,
      target,
      type: "smoothstep",
      pathOptions: { offset: 10, borderRadius: 10 },
      selectable: false,
      focusable: false,
      data: { target },
      style: dashed ? { strokeDasharray: "4 4" } : undefined,
    } as Edge);
  const dz = (slot: Slot, m: number, cc: number, persistent: boolean, prev: string | null, next: string | null) => {
    const id = `dz:${slot.seq}@${slot.index}`;
    parent.set(id, owner);
    dzMeta.set(id, { prev, next });
    nodes.push({
      id,
      type: "drop",
      position: at(m + (GAP - DZ) / 2, cc, DZ),
      data: { slot, persistent, lr } satisfies DropNodeData,
      draggable: false,
      selectable: false,
      focusable: false,
    });
  };

  const open = (s: Step) => !!s.branches?.length && !collapsed.has(s.id);
  const measureStep = (s: Step): number => {
    const own = NC + 2 * noteRoom(s.id);
    if (!open(s)) return own;
    const sum = s.branches!.reduce((a, b) => a + measureSeq(b.steps), 0) + CG * (s.branches!.length - 1);
    return Math.max(own, sum);
  };
  const measureSeq = (seq: Step[]): number => (seq.length ? Math.max(NC, ...seq.map(measureStep)) : Math.max(PC, DZ + 8));

  const place = (seq: Step[], key: string, cc: number, m0: number, from: string[]): { m: number; exits: string[] } => {
    let m = m0;
    let exits = from;
    const head = from[0] ?? null;
    seq.forEach((s, i) => {
      dz({ seq: key, index: i }, m, cc, false, i === 0 ? head : seq[i - 1]!.id, s.id);
      m += GAP;
      parent.set(s.id, owner);
      nodes.push({
        id: s.id,
        type: "step",
        position: at(m, cc, NC),
        data: { step: s, trigger: false, lr } satisfies StepNodeData,
        draggable: false,
      });
      exits.forEach((e) => edge(e, s.id));
      m += NM;
      if (open(s)) {
        const widths = s.branches!.map((b) => measureSeq(b.steps));
        const total = widths.reduce((a, b) => a + b, 0) + CG * (widths.length - 1);
        let x = cc - total / 2;
        const bm = m + 32;
        let maxM = bm + PM;
        const next: string[] = [];
        const decision = blockOf(s.kind).container === "decision";
        s.branches!.forEach((b, j) => {
          const w = widths[j]!;
          const bcc = x + w / 2;
          const pid = `br:${s.id}#${j}`;
          parent.set(pid, s.id);
          const set = decision && !b.otherwise ? rulesOf(b) : undefined;
          const cond = set ? pillLabel(set, allRules(set).map((r) => ({ key: r.field, label: o.labelOf(r.field) || "Wert", kind: "text" as const }))) : null;
          nodes.push({
            id: pid,
            type: "branch",
            position: at(bm, bcc, PC),
            data: {
              label: b.label,
              condition: cond,
              stepId: s.id,
              index: j,
              otherwise: !!b.otherwise,
              container: blockOf(s.kind).container!,
              lr,
            } satisfies BranchNodeData,
            draggable: false,
            selectable: false,
            focusable: false,
          });
          edge(s.id, pid);
          const outer = owner;
          owner = s.id;
          const r = place(b.steps, `${s.id}#${j}`, bcc, bm + PM - 6, [pid]);
          owner = outer;
          next.push(...r.exits);
          maxM = Math.max(maxM, r.m);
          x += w + CG;
        });
        m = maxM;
        exits = next;
      } else if (s.branches?.length) {
        const sid = `sum:${s.id}`;
        parent.set(sid, s.id);
        nodes.push({
          id: sid,
          type: "summary",
          position: at(m + 14, cc, lr ? SUM : 170),
          data: { stepId: s.id, count: countSteps(s), ways: s.branches.length, lr } satisfies SummaryNodeData,
          draggable: false,
          selectable: false,
          focusable: false,
        });
        edge(s.id, sid);
        m += 14 + SUM;
        exits = [sid];
      } else {
        exits = blockOf(s.kind).kind === "ende" ? [] : [s.id];
      }
    });
    dz({ seq: key, index: seq.length }, m, cc, key === "root" || seq.length === 0, seq.length ? seq[seq.length - 1]!.id : head, null);
    m += GAP;
    return { m, exits };
  };

  nodes.push({
    id: "t",
    type: wf.trigger ? "step" : "triggerSlot",
    position: at(0, 0, NC),
    data: wf.trigger ? ({ step: wf.trigger, trigger: true, lr } satisfies StepNodeData) : { lr },
    draggable: false,
  });
  parent.set("t", null);
  const r = place(wf.steps, "root", 0, NM, ["t"]);
  if (wf.steps.length > 0) {
    nodes.push({
      id: "end",
      type: "end",
      position: at(r.m - 6, 0, lr ? 30 : 80),
      data: { lr },
      draggable: false,
      selectable: false,
      focusable: false,
    });
    r.exits.forEach((e) => edge(e, "end", true));
  }
  if (o.notes?.length) placeNotes(nodes, o.notes, W, H, lr);
  return { nodes, edges };
};

const NOTE_W = 200;
const NOTE_H = 110;
const NOTE_GAP = 24;

/** Notes beside their step, in the room the layout keeps for them. A note
 * of a hidden step (in a collapsed block) is not shown. */
const placeNotes = (nodes: Node[], notes: StickyNote[], W: number, H: number, lr: boolean) => {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const count = new Map<string, number>();
  for (const note of notes) {
    const host = byId.get(note.attachedTo);
    if (!host) continue;
    const k = count.get(note.attachedTo) ?? 0;
    count.set(note.attachedTo, k + 1);
    const p: Pos = lr
      ? { x: host.position.x, y: host.position.y + H + NOTE_GAP + k * (NOTE_H + NOTE_GAP) }
      : { x: host.position.x + W + NOTE_GAP + k * (NOTE_W + NOTE_GAP), y: host.position.y + (H - NOTE_H) / 2 };
    nodes.push({
      id: `note:${note.id}`,
      type: "note",
      position: p,
      style: { width: NOTE_W, height: NOTE_H },
      zIndex: 5,
      data: { id: note.id } satisfies NoteNodeData,
      draggable: false,
      selectable: false,
      focusable: false,
    });
  }
};

/** Ids of the nodes inside a container (for "focus on branch"). */
export const nodesInside = (s: Step): string[] => [
  s.id,
  ...(s.branches ?? []).flatMap((b, j) => [`br:${s.id}#${j}`, ...b.steps.flatMap(nodesInside)]),
];
