// FLO-30: a waiting approval that reaches nobody (every person of its role or
// group removed or locked later) is named on the run page in plain words; it
// does not silently wait.
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RunPage } from "../src/RunPage";
import { parseRun, parseUnreachable, parseUnreached, type Run } from "../src/runs";

afterEach(cleanup);

const BODY = {
  run_id: 43,
  workflow: "purchase",
  state: "waiting",
  wait_reason: "approval",
  payload_view: "full",
  steps: [{ id: "release", status: "waiting", attempts: 1 }],
  unreachable_approvals: [
    { step: "release", since: "2026-12-01T09:00:00+00:00", persons: [], groups: ["/sales/clerk"], roles: ["flow-reviewer"] },
    { step: 3, roles: "x" },
  ],
};

function shown(run: Run) {
  render(<RunPage lang="de" runId="43" csrf="c" read={vi.fn(async () => ({ kind: "found" as const, run }))} />);
}

describe("an approval nobody can decide", () => {
  it("reads the entries and leaves out malformed ones", () => {
    expect(parseUnreachable(BODY.unreachable_approvals)).toEqual([
      { step: "release", since: "2026-12-01T09:00:00+00:00", groups: ["/sales/clerk"], roles: ["flow-reviewer"], persons: 0 },
    ]);
    expect(parseUnreachable(undefined)).toEqual([]);
  });

  it("names the step, the role and the group and what to do", async () => {
    const run = parseRun(BODY);
    expect(run).not.toBeNull();
    shown(run as Run);
    const note = await screen.findByRole("region", { name: "Freigabe erreicht niemanden" });
    expect(within(note).getByText(/„release“/)).toBeTruthy();
    expect(within(note).getByText(/Rolle flow-reviewer/)).toBeTruthy();
    expect(within(note).getByText(/Gruppe \/sales\/clerk/)).toBeTruthy();
    expect(within(note).queryByText(/FLOW-/)).toBeNull();
  });

  it("shows nothing while every approval reaches somebody", async () => {
    const run = parseRun({ ...BODY, unreachable_approvals: [] });
    shown(run as Run);
    await screen.findByRole("table");
    expect(screen.queryByRole("region", { name: "Freigabe erreicht niemanden" })).toBeNull();
  });
});

describe("a message no channel carries", () => {
  const SENT = { ...BODY, state: "succeeded", wait_reason: null, unreachable_approvals: [], unreached_notices: [{ step: "release", recipients: 2, reasons: ["no_channel", "x"] }, { step: 3 }] };

  it("is named on the page of the run although the step succeeded", async () => {
    expect(parseUnreached(SENT.unreached_notices)).toEqual([{ step: "release", reasons: ["no_channel"] }]);
    shown(parseRun(SENT) as Run);
    const note = await screen.findByRole("region", { name: "Bescheid erreicht nicht alle" });
    expect(within(note).getByText(/„release“.*Kein Kanal ist eingerichtet/)).toBeTruthy();
    expect(within(note).queryByText(/gesendet|verschickt/)).toBeNull();
  });
});
