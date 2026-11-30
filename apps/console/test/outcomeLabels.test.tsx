// The outcomes of an approval in the words of the page (FL-08, FLO-09-A1):
// the planner's approval block writes `approve`/`reject`, older definitions
// `approved`/`rejected`. The task page shows both as "Genehmigen" (primary)
// and "Ablehnen" (secondary, not red); the run view shows the decision as
// "genehmigt"/"abgelehnt". One mapping serves both pages; an outcome that is
// neither keeps its value. The value sent to flow-api is never the label.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { outcomeAction, outcomeState, primaryOutcome } from "../src/outcomes";
import { RunPage } from "../src/RunPage";
import { parseRun, type Run } from "../src/runs";
import { ApprovalPage } from "../src/Tasks";

afterEach(cleanup);

const REDIRECT = "https://issuer.example.test/authorize?client_id=flow-console&scope=openid+aud-flow+flow%3Aapproval.decide";

function approval(outcomes: readonly string[]) {
  return {
    task: 7,
    run_id: 42,
    workflow: "purchase",
    title: "Bestellung freigeben",
    outcomes,
    due_at: null,
    parameter_hash: "sha256:abc",
    parameters: {},
  };
}

function page(outcomes: readonly string[], lang: "de" | "en" = "de") {
  const calls: { method: string; path: string; body: unknown }[] = [];
  const fetcher = vi.fn(async (path: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ method, path, body: init?.body === undefined ? undefined : JSON.parse(String(init.body)) });
    if (method === "GET" && path === "/api/v1/approvals/7") {
      return new Response(JSON.stringify(approval(outcomes)), { status: 200 });
    }
    if (method === "POST" && path === "/auth/decision") {
      return new Response(JSON.stringify({ redirect: REDIRECT }), { status: 200 });
    }
    return new Response("{}", { status: 404 });
  });
  const go = vi.fn();
  render(<ApprovalPage lang={lang} taskId="7" csrf="tok" fetcher={fetcher} go={go} />);
  return { calls, go };
}

function buttons(): string[] {
  return Array.from(document.querySelectorAll<HTMLButtonElement>("form button")).map((b) => b.textContent ?? "");
}

function variant(name: string): string | null {
  return screen.getByRole("button", { name }).getAttribute("data-pk-variant");
}

describe("the shared mapping of outcomes", () => {
  it("names both spellings of approve and reject as button and as state", () => {
    for (const value of ["approve", "approved"]) {
      expect(outcomeAction("de", value)).toBe("Genehmigen");
      expect(outcomeAction("en", value)).toBe("Approve");
      expect(outcomeState("de", value)).toBe("genehmigt");
      expect(outcomeState("en", value)).toBe("approved");
    }
    for (const value of ["reject", "rejected"]) {
      expect(outcomeAction("de", value)).toBe("Ablehnen");
      expect(outcomeAction("en", value)).toBe("Reject");
      expect(outcomeState("de", value)).toBe("abgelehnt");
      expect(outcomeState("en", value)).toBe("rejected");
    }
  });

  it("keeps the value of an outcome that is neither", () => {
    expect(outcomeAction("de", "escalate")).toBe("escalate");
    expect(outcomeState("de", "escalate")).toBe("escalate");
    expect(outcomeAction("en", "Approve")).toBe("Approve");
    expect(outcomeState("de", "approval")).toBe("approval");
  });

  it("makes the approving outcome primary, else the first", () => {
    expect(primaryOutcome(["approve", "reject"])).toBe("approve");
    expect(primaryOutcome(["reject", "approve"])).toBe("approve");
    expect(primaryOutcome(["rejected", "approved"])).toBe("approved");
    expect(primaryOutcome(["hold", "reject"])).toBe("hold");
    expect(primaryOutcome([])).toBeNull();
  });
});

describe("the task page", () => {
  it("shows approve and reject of the approval block as Genehmigen and Ablehnen", async () => {
    page(["approve", "reject"]);
    await screen.findByRole("button", { name: "Genehmigen" });
    expect(buttons()).toEqual(["Genehmigen", "Ablehnen"]);
    expect(screen.queryByRole("button", { name: "approve" })).toBeNull();
    expect(screen.queryByRole("button", { name: "reject" })).toBeNull();
    expect(variant("Genehmigen")).toBe("primary");
    expect(variant("Ablehnen")).toBe("secondary");
  });

  it("shows approved and rejected the same", async () => {
    page(["approved", "rejected"]);
    await screen.findByRole("button", { name: "Genehmigen" });
    expect(buttons()).toEqual(["Genehmigen", "Ablehnen"]);
    expect(variant("Genehmigen")).toBe("primary");
    expect(variant("Ablehnen")).toBe("secondary");
  });

  it("keeps Genehmigen primary and Ablehnen secondary, not red, whatever the order", async () => {
    page(["reject", "approve"]);
    const reject = await screen.findByRole("button", { name: "Ablehnen" });
    expect(variant("Genehmigen")).toBe("primary");
    expect(variant("Ablehnen")).toBe("secondary");
    expect(reject.className).toBe("pk-btn");
    expect(reject.outerHTML).not.toMatch(/danger|destructive|critical/);
  });

  it("shows an unknown outcome by its value", async () => {
    page(["approve", "reject", "hold"]);
    expect(await screen.findByRole("button", { name: "hold" })).toBeTruthy();
    expect(buttons()).toEqual(["Genehmigen", "Ablehnen", "hold"]);
    expect(variant("hold")).toBe("secondary");
  });

  it("shows the English labels in English", async () => {
    page(["approve", "reject"], "en");
    await screen.findByRole("button", { name: "Approve" });
    expect(buttons()).toEqual(["Approve", "Reject"]);
  });

  it("sends the outcome value, never the label, and asks a reason for Ablehnen", async () => {
    const { calls, go } = page(["approve", "reject"]);
    fireEvent.click(await screen.findByRole("button", { name: "Ablehnen" }));
    expect(await screen.findByText("Bitte begründen Sie die Ablehnung im Kommentar.")).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Genehmigen" }));
    await act(async () => {});
    expect(go).toHaveBeenCalledWith(REDIRECT);
    const posts = calls.filter((c) => c.method === "POST");
    expect(posts.map((c) => c.path)).toEqual(["/auth/decision"]);
    expect(posts[0]?.body).toMatchObject({ task: 7, outcome: "approve" });
  });
});

describe("the run view uses the same mapping", () => {
  const outcomes = ["approve", "approved", "reject", "rejected", "hold"];

  it("names every decision as the mapping does", async () => {
    const run = parseRun({
      run_id: 42,
      workflow: "purchase",
      state: "succeeded",
      payload_view: "full",
      steps: [{ id: "release", status: "succeeded", attempts: 1 }],
      decisions: outcomes.map((outcome, i) => ({
        step: "release",
        person: `P-${i}`,
        name: `Person ${i}`,
        deputy: null,
        outcome,
        decided_at: null,
        comment: null,
        has_comment: false,
      })),
    });
    expect(run).not.toBeNull();
    render(<RunPage lang="de" runId="42" csrf="c" read={vi.fn(async () => ({ kind: "found" as const, run: run as Run }))} />);
    const section = await screen.findByRole("region", { name: "Entscheidungen" });
    outcomes.forEach((outcome, i) => {
      expect(within(section).getByText(`Person ${i} hat bei „release“ ${outcomeState("de", outcome)}`)).toBeTruthy();
    });
    expect(within(section).getAllByText(/genehmigt$/)).toHaveLength(2);
    expect(within(section).getAllByText(/abgelehnt$/)).toHaveLength(2);
  });
});
