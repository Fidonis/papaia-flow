// ADR 0192: the run view shows the rounds of a model with tools, which tools
// the model asked for and whether each was called; without the payload of the
// run it names the rounds and withholds their content.
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RunPage } from "../src/RunPage";
import { parseRun, type Run } from "../src/runs";
import { transcripts } from "../src/toolTranscript";

afterEach(cleanup);

const asked = (...names: string[]) => ({ text: null, tool_calls: names.map((name, i) => ({ id: `c${i}`, name, arguments: {} })) });

const BODY = {
  run_id: 7,
  workflow: "research",
  state: "succeeded",
  payload_view: "full",
  steps: [
    { id: "ask[0]/model", status: "succeeded", attempts: 1, output: asked("find", "note", "drop") },
    { id: "ask[0]/call[0]", status: "succeeded", attempts: 1, output: { id: 7 } },
    { id: "ask[0]/call[1]/approve", status: "succeeded", attempts: 1, output: { decision: "reject" } },
    { id: "ask[1]/model", status: "succeeded", attempts: 1, output: { text: "Kunde gefunden.", tool_calls: [] } },
  ],
};

function shown(run: Run) {
  render(<RunPage lang="de" runId="7" csrf="c" read={vi.fn(async () => ({ kind: "found" as const, run }))} />);
}

describe("rounds of a model with tools in the run view", () => {
  it("names each call the model asked for and what became of it", async () => {
    shown(parseRun(BODY) as Run);
    const section = await screen.findByRole("region", { name: "Runden mit Funktionen" });
    expect(within(section).getByText("find: aufgerufen")).toBeTruthy();
    expect(within(section).getByText(/^note: nicht aufgerufen/)).toBeTruthy();
    expect(within(section).getByText(/^drop: nicht aufgerufen/)).toBeTruthy();
    expect(within(section).getByText("Kunde gefunden.")).toBeTruthy();
    expect(within(section).getAllByText(/^Runde /)).toHaveLength(2);
  });

  it("withholds the content without the payload and shows nothing for other runs", async () => {
    const hidden = parseRun({ ...BODY, payload_view: "withheld", steps: BODY.steps.map((s) => ({ ...s, output: null })) });
    shown(hidden as Run);
    const section = await screen.findByRole("region", { name: "Runden mit Funktionen" });
    expect(within(section).getAllByText("Der Inhalt der Runde ist zurückgehalten.")).toHaveLength(2);
    expect(transcripts([{ ...(parseRun(BODY) as Run).steps[1]!, id: "plain" }], true)).toEqual([]);
  });

  it("keeps a call of the last round of a running step as waiting", () => {
    const run = parseRun({ ...BODY, state: "waiting", steps: BODY.steps.slice(0, 1) }) as Run;
    const [t] = transcripts(run.steps, false);
    expect(t?.rounds[0]?.calls?.map((c) => c.state)).toEqual(["waiting", "waiting", "waiting"]);
  });
});
