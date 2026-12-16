import { describe, expect, it, vi } from "vitest";
import { contextOf, evaluateWith } from "../../src/editor/livePreview";
import { withTestData } from "../../src/editor/testData";
import { fiveSteps } from "./fixtures";

describe("the live preview's call and context (#63)", () => {
  it("asks flow-api with the synchronizer token and reads value or error", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ ok: true, value: 3, type: "int" }), { status: 200 }));
    expect(await evaluateWith("t1", fetcher)("${1 + 2}", {})).toEqual({ ok: true, value: 3, type: "int" });
    const call = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(call[0]).toBe("/api/v1/expressions/evaluate");
    expect(new Headers(call[1].headers).get("X-Flow-CSRF")).toBe("t1");
    const failing = vi.fn(async () => new Response(JSON.stringify({ ok: false, error: { message: "no", line: 2, column: 5 } }), { status: 200 }));
    expect(await evaluateWith("t1", failing)("${x}", {})).toEqual({ ok: false, message: "no", line: 2, column: 5 });
    expect(await evaluateWith("t1", async () => new Response("{}", { status: 403 }))("${x}", {})).toBeNull();
    expect(await evaluateWith("t1", fetcher)("x".repeat(4001), {})).toBeNull();
  });

  it("builds the context from the trigger sample, the last trial input and the test data", () => {
    const draft = withTestData(fiveSteps(), "check", { ok: true });
    const sources = [{ reference: "${trigger.data.item}", label: "Item", sample: "Stuhl" }];
    expect(contextOf(draft, sources, { price: 3 })).toEqual({ trigger: { data: { item: "Stuhl", price: 3 } }, steps: { check: { output: { ok: true } } } });
  });
});
