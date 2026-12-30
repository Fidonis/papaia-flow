// Computed layout of the canvas (oberflaeche 6.1 no. 4): the console derives
// every position from the block structure, top to bottom, with the branches of
// a step next to each other. Nothing here is stored in the definition; the same
// structure always gives the same layout, so inserting and deleting a step
// brings back the layout from before.

import { foldKey, NO_FOLDS, stepsInside } from "./folds";
import { conditional, endIndex, onlyGoesOn, insertPoints, isIfElse, MAIN, nestedLists, TRIGGERS, triggersOf, type Definition, type InsertPoint } from "./structure";

export const STEP_W = 280;
export const STEP_H = 56;
/** An end with a condition or a message says it on up to three lines. */
export const END_CARD_H = 92;
export const POINT_W = 28;
export const POINT_H = 28;
const GAP_Y = 14;
const GAP_X = 64;
// The compact editor (feedback 2026-12-29, round 2): one slim line per step,
// narrower cards, tight gaps and small insert points (still 24 × 24 px,
// WCAG 2.5.8), so a long workflow fits the window.
interface Spacing {
  readonly stepW: number;
  readonly stepH: number;
  readonly gapY: number;
  readonly gapX: number;
  readonly pointW: number;
  readonly pointH: number;
}
const PLAIN: Spacing = { stepW: STEP_W, stepH: STEP_H, gapY: GAP_Y, gapX: GAP_X, pointW: POINT_W, pointH: POINT_H };
export const DENSE: Spacing = { stepW: 216, stepH: 30, gapY: 4, gapX: 28, pointW: 24, pointH: 24 };
let spacing: Spacing = PLAIN;
// The lanes folded to one line while a layout is computed (folds.ts).
let folds: ReadonlySet<string> = NO_FOLDS;
/** Room above the lanes of a step for their names, and below them before the join. */
const LANE_TOP = 22;
const LANE_BOTTOM = 14;
/** The frame of a lane reaches this far beyond its steps. */
const LANE_PAD = 12;
/** The end of the main line ("Ende"), the end of an if/else lane and the way past a branch without "Sonst". */
export const END_W = 168;
export const END_H = 36;
export const LANE_END_W = 136;
export const LANE_END_H = 28;
export const BYPASS_W = 136;
export const BYPASS_H = 28;
/** The least width of a lane: its frame holds a name like "Sonst: weiter" left of its middle. */
export const LANE_MIN_W = 232;

export interface LayoutNode {
  /**
   * `trigger:<id>`, `step:<id>`, `insert:<list>:<index>`, `end:main` (the end
   * of the main line), `lane-end:<list>` (where an if/else lane goes on) or
   * `bypass:<id>` (the way past a branch when no case applies).
   */
  readonly key: string;
  readonly kind: "trigger" | "step" | "insert" | "end" | "laneEnd" | "bypass" | "folded";
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
  readonly stepId?: string;
  readonly point?: InsertPoint;
  /** The insert point below a step's lanes, where they come together. */
  readonly join?: true;
  /** A step no run reaches, as a step before it ends the run. */
  readonly unreachable?: true;
  /** The list of the lane whose end this is, or that is folded here. */
  readonly lane?: string;
  /** A folded lane: its name in the folds, its name on the canvas and its steps. */
  readonly fold?: string;
  readonly name?: LaneName;
  readonly inner?: readonly string[];
}

/** The name of a lane: what the steps of a nested list are to the step that holds them. */
export type LaneName =
  | { readonly kind: "case"; readonly n: number; readonly when: string }
  | { readonly kind: "default" | "each" | "repeat" | "try" | "catch" | "finally" | "compensate" | "section" | "batch" | "steps" }
  /** An error path that does not end the run: after it the run goes on behind the try step. */
  | { readonly kind: "catchOn" }
  /** An empty "Sonst": when no case applies the run goes on behind the branch. */
  | { readonly kind: "defaultOn" }
  /** The guarded step of a try step whose error path only goes on. */
  | { readonly kind: "tryGoesOn" }
  | { readonly kind: "branch"; readonly n: number };

/** A frame drawn behind the steps of one nested list, with the lane's name. */
export interface LayoutFrame {
  readonly key: string;
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
  readonly name: LaneName;
  /** A lane with steps can be folded to one line: its name in the folds and whether it is. */
  readonly fold?: { readonly key: string; readonly folded: boolean };
}

