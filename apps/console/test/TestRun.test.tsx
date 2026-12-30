import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TestRunPage } from "../src/TestRun";
import {
  readTrial,
  testRun,
  testRunResult,
  testRunSample,
  type Trial,
  type TrialOutcome,
  type TrialRequest,
  type TrialSample,
} from "../src/releaseApi";

afterEach(cleanup);

const TRIAL: Trial = readTrial({
  mode: "test",
  workflow: "ra1",
  outcome: "succeeded",
  steps: [
    { step: "lesen", state: "succeeded", writes: false, input: { nummer: "R-7" }, output: { betrag: 119 } },
    { step: "pruefen", state: "succeeded", writes: false, input: {}, output: { decision: "approve" }, approval: "approved" },
    { step: "ablegen", state: "would_send", writes: true, input: { titel: "Rechnung R-7" }, output: {} },
  ],
  not_reached: [],
});

const FAILED: Trial = readTrial({
  mode: "test",
  outcome: "failed",
  steps: [
    { step: "lesen", state: "succeeded", input: {}, output: {} },
    { step: "pruefen", state: "succeeded", input: {}, output: {} },
    { step: "ablegen", state: "failed", input: null, output: null, problem: { code: "FLOW-STEP-FAILED", class: "expression" } },
  ],
  not_reached: ["melden", "fertig"],
});

function rows(): string[][] {
  return within(screen.getByRole("table"))
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell").map((c) => c.textContent ?? ""));
}

const SIGN_IN = "https://idp.example.test/authorize?client_id=flow-engine&prompt=none";
const NO_SAMPLE = async () => ({ kind: "refused" as const, status: 404, code: "" });

function signIn() {
  return vi.fn(async (_request: TrialRequest) => ({ kind: "ok" as const, value: SIGN_IN }));
}

/** The page back from the silent sign-in with the answer of the test run. */
async function returned(outcome: TrialOutcome) {
  const result = vi.fn(async (_id: string) => outcome);
  const forget = vi.fn();
  render(<TestRunPage lang="de" csrf="c" workflow="ra1" trial="r-1" result={result} forget={forget} sample={NO_SAMPLE} />);
  return { result, forget };
}

async function shown(trial: Trial) {
  const found = await returned({ result: { kind: "ok", value: trial }, input: { nummer: "R-7" }, approval: "approved" });
  await screen.findByRole("table");
  return found;
}

