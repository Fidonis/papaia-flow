import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { readFigures, WorkflowFigures, type Figures } from "../src/Figures";

afterEach(cleanup);

const MANY: Figures = { runs: 12, succeeded: 8, failed: 2, open: 2, failureRate: 0.167, medianSeconds: 42, p90Seconds: 5400, hoursSaved: 2, enough: true, minutesSaved: null, steps: [], versions: [], weeks: [], usage: null };

describe("figures of a workflow (#63)", () => {
  it("shows the counts, the failed share, the durations and the time saved, and changes the period", async () => {
    const user = userEvent.setup();
    const read = vi.fn(async () => MANY);
    render(<WorkflowFigures lang="de" workflow="leave" read={read} />);
    expect(await screen.findByText("16,7 %")).toBeTruthy();
    expect(screen.getByText("42 s")).toBeTruthy();
    expect(screen.getByText("90 min")).toBeTruthy();
    expect(screen.getByText("2 h")).toBeTruthy();
    expect(read).toHaveBeenCalledWith("leave", 30);
    await user.selectOptions(screen.getByLabelText("Zeitraum"), "7");
    await waitFor(() => expect(read).toHaveBeenLastCalledWith("leave", 7));
  });

  it("says why there is no share below five runs and when nothing may be seen", async () => {
    const { rerender } = render(<WorkflowFigures lang="de" workflow="leave" read={async () => ({ ...MANY, runs: 3, failureRate: null, medianSeconds: null, p90Seconds: null, hoursSaved: null, enough: false })} />);
    expect(await screen.findByText(/Unter fünf Läufen/)).toBeTruthy();
    expect(screen.getByText(/Nicht angegeben/)).toBeTruthy();
    rerender(<WorkflowFigures lang="de" workflow="other" read={async () => "forbidden" as const} />);
    expect(await screen.findByText("Kennzahlen sehen nur Personen, die den Ablauf bearbeiten dürfen.")).toBeTruthy();
    // An answer that is not a refusal does not blame the person's rights.
    rerender(<WorkflowFigures lang="de" workflow="third" read={async () => null} />);
    expect(await screen.findByText(/lassen sich gerade nicht lesen/)).toBeTruthy();
    expect(screen.queryByText(/sehen nur Personen/)).toBeNull();
  });

  it("reads the figures of a named workflow only", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ runs: 5, succeeded: 5, failed: 0, open: 0, failure_rate: 0, enough: true }), { status: 200 }));
    const read = await readFigures("leave", 90, fetcher);
    expect(typeof read === "object" && read !== null ? read.failureRate : "none").toBe(0);
    expect(fetcher).toHaveBeenCalledWith("/api/v1/workflows/leave/figures?days=90", expect.anything());
    expect(await readFigures("../x", 7, fetcher)).toBeNull();
    const refused = vi.fn(async () => new Response(JSON.stringify({ code: "FLOW-ACCESS-DENIED" }), { status: 403 }));
    expect(await readFigures("leave", 30, refused)).toBe("forbidden");
    const down = vi.fn(async () => new Response(JSON.stringify({ code: "FLOW-API-UNAVAILABLE" }), { status: 503 }));
    expect(await readFigures("leave", 30, down)).toBeNull();
  });

  it("reads and shows where the time goes, each version, each week and the model calls (#66)", async () => {
    const body = {
      runs: 12, succeeded: 8, failed: 2, open: 2, failure_rate: 0.167, enough: true, minutes_saved: 15, hours_saved: 2,
      steps: [
        { step: "freigabe", type: "approval@1", runs: 6, median_seconds: 7200, p90_seconds: 86400 },
        { step: "lesen", type: "http@1", runs: 3, median_seconds: null, p90_seconds: null },
        { runs: 1 },
      ],
      versions: [{ version: "1.2", runs: 7, failed: 1, failure_rate: 0.143, median_seconds: 60 }],
      weeks: [{ week: "2026-11-16", runs: 5, failed: 1, failure_rate: 0.2 }],
      usage: { runs_with_calls: 4, tokens: 1200, cost: null, tokens_per_run: 100, cost_per_run: null },
    };
    const read = await readFigures("leave", 30, vi.fn(async () => new Response(JSON.stringify(body), { status: 200 })));
    expect(typeof read === "object" && read !== null ? read.steps.map((s) => [s.step, s.waits]) : null).toEqual([
      ["freigabe", true],
      ["lesen", false],
    ]);
    render(<WorkflowFigures lang="de" workflow="leave" read={async () => read} />);
    const steps = await screen.findByRole("region", { name: "Wo die Zeit bleibt" });
    expect(within(steps).getAllByRole("row").map((r) => r.textContent)).toEqual([
      "SchrittLäufeDauer (Median)Dauer (9 von 10 Läufen höchstens)",
      "freigabe (Warten auf die Entscheidung)62 h24 h",
      "lesen3––",
    ]);
    const versions = screen.getByRole("region", { name: "Je Version" });
    expect(within(versions).getAllByRole("row")[1]?.textContent).toBe("1.27114,3 %60 s");
    const weeks = screen.getByRole("region", { name: "Je Woche" });
    expect(within(weeks).getAllByRole("row")[1]?.textContent).toBe("ab 16.11.20265120 %");
    expect(screen.getByText("Berechnet als 8 erfolgreiche Läufe × 15 min, die der Ablauf je Lauf spart.")).toBeTruthy();
    expect(screen.getByText("Keine Preise in den Modellrouten hinterlegt")).toBeTruthy();
    // "–" in a row is explained once, and that the figures count runs, not persons.
    expect(screen.getByText(/^„–“ heißt: weniger als fünf Läufe/)).toBeTruthy();
    expect(screen.getByText(/^Die Kennzahlen zählen Läufe und Dauern, nie einzelne Personen/)).toBeTruthy();
  });
});
