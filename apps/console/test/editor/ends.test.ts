// Ends, if/else lanes that rejoin later and error paths, as pure functions of
// the definition (structure.ts) and of the computed layout (layout.ts).
import { describe, expect, it } from "vitest";
import { layout, type LayoutNode } from "../../src/editor/layout";
import { checkDefinition } from "../../src/editor/form";
import {
  endLane,
  endsRun,
  forStorage,
  forwardReads,
  stepReads,
  ifElseLane,
  insertPoints,
  insideBatch,
  rejoinLater,
  rejoinTargets,
  setNote,
  unreachableSteps,
  unwrap,
  withElse,
  wrapInTry,
  type BlockChoice,
  type Definition,
} from "../../src/editor/structure";
import { BLOCKS } from "./fixtures";
import shipped from "../fixtures/templates.json";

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

  it("ends the run with a condition only when it holds", () => {
    const ends = [{ id: "x", type: "end@1" }];
    expect(endsRun({ type: "end@1", outcome: "skipped", when: "${steps.contract.output.status != 'signed'}" })).toBe(false);
    expect(endsRun({ type: "end@1", outcome: "skipped", when: "  " })).toBe(true);
    expect(endsRun({ type: "switch@1", when: "${a}", cases: [{ when: "${b}", steps: ends }], default: ends })).toBe(false);
    expect(endsRun({ type: "block@1", when: "${a}", steps: ends })).toBe(false);
    // A step after a conditional end is reached, with an insert point and a line to it.
    const raw = { ...pdf(), spec: { ...(pdf().spec as object), steps: [{ id: "stop", type: "end@1", outcome: "skipped", when: "${trigger.data.x == 1}" }, { id: "late", type: "set@1" }] } };
    expect([...unreachableSteps(raw)]).toEqual([]);
    expect(insertPoints(raw).filter((p) => p.list === "/spec/steps").map((p) => p.index)).toEqual([0, 1, 2]);
    const { nodes, edges } = layout(raw);
    expect(node(nodes, "step:late")?.unreachable).toBeFalsy();
    expect(edges.map((e) => e.from)).toContain("step:stop");
    expect(node(nodes, "end:main")?.kind).toBe("end");
    // A branch that only ends, under a condition, keeps its way out too.
    const branch = {
      ...pdf(),
      spec: { ...(pdf().spec as object), steps: [{ id: "gate", type: "switch@1", when: "${trigger.data.x == 1}", cases: [{ when: "${b}", steps: ends }], default: [{ id: "y", type: "end@1" }] }, { id: "late", type: "set@1" }] },
    };
    expect([...unreachableSteps(branch)]).toEqual([]);
    expect(layout(branch).edges.map((e) => e.from)).toContain("step:gate");
  });

  it("ends the run in parallel lanes as they run: any lane with join all, every lane with join any", () => {
    const ends = [{ id: "x", type: "end@1" }];
    const lanes = [{ id: "a", steps: ends }, { id: "b", steps: [{ id: "y", type: "set@1" }] }];
    expect(endsRun({ type: "parallel@1", branches: lanes })).toBe(true);
    expect(endsRun({ type: "parallel@1", join: "all", branches: lanes })).toBe(true);
    expect(endsRun({ type: "parallel@1", join: "any", branches: lanes })).toBe(false);
    expect(endsRun({ type: "parallel@1", join: "any", branches: [{ id: "a", steps: ends }, { id: "b", steps: [{ id: "z", type: "end@1" }] }] })).toBe(true);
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
    expect(rejoinTargets(ended, CASE)).toEqual({ points: [], blocked: "otherEnds", reads: null });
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

  it("names a case without a condition and an empty case, but not an empty \"Sonst\"", () => {
    const open = pdf();
    const branch = (open.spec as { steps: { cases: { when: string; steps: unknown[] }[] }[] }).steps[0]!;
    branch.cases[0]!.when = "";
    expect(checkDefinition(open, BLOCKS, "de").filter((p) => p.step === "pdf").map((p) => p.field)).toEqual(["case-0"]);
    branch.cases[0]!.steps = [];
    expect(checkDefinition(open, BLOCKS, "de").filter((p) => p.step === "pdf").map((p) => p.field)).toEqual(["case-0", `lane:${CASE}`]);
  });
});

