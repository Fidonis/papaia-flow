// Computed layout of the canvas (oberflaeche 6.1 no. 4): the console derives
// every position from the block structure, top to bottom, with the branches of
// a step next to each other. Nothing here is stored in the definition; the same
// structure always gives the same layout, so inserting and deleting a step
// brings back the layout from before.

import { insertPoints, MAIN, nestedLists, TRIGGERS, triggersOf, type Definition, type InsertPoint } from "./structure";

export const STEP_W = 240;
export const STEP_H = 72;
export const POINT_W = 32;
export const POINT_H = 32;
const GAP_Y = 16;
const GAP_X = 48;

export interface LayoutNode {
  /** `trigger:<id>`, `step:<id>` or `insert:<list>:<index>`. */
  readonly key: string;
  readonly kind: "trigger" | "step" | "insert";
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
  readonly stepId?: string;
  readonly point?: InsertPoint;
}

export interface LayoutEdge {
  readonly key: string;
  readonly from: string;
  readonly to: string;
}

export interface Layout {
  readonly nodes: readonly LayoutNode[];
  readonly edges: readonly LayoutEdge[];
  readonly width: number;
  readonly height: number;
}

type Item = Readonly<Record<string, unknown>>;

function isItem(value: unknown): value is Item {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function listWidth(items: readonly unknown[], pointer: string): number {
  return items.reduce<number>(
    (widest, item, index) => (isItem(item) ? Math.max(widest, stepWidth(item, `${pointer}/${index}`)) : widest),
    POINT_W,
  );
}

function stepWidth(step: Item, pointer: string): number {
  const nested = nestedLists(step, pointer);
  if (nested.length === 0) {
    return STEP_W;
  }
  const columns = nested.reduce((sum, [items, at]) => sum + listWidth(items, at), 0) + GAP_X * (nested.length - 1);
  return Math.max(STEP_W, columns);
}

export function layout(definition: Definition): Layout {
  const nodes: LayoutNode[] = [];
  const edges: LayoutEdge[] = [];
  const points = new Map(insertPoints(definition).map((p) => [`insert:${p.list}:${p.index}`, p]));
  const spec = definition.spec;
  const main = isItem(spec) && Array.isArray(spec.steps) ? spec.steps : [];
  const triggers = triggersOf(definition);

  const triggerRow = Math.max(POINT_W, triggers.length * STEP_W + Math.max(0, triggers.length - 1) * GAP_X);
  const width = Math.max(triggerRow, listWidth(main, MAIN));
  const centre = width / 2;

  // The centre of each list is set while it is placed.
  const centres = new Map<string, number>();
  const centreOf = (list: string): number => centres.get(list) ?? centre;

  const connect = (from: readonly string[], to: string): void => {
    for (const key of from) {
      edges.push({ key: `${key}>${to}`, from: key, to });
    }
  };

  const point = (list: string, index: number, y: number, from: readonly string[]): string => {
    const key = `insert:${list}:${index}`;
    const found = points.get(key);
    nodes.push({
      key,
      kind: "insert",
      x: Math.round(centreOf(list) - POINT_W / 2),
      y,
      width: POINT_W,
      height: POINT_H,
      ...(found === undefined ? {} : { point: found }),
    });
    connect(from, key);
    return key;
  };

  const place = (items: readonly unknown[], list: string, x: number, top: number, from: readonly string[]) => {
    centres.set(list, x);
    let y = top;
    let exits = [point(list, 0, y, from)];
    y += POINT_H + GAP_Y;
    items.forEach((item, index) => {
      if (!isItem(item)) {
        return;
      }
      const id = String(item.id ?? "");
      const key = `step:${id}`;
      nodes.push({ key, kind: "step", x: Math.round(x - STEP_W / 2), y, width: STEP_W, height: STEP_H, stepId: id });
      connect(exits, key);
      exits = [key];
      y += STEP_H + GAP_Y;
      const nested = nestedLists(item, `${list}/${index}`);
      if (nested.length > 0) {
        const widths = nested.map(([nestedItems, at]) => listWidth(nestedItems, at));
        let left = x - (widths.reduce((a, b) => a + b, 0) + GAP_X * (nested.length - 1)) / 2;
        let bottom = y;
        const joined: string[] = [];
        nested.forEach(([nestedItems, at], n) => {
          const columnWidth = widths[n] ?? POINT_W;
          const placed = place(nestedItems, at, left + columnWidth / 2, y, [key]);
          bottom = Math.max(bottom, placed.bottom);
          joined.push(...placed.exits);
          left += columnWidth + GAP_X;
        });
        y = bottom;
        exits = joined;
      }
      exits = [point(list, index + 1, y, exits)];
      y += POINT_H + GAP_Y;
    });
    return { bottom: y, exits };
  };

  let top = 0;
  const start: string[] = [];
  if (triggers.length === 0) {
    centres.set(TRIGGERS, centre);
    point(TRIGGERS, 0, 0, []);
    top = POINT_H + GAP_Y;
  } else {
    let left = centre - (triggers.length * STEP_W + (triggers.length - 1) * GAP_X) / 2;
    for (const trigger of triggers) {
      const id = String(trigger.id ?? "");
      const key = `trigger:${id}`;
      nodes.push({ key, kind: "trigger", x: Math.round(left), y: 0, width: STEP_W, height: STEP_H, stepId: id });
      start.push(key);
      left += STEP_W + GAP_X;
    }
    top = STEP_H + GAP_Y;
  }
  const { bottom } = place(main, MAIN, centre, top, start);
  return { nodes, edges, width: Math.ceil(width), height: bottom };
}
