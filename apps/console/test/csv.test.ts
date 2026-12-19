import { describe, expect, it } from "vitest";
import { createHash } from "node:crypto";
import { csvChecksum, toCsv } from "../src/csv";

describe("a table as CSV (#66)", () => {
  it("quotes every cell, doubles quotes and uses the separator of the language", () => {
    expect(toCsv("de", [["Ablauf", "Dauer"], ['Urlaub "Sommer"', "4,5"]])).toBe('"Ablauf";"Dauer"\r\n"Urlaub ""Sommer""";"4,5"\r\n');
    expect(toCsv("en", [["a", "b"]])).toBe('"a","b"\r\n');
  });

  it("sets off a cell a spreadsheet would run as a formula", () => {
    expect(toCsv("de", [["=HYPERLINK(1)", "+1", "-2", "@x", "plain"]])).toBe(`"'=HYPERLINK(1)";"'+1";"'-2";"'@x";"plain"\r\n`);
  });
});

describe("the checksum of an export (#66 study)", () => {
  it("is the SHA-256 of the downloaded bytes, byte order mark included", async () => {
    const csv = toCsv("de", [["Zeit", "Aktion"]]);
    const expected = createHash("sha256").update("\uFEFF" + csv, "utf8").digest("hex");
    expect(await csvChecksum(csv)).toBe(expected);
  });
});