describe("an empty \"Sonst\"", () => {
  it("lets the run after an if/else whose \"Sonst\" ends come only from the case", () => {
    const ended = layout(pdf([{ id: "stop", type: "end@1", outcome: "failed" }]));
    expect(ended.edges.filter((e) => e.to === "insert:/spec/steps:1").map((e) => e.from)).toEqual([`lane-end:${CASE}`]);
    expect(node(ended.nodes, "insert:/spec/steps:1")?.join).toBe(true);
    expect(ended.nodes.filter((n) => n.unreachable === true)).toEqual([]);
  });

  it("reads \"Sonst: weiter\" on the canvas", () => {
    expect(layout(pdf()).frames.find((f) => f.key === `frame:${OTHERWISE}`)?.name).toEqual({ kind: "defaultOn" });
    expect(layout(pdf([{ id: "stop", type: "end@1", outcome: "failed" }])).frames.find((f) => f.key === `frame:${OTHERWISE}`)?.name).toEqual({ kind: "default" });
  });

  it("is left out when stored and comes back when the draft is opened", () => {
    const stored = forStorage(pdf());
    expect((stored.spec as { steps: Record<string, unknown>[] }).steps[0]).not.toHaveProperty("default");
    expect(withElse(stored)).toEqual(pdf());
    // A full "Sonst" stays, and a draft without an empty one is passed on as it is.
    const full = pdf([{ id: "stop", type: "end@1", outcome: "failed" }]);
    expect(forStorage(full)).toBe(full);
    expect(withElse(full)).toBe(full);
  });

  it("is left out in a nested branch, and a branch of several cases gets none", () => {
    const nested: Definition = {
      spec: {
        steps: [
          { id: "guard", type: "try@1", steps: [{ id: "inner", type: "switch@1", cases: [{ when: "${a}", steps: [{ id: "x", type: "notify@1" }] }], default: [] }] },
          { id: "many", type: "switch@1", cases: [{ when: "${a}", steps: [{ id: "y", type: "notify@1" }] }, { when: "${b}", steps: [{ id: "z", type: "notify@1" }] }] },
        ],
      },
    };
    const stored = forStorage(nested);
    const steps = (stored.spec as { steps: { steps?: Record<string, unknown>[] }[] }).steps;
    expect(steps[0]?.steps?.[0]).not.toHaveProperty("default");
    expect(withElse(stored)).toEqual(nested);
    // The input is left untouched (the undo history keeps it).
    expect((nested.spec as { steps: { steps: Record<string, unknown>[] }[] }).steps[0]!.steps[0]).toHaveProperty("default");
  });
});

describe("the shipped templates", () => {
  const templates = Object.entries(shipped as unknown as Record<string, Definition>);

  it("are all there", () => {
    expect(templates.length).toBe(28);
  });

  it.each(templates)("%s: every step is reached and reads only steps that ran before", (_, definition) => {
    expect([...unreachableSteps(definition)]).toEqual([]);
    expect(layout(definition).nodes.filter((n) => n.unreachable === true).map((n) => n.key)).toEqual([]);
    // flow-api accepts every template: the console's check of forward reads agrees.
    expect(forwardReads(definition)).toEqual([]);
  });

  it("draws the way on after a conditional end (a2: withdrawn unless signed)", () => {
    const a2 = (shipped as unknown as Record<string, Definition>)["a2-onboarding"]!;
    const { nodes, edges } = layout(a2);
    expect(node(nodes, "step:withdrawn")?.kind).toBe("step");
    const out = edges.filter((e) => e.from === "step:withdrawn");
    expect(out.length).toBe(1);
    expect(node(nodes, "end:main")?.kind).toBe("end");
  });
});

