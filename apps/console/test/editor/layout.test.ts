import { describe, expect, it } from "vitest";
import { laneName, layout, STEP_W, type LayoutNode } from "../../src/editor/layout";
import { insertPoints, insertStep, moveStep, removeStep, removeTrigger, stepFromBlock } from "../../src/editor/structure";
import { BLOCKS, emptyDraft, fiveSteps } from "./fixtures";

const approval = BLOCKS[1]!;

function at(nodes: readonly LayoutNode[], key: string): LayoutNode {
  const node = nodes.find((n) => n.key === key);
  if (node === undefined) {
    throw new Error(`no node ${key}`);
  }
  return node;
}

function overlap(a: LayoutNode, b: LayoutNode): boolean {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

describe("computed layout", () => {
  it("draws the trigger's insert point again after the trigger is removed (ADR 0211)", () => {
    const keysOf = layout(removeTrigger(fiveSteps(), "request")).nodes.map((n) => n.key);
    expect(keysOf[0]).toBe("insert:/spec/triggers:0");
    expect(keysOf).not.toContain("trigger:request");
  });

  it("is the same for the same structure", () => {
    expect(layout(fiveSteps())).toEqual(layout(fiveSteps()));
  });

  it("places the trigger on top and the steps below each other", () => {
    const { nodes } = layout(fiveSteps());
    const order = ["trigger:request", "step:check", "step:lead", "step:both", "step:book", "step:done"];
    const ys = order.map((key) => at(nodes, key).y);
    expect([...ys].sort((a, b) => a - b)).toEqual(ys);
    expect(new Set(order.map((key) => at(nodes, key).x + at(nodes, key).width / 2)).size).toBe(1);
  });

  it("puts the branches next to each other", () => {
    const { nodes } = layout(fiveSteps());
    const first = at(nodes, "step:mail");
    const second = at(nodes, "insert:/spec/steps/2/branches/1/steps:0");
    expect(second.x).toBeGreaterThan(first.x + first.width);
    expect(at(nodes, "step:book").y).toBeGreaterThan(first.y + first.height);
  });

  it("has a node for every insert point and no overlaps", () => {
    const { nodes } = layout(fiveSteps());
    expect(nodes.filter((n) => n.kind === "insert")).toHaveLength(insertPoints(fiveSteps()).length);
    for (const a of nodes) {
      for (const b of nodes) {
        if (a !== b) {
          expect(overlap(a, b), `${a.key} / ${b.key}`).toBe(false);
        }
      }
    }
  });

  it("derives the edges from the structure", () => {
    const { edges } = layout(fiveSteps());
    expect(edges).toContainEqual({ key: "trigger:request>insert:/spec/steps:0", from: "trigger:request", to: "insert:/spec/steps:0" });
    expect(edges.map((e) => e.to)).toContain("insert:/spec/steps/2/branches/0/steps:0");
    expect(edges.map((e) => e.from)).toContain("insert:/spec/steps/2/branches/1/steps:0");
  });

  it("keeps the layout when a step is inserted and deleted again", () => {
    const before = layout(fiveSteps());
    const inserted = insertStep(fiveSteps(), "/spec/steps", 2, stepFromBlock(fiveSteps(), approval));
    const during = layout(inserted);
    for (const key of ["trigger:request", "step:check", "step:lead"]) {
      expect(at(during.nodes, key)).toEqual(at(before.nodes, key));
    }
    expect(at(during.nodes, "step:book").y).toBeGreaterThan(at(before.nodes, "step:book").y);
    expect(layout(removeStep(inserted, "approval"))).toEqual(before);
  });

  it("recomputes the layout after a move", () => {
    const moved = moveStep(fiveSteps(), "done", "/spec/steps", 0);
    const { nodes } = layout(moved);
    expect(at(nodes, "step:done").y).toBeLessThan(at(nodes, "step:check").y);
  });

  it("lays out an empty draft with its two insert points and the end of the main line", () => {
    expect(layout(emptyDraft()).nodes.map((n) => n.key)).toEqual(["insert:/spec/triggers:0", "insert:/spec/steps:0", "end:main"]);
  });
});

describe("lanes of a step", () => {
  it("frames every lane of a step with the same height, without frames for plain steps", () => {
    const { frames, nodes } = layout(fiveSteps());
    const lanes = frames.filter((f) => f.key.startsWith("frame:/spec/steps/2/branches/"));
    expect(lanes.map((f) => f.name)).toEqual([
      { kind: "branch", n: 1 },
      { kind: "branch", n: 2 },
    ]);
    expect(new Set(lanes.map((f) => f.height)).size).toBe(1);
    // A frame holds the steps of its lane and lies below the step that holds it.
    const mail = at(nodes, "step:mail");
    const first = lanes[0]!;
    expect(mail.x).toBeGreaterThan(first.x);
    expect(mail.x + mail.width).toBeLessThan(first.x + first.width);
    expect(first.y).toBeGreaterThan(at(nodes, "step:both").y + at(nodes, "step:both").height);
    expect(frames).toHaveLength(lanes.length);
  });

  it("names the lanes by what they are to their step", () => {
    const branch = { type: "switch@1", cases: [{ when: "${a}", steps: [] }], default: [] };
    expect(laneName(branch, "/spec/steps/0", "/spec/steps/0/cases/0/steps")).toEqual({ kind: "case", n: 1, when: "${a}" });
    expect(laneName(branch, "/spec/steps/0", "/spec/steps/0/default")).toEqual({ kind: "default" });
    expect(laneName({ type: "for@1" }, "/p", "/p/steps")).toEqual({ kind: "each" });
    expect(laneName({ type: "try@1" }, "/p", "/p/catch")).toEqual({ kind: "catch" });
    expect(laneName({ type: "try@1" }, "/p", "/p/steps")).toEqual({ kind: "try" });
  });
});

describe("the dense layout of the compact editor", () => {
  const bottom = (nodes: readonly LayoutNode[]) => Math.max(...nodes.map((n) => n.y + n.height));

  it("draws the same nodes as slim lines, narrower and much closer", () => {
    const plain = layout(fiveSteps());
    const dense = layout(fiveSteps(), true);
    expect(dense.nodes.map((n) => n.key)).toEqual(plain.nodes.map((n) => n.key));
    const steps = dense.nodes.filter((n) => n.kind === "step" || n.kind === "trigger");
    expect(steps.length).toBeGreaterThan(0);
    // One line per step: at most 32 px high, narrower than the plain card.
    expect(Math.max(...steps.map((n) => n.height))).toBeLessThanOrEqual(32);
    expect(Math.max(...steps.map((n) => n.width))).toBeLessThan(STEP_W);
    // Insert points keep a target of 24 × 24 px (WCAG 2.5.8).
    const points = dense.nodes.filter((n) => n.kind === "insert");
    expect(points.every((n) => n.width >= 24 && n.height >= 24)).toBe(true);
    expect(bottom(dense.nodes)).toBeLessThan(bottom(plain.nodes) * 0.65);
    expect(dense.width).toBeLessThan(plain.width);
  });

  it("leaves the next plain layout as it was", () => {
    const before = layout(fiveSteps());
    layout(fiveSteps(), true);
    expect(layout(fiveSteps())).toEqual(before);
  });
});
