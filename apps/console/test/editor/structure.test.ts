import { describe, expect, it } from "vitest";
import schema from "../../../../packages/flow-definition/src/papaia_flow_definition/schema/workflow-v1beta1.json";
import {
  BUILTIN_TYPE_PATTERN,
  EditError,
  findStep,
  insertPoints,
  insertStep,
  insertTrigger,
  moveStep,
  PROVIDER_TYPE_PATTERN,
  removeStep,
  setNote,
  stepFromBlock,
  stepIds,
} from "../../src/editor/structure";
import { BLOCKS, emptyDraft, fiveSteps, keys, withoutUi } from "./fixtures";

const approval = BLOCKS[1]!;
const parallel = BLOCKS[4]!;

describe("insert points", () => {
  it("has one point between each two steps and one at the end of every branch", () => {
    const points = insertPoints(fiveSteps());
    // main list: 5 steps -> 6 points; branch 1: 1 step -> 2; branch 2: empty -> 1
    expect(points).toHaveLength(9);
    expect(points.filter((p) => p.list === "/spec/steps").map((p) => p.after)).toEqual([
      "request",
      "check",
      "lead",
      "both",
      "book",
      "done",
    ]);
    expect(points.filter((p) => p.list === "/spec/steps/2/branches/1/steps")).toEqual([
      { list: "/spec/steps/2/branches/1/steps", index: 0, after: null, owner: "both", branch: 2 },
    ]);
  });

  it("offers a trigger point only while the workflow has no trigger", () => {
    expect(insertPoints(emptyDraft())).toEqual([
      { list: "/spec/triggers", index: 0, after: null, owner: null, branch: 0 },
      { list: "/spec/steps", index: 0, after: null, owner: null, branch: 0 },
    ]);
    expect(insertPoints(fiveSteps()).some((p) => p.list === "/spec/triggers")).toBe(false);
  });
});

describe("insert and delete", () => {
  it("inserts at a point with a fresh id and without coordinates", () => {
    const after = insertStep(fiveSteps(), "/spec/steps", 2, stepFromBlock(fiveSteps(), approval));
    expect(stepIds(after)).toEqual(["check", "lead", "approval", "both", "mail", "book", "done"]);
    expect(findStep(after, "approval")?.step).toEqual({ id: "approval", type: "approval@1" });
    const again = insertStep(after, "/spec/steps", 0, stepFromBlock(after, approval));
    expect(stepIds(again)[0]).toBe("approval-2");
    expect([...keys(again)].filter((k) => ["x", "y", "position"].includes(k))).toEqual([]);
  });

  it("gives a container block its empty branches", () => {
    const after = insertStep(emptyDraft(), "/spec/steps", 0, stepFromBlock(emptyDraft(), parallel));
    expect(insertPoints(after).map((p) => p.list)).toContain("/spec/steps/0/branches/1/steps");
  });

  it("restores the definition when the inserted step is deleted", () => {
    const before = fiveSteps();
    const inserted = insertStep(before, "/spec/steps/2/branches/1/steps", 0, stepFromBlock(before, approval));
    expect(removeStep(inserted, "approval")).toEqual(before);
    expect(before).toEqual(fiveSteps());
  });

  it("deletes a step with its nested steps and their notes", () => {
    const noted = setNote(setNote(fiveSteps(), "mail", "an alle"), "book", "Kostenstelle");
    const after = removeStep(noted, "both");
    expect(stepIds(after)).toEqual(["check", "lead", "book", "done"]);
    expect(after.spec).toMatchObject({ ui: { notes: { book: "Kostenstelle" } } });
  });

  it("refuses unknown places, indexes and duplicate ids", () => {
    const draft = fiveSteps();
    expect(() => insertStep(draft, "/spec/steps/9/steps", 0, { id: "a", type: "set@1" })).toThrow(EditError);
    expect(() => insertStep(draft, "/spec/steps", 7, { id: "a", type: "set@1" })).toThrow(EditError);
    expect(() => insertStep(draft, "/spec/steps", 0, { id: "check", type: "set@1" })).toThrow(EditError);
    expect(() => insertStep(draft, "/spec/steps", 0, { id: "Bad Id", type: "set@1" })).toThrow(EditError);
    expect(() => removeStep(draft, "nope")).toThrow(EditError);
  });

  it("inserts a provider block from the catalog", () => {
    const provider = { type: "acme/mail-send@1", kind: "step", name: "Mail senden" } as const;
    const step = stepFromBlock(fiveSteps(), provider);
    expect(step).toEqual({ id: "acme-mail-send", type: "acme/mail-send@1" });
    const after = insertStep(fiveSteps(), "/spec/steps", 0, step);
    expect(findStep(after, "acme-mail-send")?.step).toEqual(step);
    const trigger = { type: "webhook/receive@1", kind: "trigger", name: "Webhook" } as const;
    expect(insertTrigger(emptyDraft(), stepFromBlock(emptyDraft(), trigger)).spec).toMatchObject({
      triggers: [{ id: "webhook-receive", type: "webhook/receive@1" }],
    });
  });

  it("refuses a type the definition schema refuses", () => {
    for (const type of ["Acme/x@1", "a/b/c@1", "acme/@1", "acme/x@0", "acme/x", "x.@1", "/x@1"]) {
      expect(() => insertStep(fiveSteps(), "/spec/steps", 0, { id: "a", type }), type).toThrow(EditError);
    }
  });

  it("checks types with the patterns of the definition schema", () => {
    const defs = schema.$defs as unknown as Record<string, { properties: { type: { anyOf: [{ enum: string[] }, { pattern: string }] } } }>;
    for (const name of ["step", "trigger"]) {
      const [builtin, provider] = defs[name]!.properties.type.anyOf;
      expect(PROVIDER_TYPE_PATTERN.source).toBe(new RegExp(provider.pattern).source);
      for (const type of builtin.enum) {
        expect(BUILTIN_TYPE_PATTERN.test(type), type).toBe(true);
      }
    }
  });

  it("sets the first trigger once", () => {
    const after = insertTrigger(emptyDraft(), stepFromBlock(emptyDraft(), BLOCKS[0]!));
    expect(after.spec).toMatchObject({ triggers: [{ id: "form", type: "form@1" }] });
    expect(() => insertTrigger(after, { id: "other", type: "form@1" })).toThrow(EditError);
  });
});