describe("reads of other steps", () => {
  it("finds the steps a step reads in its own fields, not in the steps inside it", () => {
    expect([...stepReads({ id: "a", type: "set@1", input: { x: "${steps.read.output.text} ${steps['other'].output}" }, when: "${steps.gate.output.ok}" })].sort()).toEqual(["gate", "other", "read"]);
    expect([...stepReads({ id: "b", type: "switch@1", cases: [{ when: "${steps.c.output.x}", steps: [{ id: "d", type: "set@1", input: { y: "${steps.e.output}" } }] }] })]).toEqual(["c"]);
    expect([...stepReads({ id: "f", type: "set@1", input: { z: "steps.read.output.text" } })]).toEqual([]);
  });

  it("names a read of a later step, as flow-api does", () => {
    const later = {
      ...pdf(),
      spec: {
        ...(pdf().spec as object),
        steps: [
          { id: "early", type: "set@1", input: { x: "${steps.late.output.x}" } },
          { id: "late", type: "set@1" },
          { id: "box", type: "block@1", steps: [{ id: "inner", type: "set@1", input: { y: "${steps.box.output}" } }] },
          { id: "own", type: "block@1", when: "${steps.child.output.ok}", steps: [{ id: "child", type: "set@1" }] },
        ],
      },
    };
    expect(forwardReads(later)).toEqual([
      { reader: "early", read: "late" },
      { reader: "inner", read: "box" },
    ]);
    // An expression outside the steps belongs to no step: a read of a step there is a forward one.
    const outside = { ...later, spec: { ...(later.spec as object), concurrency: { key: "${steps.late.output.x}" } } };
    expect(forwardReads(outside)).toContainEqual({ reader: "", read: "late", place: "concurrency" });
    const found = checkDefinition(outside, BLOCKS, "de").find((p) => p.code === "FLOW-EXPR-FORWARD-REFERENCE" && p.step === "");
    expect(found?.what).toMatch(/^Der Schlüssel für gleichzeitige Läufe verwendet „.+“, der erst später läuft\.$/);
    expect(found?.nowhere).toBe(true);
    // A trigger's condition: named, and "Zum Feld" opens the trigger.
    const spec = later.spec as unknown as { triggers: Record<string, unknown>[] };
    const gated = { ...later, spec: { ...spec, triggers: [{ ...spec.triggers[0], when: "${steps.late.output.ok}" }] } };
    const atTrigger = checkDefinition(gated, BLOCKS, "de").find((p) => p.code === "FLOW-EXPR-FORWARD-REFERENCE" && p.values.step === "");
    expect(atTrigger?.step).toBe("file");
    expect(atTrigger?.nowhere).toBeUndefined();
    const inSteps = checkDefinition(later, BLOCKS, "de").filter((p) => p.code === "FLOW-EXPR-FORWARD-REFERENCE");
    expect(inSteps.map((p) => p.step)).toEqual(["early", "inner"]);
  });

  it("lets the notes and the reply into the conversation read any step, as flow-api does", () => {
    const after = { ...pdf(), spec: { ...(pdf().spec as object), notes: { summary: "${steps.read.output.text}" }, conversation: { reply: { text: "${steps.archive.output.id}" } } } };
    expect(forwardReads(after)).toEqual([]);
    expect(checkDefinition(after, BLOCKS, "de").filter((p) => p.code === "FLOW-EXPR-FORWARD-REFERENCE")).toEqual([]);
  });
});

