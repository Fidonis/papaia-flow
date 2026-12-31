// A save flow-api refused for a finding the editor does not know itself is
// named in the list of problems, and a list of short names says its form at
// the field (walkthrough round 2, findings 1 and 2).
import { describe, expect, it } from "vitest";
import { refusedUnseen } from "../../src/editor/Editor";
import { fieldsOf, type Problem } from "../../src/editor/form";
import { valuesAt } from "../../src/editor/place";
import type { BlockChoice, Definition } from "../../src/editor/structure";
import { validationMessage } from "../../src/i18n/validation";

const DEFINITION = {
  apiVersion: "flow.papaia.io/v1beta1",
  kind: "Workflow",
  metadata: { name: "w", folder: "demo" },
  spec: { triggers: [{ id: "start", type: "manual@1" }], steps: [{ id: "check", type: "approval@1", outcomes: ["Freigeben"] }] },
} as unknown as Definition;

describe("a refused save the editor does not know", () => {
  it("is named at the step and field flow-api points to", () => {
    expect(refusedUnseen(DEFINITION, ["FLOW-SCHEMA-PATTERN"], "/spec/steps/0/outcomes/0", [], [], "de")).toEqual([
      { code: "FLOW-SCHEMA-PATTERN", step: "check", field: "outcomes", values: { step: "check", kind: "Schritt" } },
    ]);
  });

  it("is named for the whole workflow when the pointer names no step", () => {
    expect(refusedUnseen(DEFINITION, ["FLOW-X"], "/metadata", [], [], "de")).toEqual([{ code: "FLOW-X", step: "", field: "", values: {}, nowhere: true }]);
  });

  it("adds nothing while the list already shows a blocking finding, or without a refusal", () => {
    const shown: Problem[] = [{ code: "FLOW-REQUIRED-MISSING", step: "check", field: "assignees", values: {} }];
    expect(refusedUnseen(DEFINITION, ["FLOW-SCHEMA-PATTERN"], "/spec/steps/0/outcomes/0", shown, [], "de")).toEqual([]);
    expect(refusedUnseen(DEFINITION, [], "", [], [], "de")).toEqual([]);
  });
});

describe("the place of a finding of flow-api", () => {
  const blocks = [{ type: "approval@1", name: "Freigabe", settings: "step", schema: { type: "object", properties: { outcomes: { type: "array", title: "Ergebnisse" } } } }] as unknown as BlockChoice[];

  it("fills the sentence with the name of the step, not with its id", () => {
    const [found] = refusedUnseen(DEFINITION, ["FLOW-REL-UNKNOWN-CONNECTION"], "/spec/steps/0/connection", [], blocks, "de");
    expect(validationMessage("de", found!.code, found!.values).what).toBe("Die Verbindung im Schritt „Freigabe“ ist in dieser Installation nicht eingerichtet.");
  });

  it("names step, field and kind, also on a trigger", () => {
    expect(valuesAt(DEFINITION, "/spec/steps/0/outcomes/0", blocks, "de")).toEqual({ step: "Freigabe", field: "Ergebnisse", kind: "Schritt" });
    expect(valuesAt(DEFINITION, "/spec/triggers/0", blocks, "de")).toEqual({ step: "start", kind: "Auslöser" });
    expect(valuesAt(DEFINITION, "/metadata", blocks, "de")).toEqual({});
  });
});

describe("a list of short names", () => {
  it("carries the form of its entries", () => {
    const schema = { type: "object", properties: { outcomes: { type: "array", items: { type: "string", pattern: "^[a-z][a-z0-9_-]{0,62}$" } } } };
    expect(fieldsOf(schema, "de")[0]?.itemPattern).toBe("^[a-z][a-z0-9_-]{0,62}$");
  });
});

describe("a title with expressions", () => {
  it("reads a field of the trigger by its label and any other expression as «…»", async () => {
    const { readableTitle } = await import("../../src/editor/Editor");
    const definition = {
      ...DEFINITION,
      spec: { triggers: [{ id: "f", type: "form@1", input_schema: { type: "object", properties: { invoice_no: { type: "string", title: "Rechnungsnummer" } } } }], steps: [] },
    } as unknown as Definition;
    expect(readableTitle("Rechnung ${trigger.data.invoice_no} von ${trigger.data.supplier}", definition, "de")).toBe("Rechnung «Rechnungsnummer» von «supplier»");
    expect(readableTitle("Summe ${steps.sum.output.total}", definition, "de")).toBe("Summe «…»");
    expect(readableTitle("Ohne Ausdruck", definition, "de")).toBe("Ohne Ausdruck");
  });
});
