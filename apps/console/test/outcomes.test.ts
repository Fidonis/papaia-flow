import { describe, expect, it } from "vitest";
import { outcomeName, outcomeWord } from "../src/outcomes";

describe("outcomes in words (round 2, no. 6)", () => {
  it("shows approve and reject in the page's language, other outcomes as stored", () => {
    expect(outcomeWord("de", "approve")).toBe("Genehmigen");
    expect(outcomeWord("en", "reject")).toBe("Reject");
    expect(outcomeWord("de", "rueckfrage")).toBe("rueckfrage");
  });

  it("turns a typed word into the short name a definition takes", () => {
    expect(["Genehmigen", "Freigeben", "approve", " GENEHMIGT "].map(outcomeName)).toEqual(["approve", "approve", "approve", "approve"]);
    expect(["Ablehnen", "Reject"].map(outcomeName)).toEqual(["reject", "reject"]);
    expect(outcomeName("Rückfrage")).toBe("rueckfrage");
    expect(outcomeName("Später entscheiden")).toBe("spaeter_entscheiden");
    expect(outcomeName("Café")).toBe("cafe");
    expect(outcomeName("1. Stufe")).toBe("stufe");
    expect(outcomeName("!!!")).toBe("!!!");
  });
});
