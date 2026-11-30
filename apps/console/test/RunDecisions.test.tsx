// FLO-09-A1: the run view names who decided the run's approvals and shows the
// comment to a person who sees the run's payload; to others the comment is withheld.
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RunPage } from "../src/RunPage";
import { parseDecisions, parseRun, type Run } from "../src/runs";

afterEach(cleanup);

const BODY = {
  run_id: 42,
  workflow: "purchase",
  state: "succeeded",
  payload_view: "full",
  steps: [{ id: "release", status: "succeeded", attempts: 1 }],
  decisions: [
    {
      step: "release",
      person: "P-ben",
      name: "Ben Berger",
      deputy: null,
      outcome: "approved",
      decided_at: "2026-11-23T09:15:00+00:00",
      comment: "Passt so, <b>bitte</b> bestellen.",
      has_comment: true,
    },
    { step: "release", person: "P-cem", name: "Cem Celik", deputy: "Dana Dorn", outcome: "rejected", decided_at: null, comment: null, has_comment: true },
    { step: "", name: "broken" },
  ],
};

function shown(run: Run) {
  render(<RunPage lang="de" runId="42" csrf="c" read={vi.fn(async () => ({ kind: "found" as const, run }))} />);
}

describe("decisions in the run view", () => {
  it("reads the decisions and leaves out malformed ones", () => {
    const run = parseRun(BODY);
    expect(run?.decisions?.map((d) => [d.name, d.outcome, d.comment, d.withheld])).toEqual([
      ["Ben Berger", "approved", "Passt so, <b>bitte</b> bestellen.", false],
      ["Cem Celik", "rejected", null, true],
    ]);
    expect(parseDecisions(undefined)).toEqual([]);
    expect(parseDecisions([{ step: "s", name: "n", outcome: "approved", comment: "x".repeat(1001) }])[0]?.comment).toBeNull();
  });

  it("shows who decided, how and the comment as text", async () => {
    const run = parseRun(BODY);
    expect(run).not.toBeNull();
    shown(run as Run);
    const section = await screen.findByRole("region", { name: "Entscheidungen" });
    expect(within(section).getByText(/Ben Berger hat bei „release“ genehmigt/)).toBeTruthy();
    expect(within(section).getByText("Passt so, <b>bitte</b> bestellen.")).toBeTruthy();
    expect(section.querySelector("b")).toBeNull();
    expect(within(section).getByText(/Cem Celik hat bei „release“ abgelehnt/).textContent).toContain("in Vertretung: Dana Dorn");
    expect(within(section).getByText("Kommentar zurückgehalten")).toBeTruthy();
  });

  it("shows no section for a run without decisions", async () => {
    const run = parseRun({ ...BODY, decisions: [] });
    shown(run as Run);
    await screen.findByRole("table");
    expect(screen.queryByRole("region", { name: "Entscheidungen" })).toBeNull();
  });
});
