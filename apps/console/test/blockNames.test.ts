import { describe, expect, it, vi } from "vitest";
import { readBlockNames } from "../src/blockNames";

const json = (status: number, body: unknown) => vi.fn(async () => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));

describe("the names of the blocks for the run view", () => {
  it("names a block by its type, an older revision by its name, a locked one all the same", async () => {
    const names = await readBlockNames(
      "de",
      json(200, {
        entries: [
          { type: "files/write_file@2", kind: "action", origin: "provider", title: { en: "Write a file", de: "Datei schreiben" } },
          { type: "sql/query@1", kind: "action", origin: "provider", title: { en: "Query" }, locked: { reason: { en: "No connection" } } },
        ],
      }),
    );
    expect(names("files/write_file@2")).toBe("Datei schreiben");
    expect(names("files/write_file@1")).toBe("Datei schreiben");
    expect(names("sql/query@1")).toBe("Query");
    expect(names("other/thing@1")).toBeUndefined();
  });

  it("names nothing without the catalogue", async () => {
    expect((await readBlockNames("de", json(403, {})))("files/write_file@1")).toBeUndefined();
    expect((await readBlockNames("de", json(200, { entries: "x" })))("files/write_file@1")).toBeUndefined();
  });
});
