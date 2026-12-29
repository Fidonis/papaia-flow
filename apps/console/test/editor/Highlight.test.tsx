// Values in a text field stand out (feedback 2026-12-29): marked in place,
// an unknown one in another colour, and named in words below the field.
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { Highlighted, readable, segments, UsedValues } from "../../src/editor/Highlight";
import type { Source } from "../../src/editor/form";

afterEach(cleanup);

const SOURCES: readonly Source[] = [
  { reference: "${trigger.data.subject}", label: "Betreff", sample: "Urlaub", origin: "Betreff aus dem Start" },
  { reference: "${steps.decide.output.decision}", label: "Entscheidung", sample: "approved", origin: "Entscheidung aus Schritt „Entscheiden“" },
];

const TEXT = "Antrag ${trigger.data.subject} entschieden: ${steps.decide.output.decision} von ${steps.gone.output.x}";

describe("values in a text field", () => {
  it("splits the text into plain parts and values with their source", () => {
    const parts = segments(TEXT, SOURCES);
    expect(parts.map((p) => ("reference" in p ? [p.reference, p.source?.label ?? null] : p.text))).toEqual([
      "Antrag ",
      ["${trigger.data.subject}", "Betreff"],
      " entschieden: ",
      ["${steps.decide.output.decision}", "Entscheidung"],
      " von ",
      ["${steps.gone.output.x}", null],
    ]);
  });

  it("marks each value over the field, an unknown one apart, without catching the pointer", () => {
    const { container } = render(
      <Highlighted value={TEXT} sources={SOURCES}>
        <textarea value={TEXT} readOnly />
      </Highlighted>,
    );
    const layer = container.querySelector(".flow-editor-hl-marks")!;
    expect(layer.getAttribute("aria-hidden")).toBe("true");
    expect(layer.textContent).toBe(TEXT);
    const marks = [...layer.querySelectorAll("mark")];
    expect(marks.map((m) => [m.textContent, m.hasAttribute("data-unknown")])).toEqual([
      ["${trigger.data.subject}", false],
      ["${steps.decide.output.decision}", false],
      ["${steps.gone.output.x}", true],
    ]);
  });

  it("draws no marks for a text without values", () => {
    const { container } = render(
      <Highlighted value="nur Text" sources={SOURCES}>
        <input value="nur Text" readOnly />
      </Highlighted>,
    );
    expect(container.querySelector(".flow-editor-hl-marks")).toBeNull();
  });

  it("reads a value in the name of a step as a placeholder", () => {
    expect(readable("Entscheidung aus Schritt „Antrag: ${trigger.data.subject}“")).toBe("Entscheidung aus Schritt „Antrag: ‹subject›“");
  });

  it("names the values in words once each and says which one does not exist", () => {
    const { container } = render(<UsedValues id="o" lang="de" value={TEXT + " ${trigger.data.subject}"} sources={SOURCES} />);
    expect([...container.querySelectorAll("mark")].map((m) => m.textContent)).toEqual([
      "Betreff aus dem Start",
      "Entscheidung aus Schritt „Entscheiden“",
      "${steps.gone.output.x} – diesen Wert gibt es an dieser Stelle nicht",
    ]);
    expect(container.textContent?.startsWith("Kommt aus: ")).toBe(true);
  });
});
