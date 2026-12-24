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
  noteOf,
  removeStep,
  removeTrigger,
  replaceTrigger,
  setNote,
  stepFromBlock,
  stepIds,
} from "../../src/editor/structure";
import type { Definition } from "../../src/editor/structure";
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

  it("gives a new schedule the rule its form shows at first, and keeps a rule of the template", () => {
    const schedule = { type: "schedule/cron@1", kind: "trigger", name: "Zeitplan" } as const;
    const step = stepFromBlock(emptyDraft(), schedule);
    expect((step.config as { cron: string }).cron).toBe("0 8 * * 1-5");
    expect(typeof (step.config as { timezone: string }).timezone).toBe("string");
    const kept = stepFromBlock(emptyDraft(), { ...schedule, template: { config: { cron: "0 7 * * 1", timezone: "Europe/Berlin" } } });
    expect(kept.config).toEqual({ cron: "0 7 * * 1", timezone: "Europe/Berlin" });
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

  it("sets the first trigger once; another one replaces it instead (ADR 0211)", () => {
    const after = insertTrigger(emptyDraft(), stepFromBlock(emptyDraft(), BLOCKS[0]!));
    expect(after.spec).toMatchObject({ triggers: [{ id: "form", type: "form@1" }] });
    // insertTrigger stays strict; a second trigger goes in through replaceTrigger.
    expect(() => insertTrigger(after, { id: "other", type: "form@1" })).toThrow(EditError);
    expect(replaceTrigger(after, "form", { id: "manual", type: "manual@1" }).spec).toMatchObject({ triggers: [{ id: "manual", type: "manual@1" }] });
  });
});

describe("triggers", () => {
  const twoTriggers = (): Definition => ({
    ...fiveSteps(),
    spec: {
      ...(fiveSteps().spec as Record<string, unknown>),
      triggers: [
        { id: "request", type: "form@1", title: "Bestellantrag" },
        { id: "nightly", type: "schedule/cron@1" },
      ],
    },
  });

  it("removes a trigger with its note and leaves the input untouched", () => {
    const before = setNote(fiveSteps(), "request", "Kommt aus dem Intranet");
    const frozen = JSON.stringify(before);
    const after = removeTrigger(before, "request");
    expect(JSON.stringify(before)).toBe(frozen);
    expect(after.spec).toMatchObject({ triggers: [] });
    expect(noteOf(after, "request")).toBe("");
    expect(stepIds(after)).toEqual(stepIds(before));
    expect(insertPoints(after)[0]).toEqual({ list: "/spec/triggers", index: 0, after: null, owner: null, branch: 0 });
    expect(() => removeTrigger(after, "request")).toThrow(EditError);
    expect(() => removeTrigger(before, "check")).toThrow(EditError);
  });

  it("replaces a trigger at its index, moves its note and checks the new id", () => {
    const before = setNote(twoTriggers(), "request", "Kommt aus dem Intranet");
    const after = replaceTrigger(before, "request", { id: "manual", type: "manual@1" });
    expect((after.spec as { triggers: unknown[] }).triggers).toEqual([{ id: "manual", type: "manual@1" }, { id: "nightly", type: "schedule/cron@1" }]);
    expect(noteOf(after, "manual")).toBe("Kommt aus dem Intranet");
    expect(noteOf(after, "request")).toBe("");
    // The old id is free again; a taken one or a bad type is refused.
    expect(replaceTrigger(before, "request", { id: "request", type: "api@1" }).spec).toMatchObject({ triggers: [{ id: "request", type: "api@1" }, {}] });
    expect(() => replaceTrigger(before, "request", { id: "check", type: "api@1" })).toThrow(EditError);
    expect(() => replaceTrigger(before, "request", { id: "x", type: "Bad" })).toThrow(EditError);
    expect(() => replaceTrigger(before, "gone", { id: "x", type: "api@1" })).toThrow(EditError);
  });

  it("lets a trigger of the same block keep the id it replaces", () => {
    const formed = insertTrigger(emptyDraft(), stepFromBlock(emptyDraft(), BLOCKS[0]!));
    expect(stepFromBlock(formed, BLOCKS[0]!).id).toBe("form-2");
    expect(stepFromBlock(removeTrigger(formed, "form"), BLOCKS[0]!).id).toBe("form");
  });

  it("keeps a note on a trigger", () => {
    expect(noteOf(setNote(fiveSteps(), "request", " Start "), "request")).toBe("Start");
    expect(() => setNote(fiveSteps(), "nobody", "x")).toThrow(EditError);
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

describe("the person's mode follows the triggers (ADR 0214)", () => {
  const mine = (): Definition => ({ ...emptyDraft(), spec: { run_as: { mode: "caller" }, triggers: [], steps: [] } });
  const mode = (d: Definition): unknown => ((d.spec as Record<string, unknown>).run_as as Record<string, unknown>).mode;

  it("runs as the owner once a trigger starts by itself, and as the caller again without one", () => {
    const scheduled = insertTrigger(mine(), { id: "t", type: "schedule/cron@1" });
    expect(mode(scheduled)).toBe("owner");
    const byHand = replaceTrigger(scheduled, "t", { id: "t", type: "manual@1" });
    expect(mode(byHand)).toBe("caller");
    expect(mode(removeTrigger(scheduled, "t"))).toBe("caller");
  });

  it("leaves a provider's webhook, a service account and a service section alone", () => {
    expect(mode(insertTrigger(mine(), { id: "t", type: "webhook/receive@1" }))).toBe("caller");
    const service: Definition = { ...emptyDraft(), spec: { run_as: { mode: "service", identity: "svc-flow-demo" }, triggers: [], steps: [] } };
    expect(mode(insertTrigger(service, { id: "t", type: "schedule/cron@1" }))).toBe("service");
    const section: Definition = {
      ...emptyDraft(),
      spec: { run_as: { mode: "caller", identity: "svc-flow-demo" }, triggers: [], steps: [{ id: "b", type: "block@1", as: "service", steps: [] }] },
    };
    expect(mode(insertTrigger(section, { id: "t", type: "schedule/cron@1" }))).toBe("caller");
  });
});
