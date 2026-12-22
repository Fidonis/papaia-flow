// Ends, if/else lanes that rejoin later and error paths, as pure functions of
// the definition (structure.ts) and of the computed layout (layout.ts).
import { describe, expect, it } from "vitest";
import { layout, type LayoutNode } from "../../src/editor/layout";
import { checkDefinition } from "../../src/editor/form";
import {
  endLane,
  endsRun,
  ifElseLane,
  insertPoints,
  insideBatch,
  rejoinLater,
  rejoinTargets,
  setNote,
  unreachableSteps,
  unwrap,
  wrapInTry,
  type BlockChoice,
  type Definition,
} from "../../src/editor/structure";
import { BLOCKS } from "./fixtures";

const END: BlockChoice = { type: "end@1", kind: "step", name: "Ende", template: { outcome: "succeeded" } };
const SWITCH = "/spec/steps/0";
const CASE = `${SWITCH}/cases/0/steps`;
const OTHERWISE = `${SWITCH}/default`;

/** "Ist PDF?" with "PDF lesen" in the case, then "Benachrichtigen" and "Archivieren". */
function pdf(otherwise: unknown[] | null = []): Definition {
  const branch: Record<string, unknown> = {
    id: "pdf",
    type: "switch@1",
    cases: [{ when: "${trigger.data.content_type == 'application/pdf'}", steps: [{ id: "read", type: "docs/pdf_text@1" }] }],
  };
  if (otherwise !== null) {
    branch.default = otherwise;
  }
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "pdf", title: "PDF" },
    spec: {
      triggers: [{ id: "file", type: "files/new_file@1" }],
      steps: [branch, { id: "notify", type: "notify@1" }, { id: "archive", type: "artifact.put@1" }],
    },
  };
}

function node(nodes: readonly LayoutNode[], key: string): LayoutNode | undefined {
  return nodes.find((n) => n.key === key);
}

describe("ends of the run", () => {
  it("knows which steps end the run", () => {
    expect(endsRun({ type: "end@1", outcome: "failed" })).toBe(true);
    expect(endsRun({ type: "set@1" })).toBe(false);
    const ends = [{ id: "x", type: "end@1" }];
    expect(endsRun({ type: "switch@1", cases: [{ when: "${a}", steps: ends }], default: ends })).toBe(true);
    // Without "Sonst" a run where no case applies goes on.
    expect(endsRun({ type: "switch@1", cases: [{ when: "${a}", steps: ends }] })).toBe(false);
    expect(endsRun({ type: "try@1", steps: ends, catch: [] })).toBe(false);
    expect(endsRun({ type: "try@1", steps: ends, catch: ends })).toBe(true);
    expect(endsRun({ type: "for@1", steps: ends })).toBe(false);
  });

  it("offers no insert point after an end and marks the steps after it", () => {
    const ended = endLane(pdf(), "/spec/steps", "succeeded", END);
    expect(insertPoints(ended).filter((p) => p.list === "/spec/steps").map((p) => p.index)).toEqual([0, 1, 2, 3]);
    const raw = { ...pdf(), spec: { ...(pdf().spec as object), steps: [{ id: "stop", type: "end@1", outcome: "failed" }, { id: "late", type: "set@1" }] } };
    expect([...unreachableSteps(raw)]).toEqual(["late"]);
    const { nodes, edges } = layout(raw);
    expect(node(nodes, "step:late")?.unreachable).toBe(true);
    expect(edges.filter((e) => e.from === "step:stop" || e.to === "step:late")).toEqual([]);
  });

  it("ends the main line visibly, unless it ends with an end", () => {
    const { nodes, edges } = layout(pdf());
    expect(node(nodes, "end:main")?.kind).toBe("end");
    expect(edges.map((e) => e.to)).toContain("end:main");
    const ended = { ...pdf(), spec: { ...(pdf().spec as object), steps: [{ id: "stop", type: "end@1", outcome: "succeeded" }] } };
    expect(node(layout(ended).nodes, "end:main")).toBeUndefined();
  });

  it("draws no line out of an end into the join of its branch", () => {
    const ended = endLane(pdf(), OTHERWISE, "failed", END);
    const { nodes, edges } = layout(ended);
    const end = nodes.find((n) => n.kind === "step" && n.stepId === "end");
    expect(end).toBeDefined();
    expect(edges.filter((e) => e.from === "step:end")).toEqual([]);
    // The ended lane has no handle to go on; the other one has.
    expect(node(nodes, `lane-end:${OTHERWISE}`)).toBeUndefined();
    expect(node(nodes, `lane-end:${CASE}`)?.kind).toBe("laneEnd");
  });

  it("does not end a lane inside a batch", () => {
    const batch = { ...pdf(), spec: { ...(pdf().spec as object), steps: [{ id: "rows", type: "batch@1", items: "${x}", steps: [] }] } };
    expect(insideBatch(batch, "/spec/steps/0/steps")).toBe(true);
    expect(insideBatch(pdf(), OTHERWISE)).toBe(false);
    expect(() => endLane(batch, "/spec/steps/0/steps", "failed", END)).toThrow();
  });
});

