import { describe, expect, it, vi } from "vitest";
import { actRun, parseDetails, parseRun, parseTree, readDetails, readRun, runIdOf, treeDefinition } from "../src/runs";

function answer(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const API = {
  run_id: 42,
  workflow: "w",
  state: "failed",
  wait_reason: null,
  version: "3.1",
  started_at: "2026-11-22T09:14:00+00:00",
  traceparent: "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
  payload_view: "withheld",
  input: null,
  output: null,
  identity: { kind: "service", subject: "svc-flow-d1", name: "svc-flow-d1" },
  origin: { trigger: "schedule", module: "flow-engine" },
  problem: { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume", step: "b" },
  actions: ["resume", "delete"],
  steps: [
    {
      id: "b",
      status: "failed",
      attempts: 3,
      duration_s: 2.5,
      identity: { kind: "service", subject: "svc-flow-d1", name: "svc-flow-d1" },
      writes: true,
      provider: "archiv",
      problem: { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume" },
      output: null,
      error: { class: "not_sent", detail: "Traceback ..." },
    },
  ],
};

describe("parseRun", () => {
  it("reads what the run view shows and drops what it does not know", () => {
    const run = parseRun(API);
    expect(run).not.toBeNull();
    expect(run?.version).toBe("3.1");
    expect(run?.traceId).toBe("4bf92f3577b34da6a3ce929d0e0e4736");
    expect(run?.actions).toEqual(["resume"]);
    expect(run?.steps[0]).toEqual({
      id: "b",
      status: "failed",
      attempts: 3,
      durationS: 2.5,
      identity: { kind: "service", subject: "svc-flow-d1", name: "svc-flow-d1" },
      writes: true,
      provider: "archiv",
      problem: { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume" },
      output: null,
    });
    expect(JSON.stringify(run)).not.toContain("Traceback");
  });

  it("refuses answers of the wrong shape", () => {
    expect(parseRun(null)).toBeNull();
    expect(parseRun({ ...API, run_id: "42" })).toBeNull();
    expect(parseRun({ ...API, steps: "x" })).toBeNull();
    expect(parseRun({ ...API, steps: [{ id: 1 }] })).toBeNull();
    expect(parseRun({ ...API, payload_view: "all" })).toBeNull();
    const unknownIdentity = { ...API, identity: { kind: "robot", subject: "r", name: "r" } };
    expect(parseRun(unknownIdentity)?.identity).toBeNull();
    const unknownProblem = { ...API, problem: { code: "X", attempts: -1, next: "jump", step: "b" } };
    expect(parseRun(unknownProblem)?.problem).toBeNull();
  });

  it("keeps the plain error of a withdrawn connection", () => {
    const withdrawn = { code: "FLOW-CONNECTION-WITHDRAWN", attempts: 0, next: "ask_connection_owner", step: "b" };
    expect(parseRun({ ...API, problem: withdrawn })?.problem).toEqual(withdrawn);
  });

  it("keeps the version digest short when the version has no number", () => {
    expect(parseRun({ ...API, version: null, deployment_digest: "sha256:" + "ab".repeat(32) })?.version).toBe(
      "abababab",
    );
  });
});

describe("runIdOf", () => {
  it("takes the run id from the path of the run view only", () => {
    expect(runIdOf("/runs/42")).toBe("42");
    expect(runIdOf("/runs/42/")).toBeNull();
    expect(runIdOf("/runs/abc")).toBeNull();
    expect(runIdOf("/runs/" + "9".repeat(19))).toBeNull();
    expect(runIdOf("/")).toBeNull();
  });
});

describe("a run that failed before its step began", () => {
  it("reads the step and the class flow-api names beside the run", () => {
    const got = parseRun({ run_id: 12, workflow: "w", state: "failed", payload_view: "redacted", steps: [], failed_step: "pruefen", error_class: "expression" });
    expect(got?.failedStep).toBe("pruefen");
    expect(got?.errorClass).toBe("expression");
    expect(parseRun({ run_id: 12, workflow: "w", state: "failed", payload_view: "full", steps: [], failed_step: "<b>", error_class: "Not A Class" })).toMatchObject({ failedStep: null, errorClass: null });
  });

  it("takes the outline of absent notes in the redacted view for no notes, not for a note named type", () => {
    const got = parseRun({ run_id: 12, workflow: "w", state: "failed", payload_view: "redacted", steps: [], notes: { type: "null", size: 4 } });
    expect(got?.notes).toEqual({});
    expect(parseRun({ run_id: 12, workflow: "w", state: "failed", payload_view: "full", steps: [], notes: { type: "Eilt" } })?.notes).toEqual({ type: "Eilt" });
  });
});

describe("a problem without a step", () => {
  it("reads the problem of a run that failed before any step", () => {
    const got = parseRun({ run_id: 12, workflow: "w", state: "failed", payload_view: "withheld", steps: [], problem: { code: "FLOW-STEP-FAILED", attempts: 0, next: "ask_operator", step: "", reason: "FLOW-IDENTITY-SUBJECT-REFUSED" } });
    expect(got?.problem).toEqual({ code: "FLOW-STEP-FAILED", attempts: 0, next: "ask_operator", step: "", reason: "FLOW-IDENTITY-SUBJECT-REFUSED" });
  });
});

describe("readRun", () => {
  it("reads the run through flow-api with the session", async () => {
    const fetcher = vi.fn(async () => answer(200, API));
    const got = await readRun("42", fetcher);
    expect(got.kind).toBe("found");
    expect(fetcher).toHaveBeenCalledWith("/api/v1/runs/42", expect.objectContaining({ credentials: "same-origin" }));
  });

  it("tells a hidden run, a missing session and an unreachable Flow apart", async () => {
    expect((await readRun("42", async () => answer(404, {}))).kind).toBe("hidden");
    expect((await readRun("42", async () => answer(403, {}))).kind).toBe("hidden");
    expect((await readRun("42", async () => answer(401, {}))).kind).toBe("signed-out");
    expect((await readRun("42", async () => answer(500, {}))).kind).toBe("unreachable");
    expect((await readRun("42", async () => answer(200, { run_id: "x" }))).kind).toBe("unreachable");
    expect((await readRun("42", async () => new Response("{", { status: 200 }))).kind).toBe("unreachable");
    expect(
      (
        await readRun("42", async () => {
          throw new TypeError("offline");
        })
      ).kind,
    ).toBe("unreachable");
  });
});

describe("actRun", () => {
  it("resumes from the failed step with the session's synchronizer token and a fresh key", async () => {
    const fetcher = vi.fn(async (_url: string, _init?: RequestInit) => answer(201, { run_id: 43, retry_of: 42 }));
    expect(await actRun("42", "resume", "c-1", "", fetcher)).toEqual({ kind: "done", runId: 43 });
    const [url, init] = fetcher.mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/runs/42/retry");
    const headers = new Headers(init?.headers);
    expect(headers.get("X-Flow-CSRF")).toBe("c-1");
    expect(headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
    expect(JSON.parse(String(init?.body))).toEqual({ from: "failed_step" });
  });

  it("continues a held run in place with a reason for the audit", async () => {
    const fetcher = vi.fn(async (_url: string, _init?: RequestInit) => answer(200, { run_id: 42, state: "running" }));
    expect(await actRun("42", "continue", "c-1", "", fetcher)).toEqual({ kind: "done", runId: 42 });
    const [url, init] = fetcher.mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/runs/42/continue");
    expect(JSON.parse(String(init?.body))).toEqual({ reason: "Fortsetzen in der Laufansicht" });
  });

  it("reads whether a run is held", () => {
    expect(parseRun({ ...API, state: "paused", held: true })?.held).toBe(true);
    expect(parseRun(API)?.held).toBe(false);
  });

  it("cancels with the reason", async () => {
    const fetcher = vi.fn(async (_url: string, _init?: RequestInit) => answer(200, { state: "cancelled" }));
    expect(await actRun("42", "cancel", "c", "Doppelt", fetcher)).toEqual({ kind: "done", runId: null });
    const [url, init] = fetcher.mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/runs/42/cancel");
    expect(JSON.parse(String(init?.body))).toEqual({ reason: "Doppelt" });
  });

  it("returns the code of a refusal and survives a network failure", async () => {
    expect(await actRun("42", "cancel", "c", "x", async () => answer(409, { code: "FLOW-API-CONFLICT" }))).toEqual({
      kind: "refused",
      code: "FLOW-API-CONFLICT",
    });
    expect(await actRun("42", "cancel", "c", "x", async () => answer(500, "x"))).toEqual({
      kind: "refused",
      code: "",
    });
    const offline = async (): Promise<Response> => {
      throw new TypeError("offline");
    };
    expect(await actRun("42", "cancel", "c", "x", offline)).toEqual({ kind: "refused", code: "" });
  });
});

// -- the run tree and the technical details (FLOW-066) ------------------------------

const TREE = {
  triggers: [{ id: "start", type: "manual@1", title: "Von Hand" }],
  steps: [
    { id: "read", type: "http/get@1", title: "Rechnung lesen" },
    {
      id: "guard",
      type: "try@1",
      steps: [{ id: "store", type: "archive/put@1" }],
      catch: [{ id: "tell", type: "notify@1" }],
    },
    { id: "route", type: "switch@1", cases: [{ steps: [{ id: "approve", type: "approval@1" }] }], default: [] },
  ],
};

describe("parseTree", () => {
  it("keeps ids, types, titles and the nesting of the step lists", () => {
    const tree = parseTree(TREE);
    expect(tree).toEqual(TREE);
    expect(treeDefinition(tree!)).toEqual({ spec: { triggers: TREE.triggers, steps: TREE.steps } });
  });

  it("drops fields it does not know and refuses a malformed tree", () => {
    const extra = parseTree({ ...TREE, steps: [{ id: "a", type: "set@1", input: { iban: "DE00" }, when: "x" }] });
    expect(extra?.steps).toEqual([{ id: "a", type: "set@1" }]);
    expect(parseTree(null)).toBeNull();
    expect(parseTree({ triggers: [], steps: "x" })).toBeNull();
    expect(parseTree({ triggers: [], steps: [{ id: "<b>", type: "set@1" }] })).toBeNull();
    expect(parseTree({ triggers: [], steps: [{ id: "a", type: 7 }] })).toBeNull();
    expect(parseTree({ triggers: [], steps: [{ id: "a", type: "set@1", catch: "x" }] })).toBeNull();
  });

  it("refuses a tree beyond its size or depth", () => {
    const many = Array.from({ length: 501 }, (_, i) => ({ id: `s${i}`, type: "set@1" }));
    expect(parseTree({ triggers: [], steps: many })).toBeNull();
    let deep: Record<string, unknown> = { id: "leaf", type: "set@1" };
    for (let i = 0; i < 40; i += 1) {
      deep = { id: `d${i}`, type: "try@1", steps: [deep] };
    }
    expect(parseTree({ triggers: [], steps: [deep] })).toBeNull();
  });

  it("is part of the run, with whether technical details are there for the person", () => {
    const run = parseRun({ ...API, tree: TREE, technical: true });
    expect(run?.tree).toEqual(TREE);
    expect(run?.technical).toBe(true);
    expect(parseRun(API)?.tree).toBeNull();
    expect(parseRun({ ...API, technical: "yes" })?.technical).toBe(false);
  });
});

const DETAILS = {
  run_id: 42,
  workflow: "w",
  folder: "/f",
  deployment_digest: "sha256:" + "a".repeat(64),
  state: "failed",
  position: 1,
  wait_reason: null,
  queue_state: null,
  leased: false,
  finished: true,
  held: false,
  hold_cause: null,
  stuck_reason: null,
  retry_of: 41,
  origin_run: 40,
  failed_step: "b",
  error_class: "retryable",
  error_code: "HTTP-503",
  correlation_id: "c0ffee00-1111-4222-8333-944455556666",
  trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
  started_at: "2026-11-22T09:14:00+00:00",
  steps: [
    {
      id: "b",
      status: "failed",
      type: "archive/put@1",
      provider: "archive",
      capability: "put",
      attempts: 3,
      not_sent: 1,
      started_at: "2026-11-22T09:14:00+00:00",
      finished_at: "2026-11-22T09:14:02+00:00",
      duration_s: 2.2,
      error_class: "retryable",
      error_code: "HTTP-503",
      output: { iban: "DE00" },
    },
  ],
};

describe("parseDetails", () => {
  it("reads ids, attempts, timings and codes and nothing else", () => {
    const got = parseDetails({ ...DETAILS, input: { iban: "DE00" } });
    expect(got?.runId).toBe(42);
    expect(got?.correlationId).toBe("c0ffee00-1111-4222-8333-944455556666");
    expect(got?.traceId).toBe("4bf92f3577b34da6a3ce929d0e0e4736");
    expect(got?.retryOf).toBe(41);
    expect(got?.errorCode).toBe("HTTP-503");
    expect(got?.steps[0]).toEqual({
      id: "b",
      status: "failed",
      type: "archive/put@1",
      provider: "archive",
      capability: "put",
      attempts: 3,
      notSent: 1,
      startedAt: "2026-11-22T09:14:00+00:00",
      finishedAt: "2026-11-22T09:14:02+00:00",
      durationS: 2.2,
      errorClass: "retryable",
      errorCode: "HTTP-503",
      errorReason: null,
    });
    expect(got?.errorReason).toBeNull();
    expect(JSON.stringify(got)).not.toContain("DE00");
  });

  it("reads the reason code of a refused step and of the run (FLOW-112)", () => {
    const step = { ...DETAILS.steps[0], error_class: "auth", error_reason: "secret_unredeemable" };
    const got = parseDetails({ ...DETAILS, error_class: "auth", error_reason: "secret_unredeemable", steps: [step] });
    expect(got?.errorReason).toBe("secret_unredeemable");
    expect(got?.steps[0]?.errorReason).toBe("secret_unredeemable");
    expect(parseDetails({ ...DETAILS, error_reason: "token eyJ of anna" })?.errorReason).toBeNull();
  });

  it("refuses details of the wrong shape and codes that are no plain token", () => {
    expect(parseDetails(null)).toBeNull();
    expect(parseDetails({ ...DETAILS, run_id: "42" })).toBeNull();
    expect(parseDetails({ ...DETAILS, steps: "x" })).toBeNull();
    expect(parseDetails({ ...DETAILS, error_code: "Betrag 1234 EUR" })?.errorCode).toBeNull();
  });
});

describe("readDetails", () => {
  it("reads the details of a run through flow-api with the session", async () => {
    const fetcher = vi.fn(async () => answer(200, DETAILS));
    const got = await readDetails("42", fetcher);
    expect(got.kind).toBe("found");
    expect(fetcher).toHaveBeenCalledWith("/api/v1/runs/42/details", expect.objectContaining({ credentials: "same-origin" }));
  });

  it("tells a refusal from an unreachable Flow", async () => {
    expect((await readDetails("42", async () => answer(403, { code: "FLOW-ACCESS-NO-ROLE" }))).kind).toBe("refused");
    expect((await readDetails("42", async () => answer(404, {}))).kind).toBe("refused");
    expect((await readDetails("42", async () => answer(500, {}))).kind).toBe("unreachable");
    expect((await readDetails("42", async () => answer(200, { run_id: "x" }))).kind).toBe("unreachable");
    const offline = async (): Promise<Response> => {
      throw new TypeError("offline");
    };
    expect((await readDetails("42", offline)).kind).toBe("unreachable");
  });
});

describe("notes of a run (ADR 0187)", () => {
  it("keeps notes that are text and drops a redacted shape", () => {
    const run = parseRun({ ...API, payload_view: "full", notes: { bestellung: "4711", kunde: { type: "string" }, Bad: "x" } });
    expect(run?.notes).toEqual({ bestellung: "4711" });
    expect(parseRun(API)?.notes).toEqual({});
  });
});
