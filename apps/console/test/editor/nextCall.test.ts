import { describe, expect, it, vi } from "vitest";
import { awaitNextCall, RECORDING_MS, RECORDING_PAUSE_MS } from "../../src/editor/nextCall";

function answer(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const RUN = {
  run_id: 12,
  workflow: "w",
  state: "running",
  payload_view: "full",
  input: { order: 4711 },
  output: null,
  steps: [],
};

describe("waiting for the next call (ADR 0188)", () => {
  it("takes the input of the oldest run since the start when its payload is shown in full", async () => {
    const seen: string[] = [];
    let round = 0;
    const fetcher = vi.fn((url: string) => {
      seen.push(url);
      if (url.startsWith("/api/v1/runs?")) {
        round += 1;
        return Promise.resolve(answer({ runs: round === 1 ? [] : [{ run_id: 13 }, { run_id: 12 }] }));
      }
      return Promise.resolve(answer(RUN));
    });
    const pause = vi.fn(() => Promise.resolve());
    const result = await awaitNextCall("w", new AbortController().signal, fetcher, () => 1_000_000, pause);
    expect(result).toEqual({ kind: "ok", input: { order: 4711 }, runId: 12 });
    expect(pause).toHaveBeenCalledWith(RECORDING_PAUSE_MS);
    expect(seen[0]).toContain("workflow=w");
    expect(seen.at(-1)).toBe("/api/v1/runs/12");
  });

  it("gives no input when the payload is not shown in full", async () => {
    const fetcher = vi.fn((url: string) =>
      Promise.resolve(url.startsWith("/api/v1/runs?") ? answer({ runs: [{ run_id: 12 }] }) : answer({ ...RUN, payload_view: "redacted" })),
    );
    expect(await awaitNextCall("w", new AbortController().signal, fetcher, () => 0, () => Promise.resolve())).toEqual({ kind: "hidden", runId: 12 });
  });

  it("ends after ten minutes or when stopped", async () => {
    let clock = 0;
    const fetcher = vi.fn(() => Promise.resolve(answer({ runs: [] })));
    const pause = () => {
      clock += RECORDING_MS / 2;
      return Promise.resolve();
    };
    expect(await awaitNextCall("w", new AbortController().signal, fetcher, () => clock, pause)).toEqual({ kind: "none" });
    const stopped = new AbortController();
    stopped.abort();
    expect(await awaitNextCall("w", stopped.signal, fetcher, () => 0, pause)).toEqual({ kind: "stopped" });
  });
});
