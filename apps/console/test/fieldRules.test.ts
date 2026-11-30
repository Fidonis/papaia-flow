import { describe, expect, it } from "vitest";
import { checkFields, fieldMessage, fieldsOf, readErrors, readFields, valuesToSend } from "../src/fieldRules";

const SCHEMA = {
  type: "object",
  required: ["subject", "amount"],
  properties: {
    subject: { type: "string", title: "Betreff", maxLength: 5 },
    amount: { type: "number", title: "Betrag", minimum: 1, maximum: 5000 },
    day: { type: "string", format: "date", title: "Datum" },
    kind: { enum: ["travel", "training"], title: "Art" },
    urgent: { type: "boolean", title: "Eilig" },
    count: { type: "integer" },
    blob: { type: "object" },
  },
};

describe("form fields", () => {
  it("are derived from the schema like flow-api derives them", () => {
    const fields = fieldsOf(SCHEMA);
    expect(fields.map((f) => [f.name, f.kind, f.required])).toEqual([
      ["subject", "text", true],
      ["amount", "number", true],
      ["day", "date", false],
      ["kind", "choice", false],
      ["urgent", "boolean", false],
      ["count", "integer", false],
      ["blob", "other", false],
    ]);
    expect(fields[1]).toMatchObject({ label: "Betrag", min: 1, max: 5000 });
    expect(fields[5]?.label).toBe("count");
    expect(fieldsOf(null)).toEqual([]);
  });

  it("read from flow-api leave malformed entries out", () => {
    const fields = readFields([
      { name: "a", label: "A", kind: "number", required: true, min: 1, max: 2 },
      { name: "b", label: "B", kind: "weird", options: ["x", 1, {}] },
      { label: "no name" },
      "x",
    ]);
    expect(fields).toHaveLength(2);
    expect(fields[1]).toMatchObject({ kind: "other", options: ["x", 1], required: false });
    expect(readFields("x")).toEqual([]);
  });

  it("are checked in the browser with the server's rules", () => {
    const fields = fieldsOf(SCHEMA);
    expect(checkFields(fields, { subject: "", amount: "9000" })).toEqual([
      { field: "subject", rule: "required" },
      { field: "amount", rule: "range", min: 1, max: 5000 },
    ]);
    expect(checkFields(fields, { subject: "abcdef", amount: "x", day: "2026-02-30", count: "1.5" })).toEqual([
      { field: "subject", rule: "length", max: 5 },
      { field: "amount", rule: "type" },
      { field: "day", rule: "date" },
      { field: "count", rule: "type" },
    ]);
    expect(checkFields(fields, { subject: "Messe", amount: "12.5", day: "2026-12-03" })).toEqual([]);
  });

  it("send numbers as numbers and leave empty fields out", () => {
    const fields = fieldsOf(SCHEMA);
    expect(valuesToSend(fields, { subject: "Messe", amount: "12.5", day: "", kind: "travel", urgent: true })).toEqual({
      subject: "Messe",
      amount: 12.5,
      kind: "travel",
      urgent: true,
    });
  });

  it("name field and rule in plain text", () => {
    expect(fieldMessage("de", { field: "subject", rule: "required" }, "Betreff")).toBe("Bitte füllen Sie „Betreff“ aus.");
    expect(fieldMessage("de", { field: "amount", rule: "range", min: 1, max: 5000 }, "Betrag")).toBe(
      "„Betrag“ muss zwischen 1 und 5000 liegen.",
    );
    expect(fieldMessage("en", { field: "amount", rule: "range", min: 1 }, "Amount")).toBe("“Amount” does not fit.");
    expect(fieldMessage("en", { field: "s", rule: "length", max: 3 }, "S")).toBe("“S” may have at most 3 characters.");
    expect(fieldMessage("en", { field: "s", rule: "length" }, "S")).toBe("“S” does not fit.");
    expect(fieldMessage("en", { field: "d", rule: "date" }, "Day")).toBe("“Day” is not a valid date.");
    expect(fieldMessage("en", { field: "x", rule: "choice" }, "X")).toBe("“X” does not fit.");
  });

  it("read the errors of a 422 answer", () => {
    expect(readErrors([{ field: "a", rule: "range", min: 1, max: 2 }, { rule: "x" }, 3])).toEqual([
      { field: "a", rule: "range", min: 1, max: 2 },
    ]);
    expect(readErrors(undefined)).toEqual([]);
  });
});
