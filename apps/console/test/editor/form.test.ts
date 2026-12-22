import { describe, expect, it } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { checkDefinition, fieldsOf, missingTexts, withValues } from "../../src/editor/form";
import type { Definition } from "../../src/editor/structure";
import { ENTRIES } from "./catalog.fixtures";

const { blocks } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");
const mail = blocks.find((b) => b.type === "mail/send@1")!;

function draft(input: Record<string, unknown>): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "notice" },
    spec: {
      triggers: [{ id: "form", type: "form@1" }],
      steps: [
        { id: "lead", type: "approval@1" },
        { id: "mail-send", type: "mail/send@1", title: "Bestätigung", input },
      ],
    },
  };
}

describe("form from the block schema", () => {
  it("makes one field per simple property with label and help in the page language", () => {
    const fields = fieldsOf(mail.schema, "de");
    expect(fields.map((f) => [f.name, f.kind, f.label, f.required])).toEqual([
      ["to", "text", "Empfänger", true],
      ["subject", "text", "Betreff", true],
      ["priority", "choice", "Wichtigkeit", false],
      ["copies", "integer", "Kopien", false],
      ["urgent", "boolean", "Dringend", false],
      ["headers", "json", "Kopfzeilen", false],
    ]);
    expect(fields[0]?.help).toBe("Adresse, an die die Nachricht geht.");
    expect(fields[2]?.options).toEqual([
      { value: "low", label: "niedrig" },
      { value: "normal", label: "normal" },
      { value: "high", label: "hoch" },
    ]);
    expect(fields[3]).toMatchObject({ min: 0, max: 5 });
    expect(fieldsOf(mail.schema, "en")[1]?.label).toBe("Subject");
  });

  it("shows a nested value as JSON under the further settings, never as an expression", () => {
    expect(fieldsOf(mail.schema, "de").find((f) => f.name === "headers")).toMatchObject({ kind: "json", label: "Kopfzeilen", level: "more" });
  });

  it("names every required field without label or help in both languages", () => {
    expect(missingTexts(mail.schema)).toEqual([]);
    expect(
      missingTexts({
        type: "object",
        required: ["a", "b"],
        properties: { a: { type: "string", "x-title": { de: "A" } }, b: { type: "string", title: "B" } },
      }),
    ).toEqual(["a: label en", "a: help de", "a: help en", "b: label de", "b: label en", "b: help de", "b: help en"]);
  });

  it("writes the values to the step and leaves empty ones out", () => {
    const next = withValues(draft({}), "mail-send", "input", { to: "a@example.test", subject: "", copies: 2, urgent: false });
    const steps = (next.spec as { steps: { input?: unknown }[] }).steps;
    expect(steps[1]?.input).toEqual({ to: "a@example.test", copies: 2, urgent: false });
  });
});

describe("plain check of the configuration", () => {
  it("reports a missing required value at its step and field", () => {
    expect(checkDefinition(draft({ to: "a@example.test" }), blocks, "de")).toEqual([
      { code: "FLOW-REQUIRED-MISSING", step: "mail-send", field: "subject", values: { step: "Bestätigung", field: "Betreff" } },
    ]);
  });

  it("reports a value taken from a step that is not there", () => {
    const problems = checkDefinition(draft({ to: "${steps.gone.output.mail}", subject: "Antrag ${steps.lead.output.outcome}" }), blocks, "de");
    expect(problems).toEqual([
      { code: "FLOW-REF-MISSING", step: "mail-send", field: "to", values: { step: "Bestätigung", value: "steps.gone.output.mail" } },
    ]);
  });

  it("finds nothing in a complete configuration", () => {
    expect(checkDefinition(draft({ to: "a@example.test", subject: "Hallo" }), blocks, "de")).toEqual([]);
  });
});

describe("check of the trigger (ADR 0211)", () => {
  const withTriggers = (triggers: unknown[], input: Record<string, unknown>, when?: string): Definition => {
    const base = draft(input);
    const spec = base.spec as Record<string, unknown>;
    const steps = (spec.steps as Record<string, unknown>[]).map((s) => (s.id === "mail-send" && when !== undefined ? { ...s, when } : s));
    return { ...base, spec: { ...spec, triggers, steps } };
  };
  const reading = { to: "${trigger.data.mail}", subject: "Antrag ${trigger.data['number']}" };

  it("names a draft without a trigger first, and every read of the trigger's data", () => {
    expect(checkDefinition(withTriggers([], reading, "${trigger.data.amount > 5}"), blocks, "de")).toEqual([
      { code: "FLOW-TRIGGER-MISSING", step: "", field: "", values: {} },
      { code: "FLOW-REF-MISSING", step: "mail-send", field: "to", values: { step: "Bestätigung", value: "trigger.data.mail" } },
      { code: "FLOW-REF-MISSING", step: "mail-send", field: "subject", values: { step: "Bestätigung", value: "trigger.data.number" } },
      { code: "FLOW-REF-MISSING", step: "mail-send", field: "when", values: { step: "Bestätigung", value: "trigger.data.amount" } },
    ]);
  });

  it("reads the trigger's data also in a step's name and in the cases of a branch", () => {
    const base = withTriggers([], { to: "a@example.test", subject: "Hallo" });
    const spec = base.spec as Record<string, unknown>;
    const steps = [
      ...(spec.steps as unknown[]),
      { id: "kind", type: "switch@1", title: "Rechnung ${trigger.data.invoice}", cases: [{ when: "${trigger.data.type == 'pdf'}", steps: [{ id: "noop", type: "set@1" }] }] },
    ];
    const found = checkDefinition({ ...base, spec: { ...spec, steps } }, blocks, "de").filter((p) => p.step === "kind");
    expect(found.map((p) => [p.field, p.values.value])).toEqual([
      ["title", "trigger.data.invoice"],
      ["cases", "trigger.data.type"],
    ]);
  });

  it("names a field none of the triggers brings when all of them declare their data", () => {
    const form = { id: "form", type: "form@1", input_schema: { type: "object", properties: { mail: { type: "string" } } } };
    expect(checkDefinition(withTriggers([form], reading), blocks, "de")).toEqual([
      { code: "FLOW-REF-MISSING", step: "mail-send", field: "subject", values: { step: "Bestätigung", value: "trigger.data.number" } },
    ]);
  });

  it("names nothing while a trigger declares no data, and ignores trigger.id and trigger.started_by", () => {
    expect(checkDefinition(withTriggers([{ id: "form", type: "form@1" }], reading), blocks, "de")).toEqual([]);
    const form = { id: "form", type: "form@1", input_schema: { type: "object", properties: {} } };
    expect(checkDefinition(withTriggers([form], { to: "${trigger.started_by}", subject: "${trigger.id}" }), blocks, "de")).toEqual([]);
  });
});