/** The name of the nested list at `at` inside the step `step` at `pointer`. */
export function laneName(step: Item, pointer: string, at: string): LaneName {
  const rest = at.slice(pointer.length);
  const type = typeof step.type === "string" ? step.type.split("@")[0] : "";
  const numbered = /^\/(cases|branches)\/(\d+)\/steps$/.exec(rest);
  if (numbered !== null) {
    const index = Number(numbered[2]);
    if (numbered[1] === "branches") {
      return { kind: "branch", n: index + 1 };
    }
    const cases = Array.isArray(step.cases) ? step.cases : [];
    const found = cases[index];
    const when = isItem(found) && typeof found.when === "string" ? found.when : "";
    return { kind: "case", n: index + 1, when };
  }
  switch (rest) {
    case "/default":
      return { kind: "default" };
    case "/catch":
      return { kind: "catch" };
    case "/finally":
      return { kind: "finally" };
    case "/compensate":
      return { kind: "compensate" };
    default:
      break;
  }
  const byType: Record<string, LaneName["kind"]> = { for: "each", repeat: "repeat", try: "try", block: "section", batch: "batch" };
  return { kind: (byType[type ?? ""] ?? "steps") as "steps" };
}

/**
 * The lane's name on the canvas: an error path says that the run goes on
 * after it, and so does an empty "Sonst".
 */
export function lanePlaced(step: Item, pointer: string, at: string, items: readonly unknown[]): LaneName {
  const name = laneName(step, pointer, at);
  if (name.kind === "default" && items.length === 0) {
    return { kind: "defaultOn" };
  }
  if (name.kind === "try" && onlyGoesOn(step)) {
    return { kind: "tryGoesOn" };
  }
  return name.kind === "catch" && endIndex(items) < 0 ? { kind: "catchOn" } : name;
}

export interface LayoutEdge {
  readonly key: string;
  readonly from: string;
  readonly to: string;
  /** The way past a branch when no case applies, drawn dashed. */
  readonly variant?: "bypass";
}

export interface Layout {
  readonly nodes: readonly LayoutNode[];
  readonly edges: readonly LayoutEdge[];
  readonly frames: readonly LayoutFrame[];
  readonly width: number;
  readonly height: number;
}

type Item = Readonly<Record<string, unknown>>;

