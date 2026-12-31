import { describe, expect, it } from "vitest";
import de from "../src/i18n/validation.de.json";
import en from "../src/i18n/validation.en.json";
import { validationMessage } from "../src/i18n/validation";

describe("plain texts of the check codes", () => {
  it("has part 1, consequence and part 2 for every code in both languages", () => {
    expect(Object.keys(en.codes).sort()).toEqual(Object.keys(de.codes).sort());
    for (const catalogue of [de, en]) {
      for (const [code, entry] of Object.entries(catalogue.codes)) {
        expect(entry.what.trim(), code).not.toBe("");
        expect(entry.todo.trim(), code).not.toBe("");
        expect(Object.keys(catalogue.consequences), code).toContain(entry.consequence);
        expect(`${entry.what} ${entry.todo}`, code).not.toMatch(/FLOW-[A-Z]/);
      }
    }
  });

  it("fills step and field into the sentence of the table", () => {
    expect(validationMessage("de", "FLOW-REQUIRED-MISSING", { step: "Mail", field: "Betreff", kind: "Schritt" })).toEqual({
      what: "Im Schritt „Mail“ fehlt „Betreff“.",
      consequence: "Einreichen ist gesperrt.",
      todo: "Öffnen Sie den Schritt und füllen Sie das Feld aus.",
    });
    expect(validationMessage("en", "FLOW-NO-SUCH-CODE", {}).todo).not.toBe("");
  });

  it.each(["de", "en"] as const)("never shows a placeholder nobody filled (%s)", (lang) => {
    for (const code of Object.keys(de.codes)) {
      for (const values of [{}, { step: "" }, { step: "Mail" }]) {
        const { what, todo } = validationMessage(lang, code, values);
        expect(`${what} ${todo}`, code).not.toMatch(/(?<!\$)\{[a-z]+\}/);
        expect(what, code).not.toContain("„“");
        expect(what, code).not.toContain("“”");
        expect(what, code).not.toBe("");
        expect(todo, code).not.toBe("");
      }
    }
  });
});