describe("a rejoin that would break a read", () => {
  it("finds a reader after the block that holds the branch", () => {
    const definition = pdf();
    const spec = definition.spec as { steps: Record<string, unknown>[] };
    // The branch and "Benachrichtigen" in a block; after it, "Archivieren" reads "Benachrichtigen".
    spec.steps = [
      { id: "box", type: "block@1", steps: [spec.steps[0], { id: "notify", type: "notify@1" }] },
      { id: "archive", type: "artifact.put@1", input: { text: "${steps.notify.output.id}" } },
    ];
    const found = rejoinTargets(definition, "/spec/steps/0/steps/0/default");
    expect(found.points).toEqual([]);
    expect(found.reads).toEqual({ reader: "archive", read: "notify", missing: "/spec/steps/0/steps/0/default" });
  });

  /** "PDF lesen" in the case; "Ablegen" after the branch reads its text. */
  function reading(): Definition {
    const definition = pdf();
    const steps = (definition.spec as { steps: Record<string, unknown>[] }).steps;
    steps[1] = { id: "notify", type: "notify@1", input: { text: "${steps.read.output.text}" } };
    return definition;
  }

  it("refuses to move a step into \"Sonst\" that reads a step of the case", () => {
    const found = rejoinTargets(reading(), CASE);
    // Rejoining after "Benachrichtigen" moves it into "Sonst", where "PDF lesen" does not run.
    expect(found.points.map((p) => p.index)).toEqual([]);
    expect(found.blocked).toBe("reads");
    expect(found.reads).toEqual({ reader: "notify", read: "read", missing: OTHERWISE });
  });

  it("refuses a rejoin of \"Sonst\" whose skipped step a later step reads", () => {
    const definition = pdf([{ id: "fetch", type: "set@1" }]);
    const steps = (definition.spec as { steps: Record<string, unknown>[] }).steps;
    steps[1] = { id: "notify", type: "notify@1" };
    steps[2] = { id: "archive", type: "artifact.put@1", input: { text: "${steps.notify.output.id}" } };
    // After "Benachrichtigen": "Archivieren" reads it, but it does not run when "Sonst" is taken.
    const found = rejoinTargets(definition, OTHERWISE);
    expect(found.points.map((p) => p.index)).toEqual([3]);
    expect(found.blocked).toBeNull();
    expect(found.reads).toEqual({ reader: "archive", read: "notify", missing: OTHERWISE });
    const reads = { ...definition, spec: { ...(definition.spec as object), steps: [steps[0], steps[1], steps[2], { id: "last", type: "set@1", input: { x: "${steps.notify.output.id}" } }] } };
    const blocked = rejoinTargets(reads, OTHERWISE);
    // Only after "last": everything that reads "Benachrichtigen" then runs in the case with it.
    expect(blocked.points.map((p) => p.index)).toEqual([4]);
    expect(blocked.reads).toEqual({ reader: "archive", read: "notify", missing: OTHERWISE });
  });

  it("refuses to move a step into the case that reads a step of \"Sonst\" (a forward read flow-api refuses)", () => {
    const definition = pdf([{ id: "fetch", type: "set@1" }]);
    const steps = (definition.spec as { steps: Record<string, unknown>[] }).steps;
    steps[1] = { id: "notify", type: "notify@1", input: { text: "${steps.fetch.output.x}" } };
    const found = rejoinTargets(definition, OTHERWISE);
    expect(found.points).toEqual([]);
    expect(found.reads).toEqual({ reader: "notify", read: "fetch", missing: CASE });
    expect(() => rejoinLater(definition, OTHERWISE, 2)).toThrow();
    // Moved anyway (e.g. in the source), the check names the forward read, as flow-api would.
    const moved = pdf([{ id: "fetch", type: "set@1" }]);
    const branch = (moved.spec as { steps: { cases: { steps: unknown[] }[] }[] }).steps[0]!;
    branch.cases[0]!.steps.push({ id: "notify", type: "notify@1", input: { text: "${steps.fetch.output.x}" } });
    (moved.spec as { steps: unknown[] }).steps.splice(1, 1);
    expect(forwardReads(moved)).toEqual([{ reader: "notify", read: "fetch" }]);
  });
});