function isItem(value: unknown): value is Item {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** Whether the lane at `at` of the step ends in a node of its own (an if/else lane). */
function hasLaneEnd(step: Item, at: string): boolean {
  return isIfElse(step) && (at.endsWith("/cases/0/steps") || at.endsWith("/default"));
}

/** A branch without "Sonst" gets a column for the way past it. */
function hasBypass(step: Item): boolean {
  return typeof step.type === "string" && step.type.startsWith("switch@") && !Array.isArray(step.default);
}

/** The width of the columns of a step's lanes, the way past included. */
function cardHeight(step: Item): number {
  const end = typeof step.type === "string" && step.type.startsWith("end@");
  const long = (typeof step.when === "string" && step.when.trim() !== "") || (typeof step.message === "string" && step.message !== "");
  return end && long ? END_CARD_H : spacing.stepH;
}

function columns(step: Item, pointer: string): { items: readonly unknown[]; at: string; width: number; key: string; folded: boolean }[] {
  // An error path that only goes on ("Weitermachen") is no lane of its own:
  // the lane of the guarded step says it.
  const lists = nestedLists(step, pointer).filter(([, at]) => !(at === `${pointer}/catch` && onlyGoesOn(step)));
  return lists.map(([items, at]) => {
    const key = foldKey(String(step.id ?? ""), pointer, at);
    const folded = items.length > 0 && folds.has(key);
    return {
      items,
      at,
      key,
      folded,
      // Each lane is wide enough for its name in the left half of its frame.
      width: folded ? Math.max(spacing.stepW, LANE_MIN_W) : Math.max(listWidth(items, at), hasLaneEnd(step, at) ? LANE_END_W : 0, LANE_MIN_W),
    };
  });
}

function listWidth(items: readonly unknown[], pointer: string): number {
  return items.reduce<number>(
    (widest, item, index) => (isItem(item) ? Math.max(widest, stepWidth(item, `${pointer}/${index}`)) : widest),
    spacing.pointW,
  );
}

function stepWidth(step: Item, pointer: string): number {
  const nested = columns(step, pointer);
  if (nested.length === 0) {
    return spacing.stepW;
  }
  const bypass = hasBypass(step) ? spacing.gapX + BYPASS_W : 0;
  const width = nested.reduce((sum, c) => sum + c.width, 0) + spacing.gapX * (nested.length - 1) + bypass;
  return Math.max(spacing.stepW, width);
}

export function layout(definition: Definition, dense = false, folded: ReadonlySet<string> = NO_FOLDS): Layout {
  spacing = dense ? DENSE : PLAIN;
  folds = folded;
  try {
    return placed(definition);
  } finally {
    spacing = PLAIN;
    folds = NO_FOLDS;
  }
}

function placed(definition: Definition): Layout {
  const nodes: LayoutNode[] = [];
  const edges: LayoutEdge[] = [];
  const frames: LayoutFrame[] = [];
  const points = new Map(insertPoints(definition).map((p) => [`insert:${p.list}:${p.index}`, p]));
  const spec = definition.spec;
  const main = isItem(spec) && Array.isArray(spec.steps) ? spec.steps : [];
  const triggers = triggersOf(definition);

  const triggerRow = Math.max(spacing.pointW, triggers.length * spacing.stepW + Math.max(0, triggers.length - 1) * spacing.gapX);
  const width = Math.max(triggerRow, listWidth(main, MAIN));
  const centre = width / 2;

  // The centre of each list is set while it is placed.
  const centres = new Map<string, number>();
  const centreOf = (list: string): number => centres.get(list) ?? centre;

  const connect = (from: readonly string[], to: string, variant?: "bypass"): void => {
    for (const key of from) {
      edges.push({ key: `${key}>${to}`, from: key, to, ...(variant === undefined ? {} : { variant }) });
    }
  };

  const point = (list: string, index: number, y: number, from: readonly string[], join = false): string => {
    const key = `insert:${list}:${index}`;
    const found = points.get(key);
    nodes.push({
      key,
      kind: "insert",
      x: Math.round(centreOf(list) - spacing.pointW / 2),
      y,
      width: spacing.pointW,
      height: spacing.pointH,
      ...(found === undefined ? {} : { point: found }),
      ...(join ? { join: true as const } : {}),
    });
    connect(from, key);
    return key;
  };

  const place = (items: readonly unknown[], list: string, x: number, top: number, from: readonly string[], laneEnd = false) => {
    centres.set(list, x);
    let y = top;
    let exits = [point(list, 0, y, from)];
    y += spacing.pointH + spacing.gapY;
    // After a step that ends the run the list has no insert point, and the
    // steps after it (from the text view) have no way in.
    const end = endIndex(items);
    items.forEach((item, index) => {
      if (!isItem(item)) {
        return;
      }
      const id = String(item.id ?? "");
      const key = `step:${id}`;
      const unreachable = end >= 0 && index > end;
      nodes.push({
        key,
        kind: "step",
        x: Math.round(x - spacing.stepW / 2),
        y,
        width: spacing.stepW,
        height: cardHeight(item),
        stepId: id,
        ...(unreachable ? { unreachable: true as const } : {}),
      });
      connect(unreachable ? [] : exits, key);
      // An end has no way out, unless it ends the run only under a condition.
      exits = typeof item.type === "string" && item.type.startsWith("end@") && !conditional(item) ? [] : [key];
      y += cardHeight(item) + spacing.gapY;
      const nested = columns(item, `${list}/${index}`);
      if (nested.length > 0) {
        const bypass = hasBypass(item);
        const total = nested.reduce((a, c) => a + c.width, 0) + spacing.gapX * (nested.length - 1) + (bypass ? spacing.gapX + BYPASS_W : 0);
        let left = x - total / 2;
        y += LANE_TOP;
        let bottom = y;
        const joined: string[] = [];
        const placedColumns: { at: string; items: readonly unknown[]; left: number; width: number; key: string; folded: boolean }[] = [];
        nested.forEach((column) => {
          const name = lanePlaced(item, `${list}/${index}`, column.at, column.items);
          if (column.folded) {
            // A folded lane is one line: its name, its steps and their problems.
            const fold = `folded:${column.at}`;
            nodes.push({
              key: fold,
              kind: "folded",
              x: Math.round(left + column.width / 2 - spacing.stepW / 2),
              y,
              width: spacing.stepW,
              height: spacing.stepH,
              lane: column.at,
              fold: column.key,
              name,
              inner: stepsInside(column.items, column.at),
            });
            connect(unreachable ? [] : [key], fold);
            bottom = Math.max(bottom, y + spacing.stepH + spacing.gapY);
            // A lane that ends the run has no way out, folded or not.
            joined.push(...(endIndex(column.items) >= 0 ? [] : [fold]));
          } else {
            const placed = place(column.items, column.at, left + column.width / 2, y, unreachable ? [] : [key], hasLaneEnd(item, column.at));
            bottom = Math.max(bottom, placed.bottom);
            joined.push(...placed.exits);
          }
          placedColumns.push({ at: column.at, items: column.items, left, width: column.width, key: column.key, folded: column.folded });
          left += column.width + spacing.gapX;
        });
        // Every open lane gets a frame of the same height, so the lanes read
        // as one row; a folded lane's frame keeps to its one line, so it does
        // not stand empty beside long neighbours (feedback 2026-12-30).
        for (const column of placedColumns) {
          frames.push({
            key: `frame:${column.at}`,
            x: Math.round(column.left - LANE_PAD),
            y: y - LANE_PAD,
            width: Math.round(column.width + 2 * LANE_PAD),
            height: column.folded ? spacing.stepH + 2 * LANE_PAD : bottom - spacing.gapY - y + 2 * LANE_PAD,
            name: lanePlaced(item, `${list}/${index}`, column.at, column.items),
            ...(column.items.length > 0 ? { fold: { key: column.key, folded: column.folded } } : {}),
          });
        }
        // Without "Sonst" the run goes on past the branch when no case applies.
        if (bypass) {
          const past = `bypass:${id}`;
          nodes.push({ key: past, kind: "bypass", x: Math.round(left), y, width: BYPASS_W, height: BYPASS_H, stepId: id });
          connect(unreachable ? [] : [key], past, "bypass");
          joined.push(past);
          bottom = Math.max(bottom, y + BYPASS_H + spacing.gapY);
        }
        y = bottom + LANE_BOTTOM;
        // A step with a condition is skipped when it does not hold: when no
        // lane goes on, the way on starts at the step itself.
        exits = unreachable ? [] : joined.length === 0 && conditional(item) ? [key] : joined;
      }
      if (end >= 0 && index >= end) {
        exits = [];
        return;
      }
      exits = [point(list, index + 1, y, exits, nested.length > 0)];
      y += spacing.pointH + spacing.gapY;
    });
    // An if/else lane that goes on ends in a node of its own: there the
    // person decides where it goes on (ADR 0154: by drag and drop or menu).
    if (laneEnd && end < 0) {
      const key = `lane-end:${list}`;
      nodes.push({ key, kind: "laneEnd", x: Math.round(x - LANE_END_W / 2), y, width: LANE_END_W, height: LANE_END_H, lane: list });
      connect(exits, key);
      exits = [key];
      y += LANE_END_H + spacing.gapY;
    }
    return { bottom: y, exits };
  };

  let top = 0;
  const start: string[] = [];
  if (triggers.length === 0) {
    centres.set(TRIGGERS, centre);
    point(TRIGGERS, 0, 0, []);
    top = spacing.pointH + spacing.gapY;
  } else {
    let left = centre - (triggers.length * spacing.stepW + (triggers.length - 1) * spacing.gapX) / 2;
    for (const trigger of triggers) {
      const id = String(trigger.id ?? "");
      const key = `trigger:${id}`;
      nodes.push({ key, kind: "trigger", x: Math.round(left), y: 0, width: spacing.stepW, height: spacing.stepH, stepId: id });
      start.push(key);
      left += spacing.stepW + spacing.gapX;
    }
    top = spacing.stepH + spacing.gapY;
  }
  const { bottom, exits } = place(main, MAIN, centre, top, start);
  // The main line ends visibly, unless every way through it ends before.
  if (exits.length === 0) {
    return { nodes, edges, frames, width: Math.ceil(width), height: bottom };
  }
  nodes.push({ key: "end:main", kind: "end", x: Math.round(centre - END_W / 2), y: bottom, width: END_W, height: END_H });
  connect(exits, "end:main");
  return { nodes, edges, frames, width: Math.ceil(Math.max(width, END_W)), height: bottom + END_H };
}
