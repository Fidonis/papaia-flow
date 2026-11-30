// AR-10: the editor's loader rejects anchors, aliases and duplicate keys, as the digest API does.
import { describe, expect, it } from "vitest";
import { load } from "../src/doc";
import { post } from "./api";

const bad = {
  anchor: "a: &x 1\nb: 2\n",
  alias: "a: &x 1\nb: *x\n",
  duplicate: "a: 1\na: 2\n",
};

describe("strict parser", () => {
  for (const [name, text] of Object.entries(bad)) {
    it(`editor rejects ${name}`, () => expect(() => load(text)).toThrow());
    it(`digest API rejects ${name}`, async () => {
      await expect(post("/digest", { text })).rejects.toThrow(/422/);
    });
  }
});