describe("move", () => {
  it("moves a step to another point and changes only the order", () => {
    const before = fiveSteps();
    const after = moveStep(before, "done", "/spec/steps", 1);
    expect(stepIds(after)).toEqual(["check", "done", "lead", "both", "mail", "book"]);
    expect(withoutUi(after)).not.toEqual(withoutUi(before));
    expect(moveStep(after, "done", "/spec/steps", 5)).toEqual(before);
  });

  it("moves into and out of a branch", () => {
    const into = moveStep(fiveSteps(), "check", "/spec/steps/2/branches/1/steps", 0);
    expect(findStep(into, "check")?.list).toBe("/spec/steps/1/branches/1/steps");
    const back = moveStep(into, "check", "/spec/steps", 0);
    expect(back).toEqual(fiveSteps());
  });

  it("refuses to move a step into itself", () => {
    expect(() => moveStep(fiveSteps(), "both", "/spec/steps/2/branches/0/steps", 0)).toThrow(EditError);
  });

  it("keeps the definition when the step stays where it is", () => {
    const before = fiveSteps();
    expect(moveStep(before, "lead", "/spec/steps", 1)).toBe(before);
    expect(moveStep(before, "lead", "/spec/steps", 2)).toBe(before);
  });
});

describe("notes", () => {
  it("keeps a note in spec.ui.notes without changing the behaviour", () => {
    const before = fiveSteps();
    const after = setNote(before, "lead", "  Vertretung beachten ");
    expect(after.spec).toMatchObject({ ui: { notes: { lead: "Vertretung beachten" } } });
    expect(withoutUi(after)).toEqual(withoutUi(before));
    const cleared = setNote(after, "lead", "");
    expect(cleared.spec).toMatchObject({ ui: { notes: {} } });
    expect(withoutUi(cleared)).toEqual(withoutUi(before));
  });

  it("keeps the definition when the note does not change", () => {
    const before = fiveSteps();
    expect(setNote(before, "lead", "   ")).toBe(before);
    const noted = setNote(before, "lead", "Vertretung");
    expect(setNote(noted, "lead", " Vertretung ")).toBe(noted);
  });

  it("refuses a note for an unknown step and a note that is too long", () => {
    expect(() => setNote(fiveSteps(), "nope", "x")).toThrow(EditError);
    expect(() => setNote(fiveSteps(), "lead", "x".repeat(2001))).toThrow(EditError);
  });
});