describe("a branch without \"Sonst\"", () => {
  it("shows the way past it when no case applies", () => {
    const { nodes, edges } = layout(pdf(null));
    expect(node(nodes, "bypass:pdf")?.kind).toBe("bypass");
    expect(edges).toContainEqual({ key: "step:pdf>bypass:pdf", from: "step:pdf", to: "bypass:pdf", variant: "bypass" });
    expect(edges.map((e) => e.key)).toContain("bypass:pdf>insert:/spec/steps:1");
    expect(node(layout(pdf()).nodes, "bypass:pdf")).toBeUndefined();
  });
});

describe("an if/else lane that rejoins later", () => {
  it("knows the lanes of an if/else branch, and only those", () => {
    expect(ifElseLane(pdf(), CASE)).toMatchObject({ owner: "pdf", parent: "/spec/steps", index: 0, lane: "case" });
    expect(ifElseLane(pdf(), OTHERWISE)).toMatchObject({ lane: "default" });
    const three = pdf();
    const branch = ((three.spec as { steps: Record<string, unknown>[] }).steps[0] as { cases: unknown[] });
    branch.cases.push({ when: "${b}", steps: [] });
    expect(ifElseLane(three, CASE)).toBeNull();
    expect(rejoinTargets(three, CASE).points).toEqual([]);
  });

  it("offers the insert points after the next step of the branch's list", () => {
    expect(rejoinTargets(pdf(), CASE).points.map((p) => p.index)).toEqual([2, 3]);
    expect(rejoinTargets(pdf(null), CASE).points.map((p) => p.index)).toEqual([2, 3]);
  });

  it("offers nothing when the other way ends the run", () => {
    const ended = endLane(pdf(), OTHERWISE, "failed", END);
    expect(rejoinTargets(ended, CASE)).toEqual({ points: [], blocked: "otherEnds" });
    expect(() => rejoinLater(ended, CASE, 2)).toThrow();
  });

  it("moves the skipped steps into the other way, ids and notes kept", () => {
    const before = setNote(pdf(), "notify", "Bitte prüfen");
    const copy = structuredClone(before);
    const after = rejoinLater(before, CASE, 2);
    expect(before).toEqual(copy);
    const steps = (after.spec as { steps: Record<string, unknown>[] }).steps;
    expect(steps.map((s) => s.id)).toEqual(["pdf", "archive"]);
    expect(steps[0]?.default).toEqual([{ id: "notify", type: "notify@1" }]);
    expect((after.spec as { ui: { notes: Record<string, string> } }).ui.notes.notify).toBe("Bitte prüfen");
  });

  it("creates \"Sonst\" when the branch has none, and lets \"Sonst\" rejoin into the case", () => {
    const steps = (rejoinLater(pdf(null), CASE, 3).spec as { steps: Record<string, unknown>[] }).steps;
    expect(steps[0]?.default).toEqual([{ id: "notify", type: "notify@1" }, { id: "archive", type: "artifact.put@1" }]);
    const other = (rejoinLater(pdf(), OTHERWISE, 2).spec as { steps: Record<string, unknown>[] }).steps;
    expect((other[0]?.cases as { steps: unknown[] }[])[0]?.steps).toEqual([{ id: "read", type: "docs/pdf_text@1" }, { id: "notify", type: "notify@1" }]);
  });
});

describe("an error path around a step", () => {
  const guard = { id: "try", type: "try@1", steps: [], catch: [] };

  it("puts the step into a try step and takes it out again", () => {
    const noted = setNote(pdf(), "notify", "Wichtig");
    const wrapped = wrapInTry(noted, "notify", guard);
    const steps = (wrapped.spec as { steps: Record<string, unknown>[] }).steps;
    expect(steps[1]).toEqual({ id: "try", type: "try@1", steps: [{ id: "notify", type: "notify@1" }], catch: [] });
    expect(unwrap(wrapped, "try")).toEqual(noted);
  });

  it("ends the error path with a failure on request, and names an empty lane", () => {
    const wrapped = endLane(wrapInTry(pdf(), "notify", guard), "/spec/steps/1/catch", "failed", END);
    const steps = (wrapped.spec as { steps: Record<string, unknown>[] }).steps;
    expect(steps[1]?.catch).toEqual([{ id: "end", type: "end@1", outcome: "failed" }]);
    // An error path that does not end says that the run goes on after it.
    expect(layout(wrapInTry(pdf(), "notify", guard)).frames.find((f) => f.key === "frame:/spec/steps/1/catch")?.name).toEqual({ kind: "catchOn" });
    const empty = checkDefinition(wrapInTry(pdf(), "notify", guard), BLOCKS, "de").filter((p) => p.step === "try");
    expect(empty.map((p) => p.field)).toEqual(["lane:/spec/steps/1/catch"]);
  });

  it("names a case without a condition", () => {
    const open = pdf();
    ((open.spec as { steps: { cases: { when: string }[] }[] }).steps[0]!.cases[0]!).when = "";
    const found = checkDefinition(open, BLOCKS, "de").filter((p) => p.step === "pdf");
    expect(found.map((p) => p.field)).toEqual(["case-0", `lane:${OTHERWISE}`]);
  });
});
