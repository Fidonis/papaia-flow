// "Beispiel" in words a person reads (ADR 0213): no expression, durations and
// decisions in words, lists as text.
import { describe, expect, it } from "vitest";
import { exampleValue } from "../../src/editor/inspector/ExampleSection";

const de = { lang: "de" as const };

describe("a value of the example", () => {
  it("names a value of the trigger or a step instead of showing the expression", () => {
    expect(exampleValue("${trigger.data.amount}", de)).toBe("Wert aus Auslöser › amount");
    expect(exampleValue("${steps.rows.output.rows}", de)).toBe("Wert aus Schritt „rows“ › rows");
    expect(exampleValue("${trigger.data.amount}", { ...de, sources: [{ reference: "${trigger.data.amount}", label: "Betrag aus Auslöser" }] })).toBe(
      "Betrag aus Auslöser",
    );
    expect(exampleValue("Rechnung ${trigger.data.number} ist da.", de)).toBe("Rechnung [Wert aus Auslöser › number] ist da.");
    expect(exampleValue("${has(previous.again) ? 1 : 2}", de)).toBe("berechneter Wert");
  });

  it("says durations, decisions, lists and yes or no in words", () => {
    expect(exampleValue("3bd", de, "due")).toBe("3 Werktage");
    expect(exampleValue("PT2H", de)).toBe("2 Stunden");
    expect(exampleValue("approve", de, "decision")).toBe("Genehmigt");
    expect(exampleValue(["approve", "reject"], de, "outcomes")).toBe("Genehmigt, Abgelehnt");
    expect(exampleValue({ groups: ["kostenstelle-1200"] }, de, "assignees")).toBe("Gruppen: kostenstelle-1200");
    expect(exampleValue(true, de)).toBe("ja");
    expect(exampleValue(1250, de)).toBe("1.250");
    expect(exampleValue([{ nummer: "B-17" }], de)).toBe("1 Eintrag");
    expect(exampleValue({ ref: "art-4711" }, de)).toBe("eine Datei");
    expect(exampleValue("on", { ...de, options: () => [{ value: "on", label: "Eingeschaltet" }] }, "mode")).toBe("Eingeschaltet");
  });
});
