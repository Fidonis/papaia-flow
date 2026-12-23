// Start fields of a person's trigger (spec E Q1): reading and writing the
// trigger's input_schema keeps what the list cannot show and gives an
// unchanged schema back as it was.
import { describe, expect, it } from "vitest";
import { keyFromLabel, newField, readStartFields, startFieldProblems, writeStartFields, type StartField } from "../../src/editor/startFields";

const ONBOARDING = {
  type: "object",
  required: ["personnel_no", "start_date", "laptop"],
  additionalProperties: false,
  properties: {
    personnel_no: { type: "string", pattern: "^[0-9]{4,8}$" },
    given_name: { type: "string", minLength: 1, maxLength: 100, title: "Vorname", examples: ["Erika"] },
    start_date: { type: "string", format: "date" },
    department: { enum: ["hr", "it"], type: "string", description: "Abteilung" },
    laptop: { type: "boolean" },
    amount: { type: "number", minimum: 0, examples: [12.5] },
    note: { type: "string", maxLength: 4000 },
    address: { type: "object", properties: { city: { type: "string" } } },
    tags: { type: "array", items: { type: "string" } },
    level: { enum: [1, 2, 3] },
    translated: { type: "string", "x-title": { de: "Übersetzt", en: "Translated" } },
  },
};

function edit(fields: readonly StartField[], key: string, change: Partial<StartField>): StartField[] {
  return fields.map((f) => (f.key === key ? { ...f, ...change } : f));
}

describe("start fields of a trigger", () => {
  it("writes an unchanged schema back deep-equal", () => {
    const { fields } = readStartFields(ONBOARDING);
    expect(writeStartFields(fields, ONBOARDING)).toStrictEqual(ONBOARDING);
    expect(startFieldProblems(fields).size).toBe(0);
  });

  it("leaves a trigger without a schema without one, and keeps an empty one", () => {
    expect(writeStartFields(readStartFields(undefined).fields, undefined)).toBeUndefined();
    expect(writeStartFields([], { type: "object" })).toStrictEqual({ type: "object" });
  });

  it("reads the kinds it can show and keeps the others", () => {
    const { fields } = readStartFields(ONBOARDING);
    const kinds = Object.fromEntries(fields.map((f) => [f.key, f.kept ? "kept" : f.kind]));
    expect(kinds).toStrictEqual({
      personnel_no: "text",
      given_name: "text",
      start_date: "date",
      department: "choice",
      laptop: "boolean",
      amount: "number",
      note: "long",
      address: "kept",
      tags: "kept",
      level: "kept",
      translated: "kept",
    });
  });

  it("changes only what was edited", () => {
    const { fields } = readStartFields(ONBOARDING);
    let next = edit(fields, "given_name", { label: "Vorname der Person", required: true });
    next = edit(next, "amount", { example: "7" });
    const schema = writeStartFields(next, ONBOARDING) as { properties: Record<string, unknown>; required: string[] };
    expect(schema.properties.given_name).toStrictEqual({ type: "string", minLength: 1, maxLength: 100, title: "Vorname der Person", examples: ["Erika"] });
    expect(schema.properties.amount).toStrictEqual({ type: "number", minimum: 0, examples: [7] });
    expect(schema.required).toStrictEqual(["personnel_no", "start_date", "laptop", "given_name"]);
    expect(schema.properties.address).toStrictEqual(ONBOARDING.properties.address);
  });

  it("drops the keywords of the old kind when the kind changes", () => {
    const { fields } = readStartFields(ONBOARDING);
    const schema = writeStartFields(edit(fields, "given_name", { kind: "integer", example: "" }), ONBOARDING) as { properties: Record<string, unknown> };
    expect(schema.properties.given_name).toStrictEqual({ type: "integer", title: "Vorname" });
    const choice = writeStartFields(edit(fields, "laptop", { kind: "choice", options: ["klein", "groß", ""] }), ONBOARDING) as { properties: Record<string, unknown> };
    expect(choice.properties.laptop).toStrictEqual({ type: "string", enum: ["klein", "groß"] });
  });

  it("renames a key in the order of the fields and in required", () => {
    const { fields } = readStartFields(ONBOARDING);
    const schema = writeStartFields(edit(fields, "personnel_no", { key: "staff_no" }), ONBOARDING) as { properties: Record<string, unknown>; required: string[] };
    expect(Object.keys(schema.properties)[0]).toBe("staff_no");
    expect(schema.required).toStrictEqual(["staff_no", "start_date", "laptop"]);
  });

  it("writes a new schema for new fields", () => {
    const field = { ...newField(new Set()), label: "Menge", key: "menge", kind: "integer" as const, required: true, example: "3" };
    expect(writeStartFields([field], undefined)).toStrictEqual({ type: "object", properties: { menge: { type: "integer", title: "Menge", examples: [3] } }, required: ["menge"] });
  });

  it("removes a field and its required entry", () => {
    const { fields } = readStartFields(ONBOARDING);
    const schema = writeStartFields(fields.filter((f) => f.key !== "laptop"), ONBOARDING) as { properties: Record<string, unknown>; required: string[] };
    expect(schema.properties.laptop).toBeUndefined();
    expect(schema.required).toStrictEqual(["personnel_no", "start_date"]);
  });

  it("derives a key from a label", () => {
    expect(keyFromLabel("Größe der Bestellung", new Set())).toBe("groesse_der_bestellung");
    expect(keyFromLabel("2. Wahl", new Set())).toBe("feld_2_wahl");
    expect(keyFromLabel("Menge", new Set(["menge"]))).toBe("menge_2");
    expect(keyFromLabel("", new Set(["feld"]))).toBe("feld_2");
  });

  it("names the problems of new and edited fields, not of stored ones", () => {
    const stored = readStartFields({ type: "object", properties: { a: { type: "string" } } }).fields;
    expect(startFieldProblems(stored).size).toBe(0);
    const fresh = { ...newField(new Set(["a"])), key: "a", kind: "choice" as const, example: "x" };
    const found = startFieldProblems([...stored, fresh]);
    expect(found.get(fresh.uid)).toStrictEqual(["startFields.labelMissing", "startFields.keyTaken", "startFields.optionsMissing", "startFields.exampleInvalid"]);
    expect(startFieldProblems([{ ...fresh, label: "B", key: "1b", kind: "number", example: "zwölf" }]).get(fresh.uid)).toStrictEqual(["startFields.keyInvalid", "startFields.exampleInvalid"]);
    expect(startFieldProblems([{ ...fresh, label: "B", key: "b", kind: "date", example: "2026-02-30" }]).get(fresh.uid)).toStrictEqual(["startFields.exampleInvalid"]);
  });
});