describe("TestRunPage", () => {
  it("starts through the silent sign-in and leaves the page for it", async () => {
    const run = signIn();
    const go = vi.fn();
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" run={run} sample={NO_SAMPLE} go={go} />);
    fireEvent.change(screen.getByLabelText("Beispieleingabe (JSON-Objekt)"), { target: { value: '{"nummer": "R-7"}' } });
    fireEvent.click(screen.getByRole("button", { name: "Probelauf starten" }));
    await vi.waitFor(() => expect(go).toHaveBeenCalledWith(SIGN_IN));
    expect(run).toHaveBeenCalledWith({ workflow: "ra1", definition: null, input: { nummer: "R-7" }, approval: "approved" }, "c");
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("shows input and output per step and what a writing step would send", async () => {
    const { result, forget } = await shown(TRIAL);
    expect(result).toHaveBeenCalledWith("r-1");
    expect(forget).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Probelauf", { selector: ".pk-badge" })).toBeTruthy();
    const [lesen, pruefen, ablegen] = rows();
    expect(lesen).toEqual(["lesen", "Erfolgreich", expect.stringContaining("R-7"), expect.stringContaining("119")]);
    expect(pruefen?.[1]).toBe("Erfolgreich (genehmigt)");
    expect(ablegen?.[1]).toBe("Nicht ausgeführt");
    expect(ablegen?.[2]).toContain("Würde senden:");
    expect(ablegen?.[2]).toContain("Rechnung R-7");
    expect(ablegen?.[3]).toBe("–");
  });

  it("marks the failed step red in plain words and the steps after it not reached", async () => {
    await shown(FAILED);
    const all = rows();
    expect(all[2]?.[1]).toContain("Der Schritt „ablegen“ ist fehlgeschlagen.");
    expect(all[2]?.[1]).not.toContain("FLOW-STEP-FAILED");
    expect(screen.getByRole("alert").textContent).toContain("ablegen");
    expect(all.slice(3).map((r) => [r[0], r[1]])).toEqual([
      ["melden", "Nicht erreicht"],
      ["fertig", "Nicht erreicht"],
    ]);
  });

  it("marks a step read in the person's name and shows its real output", async () => {
    await shown(
      readTrial({
        mode: "test",
        outcome: "succeeded",
        steps: [{ step: "lesen", state: "succeeded", read: true, input: { query: "R-7" }, output: { title: "Antrag R-7" } }],
        not_reached: [],
      }),
    );
    const [lesen] = rows();
    expect(lesen?.[1]).toBe("Erfolgreich Gelesen in Ihrem Namen");
    expect(lesen?.[3]).toContain("Antrag R-7");
  });

  it("says that a role without payloads hides the answer instead of showing no values", async () => {
    await shown(
      readTrial({
        mode: "test",
        outcome: "succeeded",
        steps: [{ step: "llm", state: "succeeded", read: true, withheld: true, input: { prompt: "p" }, output: null }],
        not_reached: [],
      }),
    );
    const [llm] = rows();
    expect(llm?.[3]).toBe("Der Schritt hat geantwortet. Ihre Rolle sieht aber keine Inhalte von Läufen; die Antwort ist ausgeblendet.");
  });

  it.each([
    ["FLOW-TRIAL-READ-FAILED", "permanent", "Das Zielsystem hat keine Daten geliefert."],
    ["FLOW-TRIAL-READ-TIMEOUT", "timeout", "Das Zielsystem hat nicht rechtzeitig geantwortet."],
    ["FLOW-TRIAL-READ-REFUSED", "token", "Es gab keinen Zugang in Ihrem Namen."],
    ["FLOW-TARGET-FORBIDDEN", "forbidden", "Das Zielsystem hat den Zugriff für Sie abgelehnt."],
    // A model step of the test run (ADR 0222).
    ["FLOW-TRIAL-READ-REFUSED", "model_class", "Das Modell ist für die Datenklasse dieses Ablaufs nicht freigegeben."],
    ["FLOW-TRIAL-READ-REFUSED", "model_route_unknown", "Dieses Modell ist in dieser Installation nicht eingerichtet."],
    ["FLOW-TRIAL-READ-REFUSED", "model_routes_unknown", "In dieser Installation ist kein Modell eingerichtet."],
    ["FLOW-TRIAL-WRITE-REFUSED", "model_tools", "Ein Modell mit Funktionen läuft im Probelauf nicht, weil seine Funktionen schreiben könnten."],
    ["FLOW-MODEL-UNREACHABLE", "not_sent", "Das Modell war nicht erreichbar."],
    ["FLOW-OUTPUT-INVALID", "invalid_output", "Die Antwort des Modells passt nicht zum erwarteten Format."],
  ])("names why a reading step %s (%s) failed in plain words", async (code, cls, plain) => {
    await shown(
      readTrial({
        mode: "test",
        outcome: "failed",
        steps: [
          { step: "eins", state: "succeeded", read: true, input: {}, output: {} },
          { step: "zwei", state: "succeeded", read: true, input: {}, output: {} },
          { step: "drei", state: "failed", read: true, input: {}, output: null, problem: { code, class: cls } },
        ],
        not_reached: ["vier"],
      }),
    );
    const all = rows();
    expect(all[2]?.[1]).toContain("Der Schritt „drei“ ist fehlgeschlagen.");
    expect(all[2]?.[1]).toContain(plain);
    expect(all[2]?.[1]).not.toContain(code);
    expect(all[3]).toEqual(["vier", "Nicht erreicht", "–", "–"]);
  });

  it("sends the approval choice and refuses an input that is no object", async () => {
    const run = signIn();
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" run={run} sample={NO_SAMPLE} go={vi.fn()} />);
    fireEvent.change(screen.getByLabelText("Beispieleingabe (JSON-Objekt)"), { target: { value: "[1]" } });
    fireEvent.click(screen.getByRole("button", { name: "Probelauf starten" }));
    expect(screen.getByText(/ist kein JSON-Objekt/)).toBeTruthy();
    expect(run).not.toHaveBeenCalled();
    fireEvent.change(screen.getByLabelText("Beispieleingabe (JSON-Objekt)"), { target: { value: "{}" } });
    fireEvent.click(screen.getByLabelText("abgelehnt"));
    fireEvent.click(screen.getByRole("button", { name: "Probelauf starten" }));
    expect(run).toHaveBeenCalledWith(expect.objectContaining({ approval: "rejected", input: {} }), "c");
  });

  it("asks flow-api for the silent sign-in with the session token", async () => {
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ redirect: SIGN_IN }), { status: 200 }));
    const answer = await testRun({ workflow: "ra1", definition: null, input: { a: 1 }, approval: "approved" }, "tok", fetcher);
    expect(answer).toEqual({ kind: "ok", value: SIGN_IN });
    const [path, init] = fetcher.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe("/auth/test-run");
    expect((init.headers as Record<string, string>)["X-Flow-CSRF"]).toBe("tok");
    expect((init.headers as Record<string, string>)["Idempotency-Key"]).toBeTruthy();
    expect(JSON.parse(String(init.body))).toEqual({ workflow: "ra1", input: { a: 1 }, approval: "approved" });
    await testRun({ workflow: "ra1", definition: "kind: Workflow", input: {}, approval: "rejected" }, "tok", fetcher);
    const [, second] = fetcher.mock.calls[1] as unknown as [string, RequestInit];
    expect(JSON.parse(String(second.body))).toEqual({ workflow: "ra1", definition: "kind: Workflow", input: {}, approval: "rejected" });
    const odd = await testRun({ workflow: "../x", definition: null, input: {}, approval: "approved" }, "tok", fetcher);
    expect(odd.kind).toBe("refused");
    expect(fetcher).toHaveBeenCalledTimes(2);
    // Only an address of the identity provider is followed.
    const strange = vi.fn(async () => new Response(JSON.stringify({ redirect: "javascript:alert(1)" }), { status: 200 }));
    expect((await testRun({ workflow: "ra1", definition: null, input: {}, approval: "approved" }, "tok", strange)).kind).toBe("refused");
    const denied = vi.fn(async () => new Response(JSON.stringify({ code: "FLOW-API-FORBIDDEN" }), { status: 403 }));
    expect(await testRun({ workflow: "ra1", definition: null, input: {}, approval: "approved" }, "tok", denied)).toEqual({
      kind: "refused",
      status: 403,
      code: "FLOW-API-FORBIDDEN",
    });
  });

  it("reads the result once with what was asked", async () => {
    const body = { workflow: "ra1", status: 200, body: { outcome: "succeeded", steps: [], not_reached: [] }, input: { a: 1 }, approval: "rejected" };
    const fetcher = vi.fn(async (_path: string) => new Response(JSON.stringify(body), { status: 200 }));
    const outcome = await testRunResult("r-1", fetcher);
    expect(fetcher.mock.calls[0]?.[0]).toBe("/auth/test-run/r-1");
    expect(outcome?.result.kind).toBe("ok");
    expect(outcome?.input).toEqual({ a: 1 });
    expect(outcome?.approval).toBe("rejected");
    const again = vi.fn(async (_path: string) =>
      new Response(JSON.stringify({ status: 401, body: { code: "FLOW-TRIAL-SIGN-IN-REQUIRED" }, input: null, approval: "x" }), { status: 200 }),
    );
    expect(await testRunResult("r-2", again)).toEqual({
      result: { kind: "refused", status: 401, code: "FLOW-TRIAL-SIGN-IN-REQUIRED" },
      input: null,
      approval: null,
    });
    const gone = vi.fn(async (_path: string) => new Response(JSON.stringify({ code: "FLOW-API-NOT-FOUND" }), { status: 404 }));
    expect(await testRunResult("r-3", gone)).toBeNull();
    // ADR 0226: a running test run answers with its steps so far, the waiting one running.
    const walking = vi.fn(async (_path: string) =>
      new Response(
        JSON.stringify({
          running: true,
          progress: { steps: [{ step: "frag", type: "llm@1", state: "running", output: null }], not_reached: [] },
          input: { a: 1 },
          approval: "approved",
        }),
        { status: 200 },
      ),
    );
    const live = await testRunResult("r-4", walking);
    expect(live?.running).toBe(true);
    expect(live?.result.kind === "ok" && live.result.value.steps.map((s) => [s.step, s.state, s.type])).toEqual([["frag", "waiting", "llm@1"]]);
    expect(await testRunResult("../x", fetcher)).toBeNull();
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("fills the form with what was asked when it comes back", async () => {
    await shown(TRIAL);
    const field = screen.getByLabelText("Beispieleingabe (JSON-Objekt)") as HTMLTextAreaElement;
    expect(JSON.parse(field.value)).toEqual({ nummer: "R-7" });
    expect((screen.getByLabelText("genehmigt") as HTMLInputElement).checked).toBe(true);
  });

  it("asks for a new sign-in when the identity provider wants one, and nothing ran", async () => {
    const { forget } = await returned({
      result: { kind: "refused", status: 401, code: "FLOW-TRIAL-SIGN-IN-REQUIRED" },
      input: { nummer: "R-7" },
      approval: "rejected",
    });
    const status = await screen.findByRole("status");
    expect(status.textContent).toContain("Bitte melden Sie sich erneut an. Der Probelauf wurde nicht gestartet.");
    const link = within(status).getByRole("link", { name: "Erneut anmelden" });
    expect(link.getAttribute("href")).toBe("/auth/login?return_to=%2Fworkflows%2Fra1%2Ftest");
    expect(screen.queryByRole("table")).toBeNull();
    expect((screen.getByLabelText("abgelehnt") as HTMLInputElement).checked).toBe(true);
    expect(forget).toHaveBeenCalledTimes(1);
  });

  it("names a failed sign-in with its reference only", async () => {
    await returned({ result: { kind: "refused", status: 502, code: "FLOW-TRIAL-SIGN-IN-FAILED" }, input: null, approval: null });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Die Anmeldung für den Probelauf ist fehlgeschlagen.");
    expect(alert.textContent).toContain("FLOW-TRIAL-SIGN-IN-FAILED");
  });

  it("shows a refused start on the page", async () => {
    const run = vi.fn(async () => ({ kind: "refused" as const, status: 403, code: "FLOW-API-FORBIDDEN" }));
    const go = vi.fn();
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" run={run} sample={NO_SAMPLE} go={go} />);
    fireEvent.click(screen.getByRole("button", { name: "Probelauf starten" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Der Probelauf konnte nicht starten.");
    expect(go).not.toHaveBeenCalled();
  });

  it("prefills the input from the trigger schema and marks it as an example", async () => {
    const value: TrialSample = { trigger: "start", input: { nummer: "R-7", faellig: "2026-05-12" }, placeholders: ["faellig"] };
    const sample = vi.fn(async () => ({ kind: "ok" as const, value }));
    const run = signIn();
    const go = vi.fn();
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" run={run} sample={sample} go={go} />);
    expect(await screen.findByText("Beispiel", { selector: ".pk-badge" })).toBeTruthy();
    expect(sample).toHaveBeenCalledWith("ra1");
    const field = screen.getByLabelText("Beispieleingabe (JSON-Objekt)") as HTMLTextAreaElement;
    expect(JSON.parse(field.value)).toEqual({ nummer: "R-7", faellig: "2026-05-12" });
    expect(field.getAttribute("aria-describedby")).toBe("trial-input-sample");
    expect(screen.getByText(/Vorbelegt mit Beispielwerten aus dem Auslöser „start“/).textContent).toContain(
      "Platzhalter in: faellig.",
    );
    fireEvent.click(screen.getByRole("button", { name: "Probelauf starten" }));
    await vi.waitFor(() => expect(go).toHaveBeenCalledWith(SIGN_IN));
    expect(run).toHaveBeenCalledWith(
      { workflow: "ra1", definition: null, input: { nummer: "R-7", faellig: "2026-05-12" }, approval: "approved" },
      "c",
    );
  });

  it("never overwrites what the author typed and asks nothing for a definition of the editor", async () => {
    let answer: (value: { kind: "ok"; value: TrialSample }) => void = () => undefined;
    const late = vi.fn(() => new Promise<{ kind: "ok"; value: TrialSample }>((resolve) => (answer = resolve)));
    render(<TestRunPage lang="de" csrf="c" workflow="ra1" sample={late} />);
    const field = screen.getByLabelText("Beispieleingabe (JSON-Objekt)") as HTMLTextAreaElement;
    fireEvent.change(field, { target: { value: '{"eigen": 1}' } });
    await act(async () => answer({ kind: "ok", value: { trigger: "start", input: { x: 1 }, placeholders: [] } }));
    expect(field.value).toBe('{"eigen": 1}');
    cleanup();
    const unused = vi.fn(async () => ({ kind: "ok" as const, value: { trigger: "", input: {}, placeholders: [] } }));
    render(<TestRunPage lang="de" csrf="c" workflow={null} definition="kind: Workflow" sample={unused} />);
    expect(unused).not.toHaveBeenCalled();
  });

  it("reads the sample over the API and refuses odd names", async () => {
    const fetcher = vi.fn(async (_path: string) =>
      new Response(JSON.stringify({ workflow: "ra1", trigger: "start", input: { a: 1 }, placeholders: ["a", 3] }), { status: 200 }),
    );
    expect(await testRunSample("ra1", fetcher)).toEqual({ kind: "ok", value: { trigger: "start", input: { a: 1 }, placeholders: ["a"] } });
    expect(fetcher.mock.calls[0]?.[0]).toBe("/api/v1/workflows/ra1/test-run/sample");
    expect((await testRunSample("../x", fetcher)).kind).toBe("refused");
    const broken = vi.fn(async () => new Response(JSON.stringify({ input: [] }), { status: 200 }));
    expect((await testRunSample("ra1", broken)).kind).toBe("refused");
  });
});
