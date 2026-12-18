import { describe, expect, it } from "vitest";
import { toCsv } from "../src/csv";

describe("a table as CSV (#66)", () => {
  it("quotes every cell, doubles quotes and uses the separator of the language", () => {
    expect(toCsv("de", [["Ablauf", "Dauer"], ['Urlaub "Sommer"', "4,5"]])).toBe('"Ablauf";"Dauer"\r\n"Urlaub ""Sommer""";"4,5"\r\n');
    expect(toCsv("en", [["a", "b"]])).toBe('"a","b"\r\n');
  });

  it("sets off a cell a spreadsheet would run as a formula", () => {
    expect(toCsv("de", [["=HYPERLINK(1)", "+1", "-2", "@x", "plain"]])).toBe(`"'=HYPERLINK(1)";"'+1";"'-2";"'@x";"plain"\r\n`);
  });
});
