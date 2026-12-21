import { afterEach, describe, expect, it } from "vitest";
import { handOver, takeOver } from "../src/trialHandoff";

afterEach(() => window.sessionStorage.clear());

describe("handing the input of a past run to a trial run (#63)", () => {
  it("hands an object over once, keyed by the workflow", () => {
    expect(handOver("leave", { days: 3 })).toBe(true);
    expect(takeOver("other")).toBeNull();
    expect(takeOver("leave")).toEqual({ days: 3 });
    expect(takeOver("leave")).toBeNull();
  });

  it("hands nothing over for a list, a value or a wrong name", () => {
    expect(handOver("leave", [1])).toBe(false);
    expect(handOver("leave", "x")).toBe(false);
    expect(handOver("../x", { a: 1 })).toBe(false);
    expect(window.sessionStorage.length).toBe(0);
  });
});
