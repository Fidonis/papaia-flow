import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NO_NAMES } from "../src/blockNames";
import { RunPage, stepRows, stopMessage } from "../src/RunPage";
import type { DetailsAnswer, RunAnswer, Run, RunDetails, RunStep } from "../src/runs";

afterEach(cleanup);

const ANNA = { kind: "person", subject: "5f0c1e2a", name: "Anna Beispiel" } as const;
const D1 = { kind: "service", subject: "svc-flow-d1", name: "svc-flow-d1" } as const;

function step(id: string, extra: Partial<RunStep> = {}): RunStep {
  return {
    id,
    status: "succeeded",
    attempts: 1,
    durationS: 1.5,
    identity: ANNA,
    writes: false,
    provider: null,
    problem: null,
    output: null,
    ...extra,
  };
}

function run(extra: Partial<Run> = {}): Run {
  return {
    runId: 42,
    workflow: "Rechnungseingang",
    workflowTitle: null,
    state: "succeeded",
    waitReason: null,
    version: "3",
    startedAt: "2026-11-22T09:14:00+00:00",
    origin: { trigger: "manual", module: "flow-console" },
    identity: ANNA,
    payloadView: "full",
    input: { data: { betrag: 12 } },
    output: null,
    notes: {},
    traceId: null,
    steps: [step("lesen"), step("ablegen", { writes: true, provider: "archiv" })],
    problem: null,
    actions: [],
    held: false,
    tree: null,
    technical: false,
    ...extra,
  };
}

function shown(answer: RunAnswer, extra: Partial<Parameters<typeof RunPage>[0]> = {}) {
  const read = vi.fn(async () => answer);
  render(<RunPage lang="de" runId="42" csrf="c" read={read} names={async () => NO_NAMES} {...extra} />);
  return { read };
}

function column(name: string): string[] {
  const table = screen.getByRole("table");
  const heads = within(table).getAllByRole("columnheader").map((h) => h.textContent);
  const index = heads.indexOf(name);
  expect(index).toBeGreaterThanOrEqual(0);
  return within(table)
    .getAllByRole("row")
    .slice(1)
    .map((row) => within(row).getAllByRole("cell")[index]?.textContent ?? "");
}

describe("RunPage", () => {
  it("shows the person in the identity column of a person run", async () => {
    shown({ kind: "found", run: run() });
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(column("Identität")).toEqual(["Anna Beispiel", "Anna Beispiel"]);
    expect(column("Zustand")).toEqual(["Erfolgreich", "Erfolgreich"]);
    expect(column("Dauer")).toEqual(["1,5 s", "1,5 s"]);
    expect(column("Versuche")).toEqual(["1", "1"]);
    expect(column("Schreibt")).toEqual(["", "schreibt"]);
    expect(screen.getByText("Version 3")).toBeTruthy();
    expect(screen.getByText("Erfolgreich", { selector: "dd .pk-badge" })).toBeTruthy();
  });

  it("shows the service account in the identity column of a service run", async () => {
    const steps = [step("lesen", { identity: D1 }), step("ablegen", { identity: D1, durationS: null })];
    shown({ kind: "found", run: run({ identity: D1, steps, origin: { trigger: "schedule", module: null } }) });
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(column("Identität")).toEqual(["Dienstkonto svc-flow-d1", "Dienstkonto svc-flow-d1"]);
    expect(column("Dauer")).toEqual(["1,5 s", "–"]);
    expect(screen.getByText("Zeitplan")).toBeTruthy();
  });

  it("renders names as text, never as markup", async () => {
    const evil = { kind: "person", subject: "x", name: "<img src=x onerror=alert(1)>" } as const;
    shown({ kind: "found", run: run({ identity: evil, steps: [step("a", { identity: evil })] }) });
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(document.querySelector("img")).toBeNull();
  });

  it("says an unreachable target in plain words with attempts, next action and reference", async () => {
    const problem = { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume", step: "ablegen" } as const;
    const failed = step("ablegen", {
      status: "failed",
      attempts: 3,
      writes: true,
      provider: "archiv",
      problem: { code: problem.code, attempts: 3, next: "resume" },
    });
    shown({ kind: "found", run: run({ state: "failed", steps: [step("lesen"), failed], problem, actions: ["resume"] }) });
    const alert = await screen.findByRole("alert");
    expect(alert.className).toBe("pk-error");
    const what = alert.querySelector('[data-pk-part="what"]');
    expect(what?.textContent).toBe("Zielsystem nicht erreichbar. Der Lauf wurde nach 3 Versuchen angehalten.");
    expect(alert.querySelector('[data-pk-part="consequence"]')?.textContent).toBe(
      "Der Lauf wurde nach 3 Versuchen angehalten.",
    );
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe(
      "Wählen Sie „Fortsetzen“, sobald das Zielsystem wieder erreichbar ist.",
    );
    expect(alert.querySelector('[data-pk-part="id"]')?.textContent).toBe("Kennung: FLOW-TARGET-UNREACHABLE 42");
    expect(document.body.textContent).not.toMatch(/Traceback|Exception|stack/i);
    // The details to pass on (#66 study): words and the reference, to copy or to mail; no addressee set.
    const mail = within(alert).getByRole("link", { name: "Per E-Mail weitergeben" });
    const href = mail.getAttribute("href") ?? "";
    expect(href.startsWith("mailto:?subject=")).toBe(true);
    const body = decodeURIComponent(href.split("&body=")[1] ?? "");
    expect(body.split("\n")).toEqual([
      expect.stringMatching(/^Ablauf: /),
      "Lauf: Nr. 42",
      expect.stringMatching(/^Schritt: /),
      "Was passiert ist: Zielsystem nicht erreichbar. Der Lauf wurde nach 3 Versuchen angehalten.",
      "Was zu tun ist: Wählen Sie „Fortsetzen“, sobald das Zielsystem wieder erreichbar ist.",
      "Kennung: FLOW-TARGET-UNREACHABLE 42",
      expect.stringMatching(/^Adresse: .+\/runs\/42$/),
    ]);
    expect(within(alert).getByRole("button", { name: "Angaben für den Support kopieren" })).toBeTruthy();
  });

  it("asks the operators when the person may not resume", async () => {
    const problem = { code: "FLOW-STEP-FAILED", attempts: 1, next: "ask_operator", step: "lesen" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem, traceId: "4bf92f3577b34da6a3ce929d0e0e4736" }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe(
      "Der Schritt „lesen“ ist fehlgeschlagen. Der Lauf wurde nach 1 Versuchen angehalten.",
    );
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe("Fragen Sie den Betrieb von Flow.");
    expect(alert.querySelector('[data-pk-part="id"]')?.textContent).toBe(
      "Kennung: FLOW-STEP-FAILED 4bf92f3577b34da6a3ce929d0e0e4736",
    );
  });

  it("names the end step that stopped a run on purpose, also in a branch (round 2, no. 12)", async () => {
    const problem = { code: "FLOW-STEP-FAILED", attempts: 0, next: "ended", step: "check[0]/too-high" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem, traceId: "4bf92f3577b34da6a3ce929d0e0e4736" }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toContain("am Schritt „too-high“ wie vorgesehen mit „Fehlgeschlagen“ geendet");
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toContain("Lesen Sie die Meldung darunter.");
  });

  it("asks to check the values of a step that cannot use them instead of the operators", async () => {
    const problem = { code: "FLOW-STEP-FAILED", attempts: 1, next: "check_input", step: "lesen" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem, traceId: "4bf92f3577b34da6a3ce929d0e0e4736" }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toContain("Der Schritt „lesen“ hat Angaben bekommen, mit denen er nicht arbeiten kann");
  });

  it("names a failure before any step with its code and without a step", async () => {
    const problem = { code: "FLOW-STEP-FAILED", attempts: 0, next: "ask_operator", step: "", reason: "FLOW-IDENTITY-SUBJECT-REFUSED" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem, traceId: "4bf92f3577b34da6a3ce929d0e0e4736" }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe("Der Lauf ist fehlgeschlagen, bevor ein Schritt lief. Kein Schritt wurde ausgeführt.");
    expect(alert.querySelector('[data-pk-part="id"]')?.textContent).toBe("Kennung: FLOW-IDENTITY-SUBJECT-REFUSED 4bf92f3577b34da6a3ce929d0e0e4736");
  });

  it("names the time limit of an expression and starts the run again when no step ran (issue 242)", async () => {
    const problem = { code: "FLOW-STEP-FAILED", attempts: 0, next: "resume", step: "ablegen", reason: "FLOW-EXPR-TIMEOUT" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem, steps: [], actions: ["resume"], traceId: "4bf92f3577b34da6a3ce929d0e0e4736" }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe("Eine Berechnung für den Schritt „ablegen“ hat das Zeitlimit überschritten. Kein Schritt wurde ausgeführt.");
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toContain("Wählen Sie „Noch einmal starten“.");
    expect(alert.querySelector('[data-pk-part="id"]')?.textContent).toBe("Kennung: FLOW-EXPR-TIMEOUT 4bf92f3577b34da6a3ce929d0e0e4736");
    expect(screen.getByRole("button", { name: "Noch einmal starten" })).toBeTruthy();
  });

  it("does not say that no step ran when an expression of a later step failed", async () => {
    const late = { code: "FLOW-STEP-FAILED", attempts: 0, next: "resume", step: "danach", reason: "FLOW-EXPR-TIMEOUT" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem: late, actions: ["resume"] }) });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Der Schritt wurde nicht gestartet; was davor lief, bleibt erledigt.");
    expect(alert.textContent).not.toContain("Kein Schritt wurde ausgeführt");
    expect(screen.getByRole("button", { name: "Fortsetzen" })).toBeTruthy();
    cleanup();
    const broken = { ...late, next: "check_input", reason: "FLOW-EXPR-MEMORY" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem: broken }) });
    const other = await screen.findByRole("alert");
    expect(other.textContent).toContain("mehr Speicher gebraucht als erlaubt");
    expect(other.textContent).toContain("Wiederholen hilft hier nicht.");
  });

  it("names a refusal of the target and never another identity", async () => {
    const problem = { code: "FLOW-TARGET-FORBIDDEN", attempts: 1, next: "ask_target_owner", step: "ablegen" } as const;
    shown({ kind: "found", run: run({ state: "failed", problem }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe(
      "Keine Berechtigung im Zielsystem. Der Lauf ist angehalten; kein Schritt läuft unter einer anderen Identität.",
    );
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe(
      "Bitten Sie die Verantwortlichen des Zielsystems um das Recht.",
    );
  });

  it("says in plain words that the connection is no longer shared", async () => {
    const problem = {
      code: "FLOW-CONNECTION-WITHDRAWN",
      attempts: 0,
      next: "ask_connection_owner",
      step: "ablegen",
    } as const;
    shown({ kind: "found", run: run({ state: "paused", problem }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe(
      "Verbindung nicht mehr freigegeben. Der Lauf wartet vor dem Schritt „ablegen“; es wurde nichts gesendet.",
    );
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe(
      "Bitten Sie die Eigentümerin der Verbindung, sie wieder zu teilen.",
    );
    expect(alert.querySelector('[data-pk-part="id"]')?.textContent).toBe("Kennung: FLOW-CONNECTION-WITHDRAWN 42");
  });

  it("says why a run waits before a building block that has changed, and what to do", async () => {
    const problem = { code: "FLOW-STEP-UNAPPROVED", attempts: 0, next: "submit_version", step: "lesen" } as const;
    shown({ kind: "found", run: run({ state: "paused", problem }) });
    const alert = await screen.findByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe(
      "Dieser Baustein hat sich geändert, seit die Version freigegeben wurde. Der Lauf wartet vor dem Schritt „lesen“; es wurde nichts gesendet.",
    );
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe(
      "Dieser Lauf kann nicht weiterlaufen. Reichen Sie eine neue Version des Ablaufs zur Freigabe ein und starten Sie den Lauf danach neu.",
    );
  });

  it("marks withheld payloads and shows no payload", async () => {
    shown({ kind: "found", run: run({ payloadView: "withheld", input: null }) });
    expect(await screen.findByText("Die Daten dieses Laufs sind für Sie nicht sichtbar.")).toBeTruthy();
    expect(document.body.textContent).not.toContain("betrag");
  });

  it("shows the payload to a person with a view into it", async () => {
    shown({ kind: "found", run: run() });
    expect(await screen.findByText(/betrag/)).toBeTruthy();
  });

  it("shows the not-found page for a run the person may not see", async () => {
    shown({ kind: "hidden" });
    expect(await screen.findByText("Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("offers a retry when Flow is unreachable", async () => {
    const read = vi
      .fn<() => Promise<RunAnswer>>()
      .mockResolvedValueOnce({ kind: "unreachable" })
      .mockResolvedValueOnce({ kind: "found", run: run() });
    render(<RunPage lang="en" runId="42" csrf="c" read={read} />);
    fireEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(column("Identity")).toEqual(["Anna Beispiel", "Anna Beispiel"]);
  });

  it("offers only the actions the server allows", async () => {
    shown({ kind: "found", run: run({ state: "running", actions: ["cancel"] }) });
    expect(await screen.findByRole("button", { name: "Abbrechen" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Fortsetzen" })).toBeNull();
  });

  it("asks before resuming when the failed step writes, then resumes", async () => {
    const problem = { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume", step: "ablegen" } as const;
    const failed = step("ablegen", { status: "failed", writes: true, provider: "archiv", problem });
    const act_ = vi.fn(async () => ({ kind: "done" as const, runId: 43 }));
    shown({ kind: "found", run: run({ state: "failed", steps: [failed], problem, actions: ["resume"] }) }, { act: act_ });
    fireEvent.click(await screen.findByRole("button", { name: "Fortsetzen" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("data-action-class")).toBe("others");
    expect(within(dialog).getByText("Der Schritt „ablegen“ schreibt in archiv. Fortsetzen?")).toBeTruthy();
    expect(act_).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Ja, fortsetzen" }));
    });
    expect(act_).toHaveBeenCalledWith("42", "resume", "c", "");
    expect(screen.getByRole("status").textContent).toBe("Der Lauf wird fortgesetzt.");
    expect(screen.getByRole("link", { name: "Zum neuen Lauf" }).getAttribute("href")).toBe("/runs/43");
  });

  it("continues a held run in place after asking, then reloads it", async () => {
    const problem = { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume", step: "ablegen" } as const;
    const waiting = step("ablegen", { status: "pending", writes: true, provider: "archiv", problem });
    const act_ = vi.fn(async () => ({ kind: "done" as const, runId: 42 }));
    const held = run({ state: "paused", held: true, steps: [waiting], problem, actions: ["resume", "cancel"] });
    const { read } = shown({ kind: "found", run: held }, { act: act_ });
    expect(await screen.findByText("Angehalten")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Fortsetzen" }));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Ja, fortsetzen" }));
    });
    expect(act_).toHaveBeenCalledWith("42", "continue", "c", "");
    expect(screen.queryByRole("link", { name: "Zum neuen Lauf" })).toBeNull();
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("cancels with a reason and reloads the run", async () => {
    const act_ = vi.fn(async () => ({ kind: "done" as const, runId: null }));
    const { read } = shown({ kind: "found", run: run({ state: "paused", actions: ["cancel"] }) }, { act: act_ });
    fireEvent.click(await screen.findByRole("button", { name: "Abbrechen" }));
    const confirm = screen.getByRole("button", { name: "Lauf abbrechen" }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Grund"), { target: { value: "Doppelt gestartet" } });
    await act(async () => {
      fireEvent.click(confirm);
    });
    expect(act_).toHaveBeenCalledWith("42", "cancel", "c", "Doppelt gestartet");
    expect(read).toHaveBeenCalledTimes(2);
  });

  it("explains a refused action in pattern 8 and keeps the run", async () => {
    const act_ = vi.fn(async () => ({ kind: "refused" as const, code: "FLOW-API-FORBIDDEN" }));
    shown({ kind: "found", run: run({ state: "running", actions: ["cancel"] }) }, { act: act_ });
    fireEvent.click(await screen.findByRole("button", { name: "Abbrechen" }));
    fireEvent.change(screen.getByLabelText("Grund"), { target: { value: "x" } });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Lauf abbrechen" }));
    });
    const alert = screen.getByRole("alert");
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe(
      "Die Aktion wurde abgelehnt. Es wurde nichts ausgeführt.",
    );
    expect(alert.querySelector('[data-pk-part="id"]')?.textContent).toBe("Kennung: FLOW-API-FORBIDDEN");
    expect(screen.getByRole("table")).toBeTruthy();
  });

  it("asks in the kit's dialog before continuing a held run, even when the step only reads", async () => {
    const problem = { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume", step: "lesen" } as const;
    const waiting = step("lesen", { status: "pending", problem });
    const act_ = vi.fn(async () => ({ kind: "done" as const, runId: 42 }));
    const held = run({ state: "paused", held: true, steps: [waiting], problem, actions: ["resume"] });
    shown({ kind: "found", run: held }, { act: act_ });
    fireEvent.click(await screen.findByRole("button", { name: "Fortsetzen" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByRole("heading", { name: "Lauf fortsetzen?" })).toBeTruthy();
    expect(within(dialog).getByText("Der Lauf setzt beim Schritt „lesen“ fort.")).toBeTruthy();
    // The default focus is on "Abbrechen"; cancelling sends nothing.
    expect(document.activeElement?.textContent).toBe("Abbrechen");
    fireEvent.click(within(dialog).getByRole("button", { name: "Abbrechen" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(act_).not.toHaveBeenCalled();
  });

  it("sends one continuation however often the confirmation is pressed", async () => {
    const problem = { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume", step: "ablegen" } as const;
    const waiting = step("ablegen", { status: "pending", writes: true, provider: "archiv", problem });
    let finish: (value: { kind: "done"; runId: number }) => void = () => undefined;
    const act_ = vi.fn(() => new Promise<{ kind: "done"; runId: number }>((resolve) => (finish = resolve)));
    const held = run({ state: "paused", held: true, steps: [waiting], problem, actions: ["resume"] });
    shown({ kind: "found", run: held }, { act: act_ });
    fireEvent.click(await screen.findByRole("button", { name: "Fortsetzen" }));
    const confirm = screen.getByRole("button", { name: "Ja, fortsetzen" });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await act(async () => finish({ kind: "done", runId: 42 }));
    expect(act_).toHaveBeenCalledTimes(1);
  });

  // -- the run tree on the computed canvas (FLOW-066) ------------------------------

  const TREE = {
    triggers: [{ id: "start", type: "manual@1", title: "Von Hand" }],
    steps: [
      { id: "lesen", type: "http/get@1", title: "Rechnung lesen" },
      {
        id: "sichern",
        type: "try@1",
        steps: [{ id: "ablegen", type: "archive/put@1" }],
        catch: [{ id: "melden", type: "notify@1" }],
      },
    ],
  };

  it("draws the run tree on the computed canvas with the state of each step", async () => {
    const steps = [
      step("lesen"),
      step("sichern"),
      step("ablegen", { status: "failed", writes: true }),
      step("melden"),
    ];
    shown({ kind: "found", run: run({ state: "succeeded", steps, tree: TREE }) });
    const canvas = await screen.findByRole("region", { name: "Schrittbaum" });
    const node = (name: string) => within(canvas).getByText(name).closest("[data-step]");
    expect(node("Rechnung lesen")?.textContent).toContain("Erfolgreich");
    expect(node("ablegen")?.textContent).toContain("Fehlgeschlagen");
    // The error path ran: the tree shows the way the run took (FLO-31-A4).
    expect(node("melden")?.textContent).toContain("Erfolgreich");
    expect(within(canvas).getByText("Von Hand")).toBeTruthy();
    // The tree draws no insert point and offers no editing.
    expect(within(canvas).queryAllByRole("button")).toEqual([]);
  });

  it("marks the steps of the tree the run did not pass", async () => {
    shown({ kind: "found", run: run({ steps: [step("lesen")], tree: TREE }) });
    const canvas = await screen.findByRole("region", { name: "Schrittbaum" });
    const melden = within(canvas).getByText("melden").closest("[data-step]");
    expect(melden?.textContent).toContain("Nicht durchlaufen");
  });

  it("names the steps by their titles in the table and keeps the id to copy", async () => {
    const steps = [step("lesen"), step("ablegen", { status: "failed", writes: true, problem: { code: "FLOW-STEP-FAILED", attempts: 1, next: "ask_operator" } })];
    shown({ kind: "found", run: run({ state: "failed", steps, tree: TREE, problem: { code: "FLOW-STEP-FAILED", attempts: 1, next: "ask_operator", step: "ablegen" } }) });
    const table = await screen.findByRole("table", { name: "Schritte" });
    // A step with a title shows it; one without keeps its id.
    expect(within(table).getByRole("button", { name: "Rechnung lesen" })).toBeTruthy();
    const held = within(table).getByRole("button", { name: "ablegen" });
    expect(held.getAttribute("aria-expanded")).toBe("true");
    fireEvent.click(within(table).getByRole("button", { name: "Rechnung lesen" }));
    // The id of the step stays in its details, to copy.
    expect(within(table).getByText("lesen")).toBeTruthy();
  });

  it("links the workflow of the run to its versions and figures", async () => {
    shown({ kind: "found", run: run() });
    const link = await screen.findByRole("link", { name: "Rechnungseingang" });
    expect(link.getAttribute("href")).toBe("/workflows/Rechnungseingang/versions");
  });

  it("draws no tree when flow-api gives none", async () => {
    shown({ kind: "found", run: run() });
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Schrittbaum" })).toBeNull();
  });

  // -- technical details for flow-admin (FLO-08-A2, FLOW-066) ----------------------

  const DETAILS: RunDetails = {
    runId: 42,
    workflow: "Rechnungseingang",
    deploymentDigest: "sha256:" + "a".repeat(64),
    state: "failed",
    position: 1,
    held: false,
    holdCause: null,
    stuckReason: null,
    retryOf: 41,
    originRun: null,
    failedStep: "ablegen",
    errorClass: "retryable",
    errorCode: "HTTP-503",
    errorReason: null,
    correlationId: "c0ffee00-1111-4222-8333-944455556666",
    traceId: "4bf92f3577b34da6a3ce929d0e0e4736",
    startedAt: "2026-11-22T09:14:00+00:00",
    steps: [
      {
        id: "ablegen",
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
      },
    ],
  };

  it("shows Technische Angaben to flow-admin, closed by default", async () => {
    const details = vi.fn(async (): Promise<DetailsAnswer> => ({ kind: "found", details: DETAILS }));
    shown({ kind: "found", run: run({ technical: true }) }, { details });
    const summary = await screen.findByText("Technische Angaben");
    const section = summary.closest("details");
    expect(section?.open).toBe(false);
    expect(details).toHaveBeenCalledWith("42");
    const shownText = section?.textContent ?? "";
    for (const value of ["c0ffee00-1111-4222-8333-944455556666", "4bf92f3577b34da6a3ce929d0e0e4736", "HTTP-503", "retryable", "archive/put@1", "41"]) {
      expect(shownText).toContain(value);
    }
    const table = within(section as HTMLElement).getByRole("table", { name: "Technische Angaben je Schritt" });
    expect(within(table).getAllByRole("row")).toHaveLength(2);
    expect(shownText).not.toContain("betrag");
  });

  it("shows the reason code of a refused step next to its class, in German (FLOW-112)", async () => {
    const refused: RunDetails = {
      ...DETAILS,
      errorClass: "auth",
      errorCode: null,
      errorReason: "secret_unredeemable",
      steps: [{ ...DETAILS.steps[0]!, errorClass: "auth", errorCode: null, errorReason: "secret_unredeemable" }],
    };
    const details = vi.fn(async (): Promise<DetailsAnswer> => ({ kind: "found", details: refused }));
    shown({ kind: "found", run: run({ technical: true }) }, { details });
    const summary = await screen.findByText("Technische Angaben");
    const section = summary.closest("details") as HTMLElement;
    const table = within(section).getByRole("table", { name: "Technische Angaben je Schritt" });
    const headers = within(table).getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers.slice(-3)).toEqual(["Fehlerklasse", "Fehlercode", "Grund"]);
    const cells = within(within(table).getAllByRole("row")[1]!).getAllByRole("cell").map((c) => c.textContent);
    expect(cells.slice(-3)).toEqual([
      "auth",
      "–",
      "secret_unredeemable: Der Anbieter kann das Geheimnis der Verbindung nicht einlösen.",
    ]);
    expect(section.textContent).toContain("Grund des Fehlers");
  });

  it("shows an unknown reason code as it is", async () => {
    const other: RunDetails = {
      ...DETAILS,
      steps: [{ ...DETAILS.steps[0]!, errorClass: "auth", errorReason: "audience" }],
    };
    const details = vi.fn(async (): Promise<DetailsAnswer> => ({ kind: "found", details: other }));
    shown({ kind: "found", run: run({ technical: true }) }, { details });
    const summary = await screen.findByText("Technische Angaben");
    const table = within(summary.closest("details") as HTMLElement).getByRole("table", { name: "Technische Angaben je Schritt" });
    const cells = within(within(table).getAllByRole("row")[1]!).getAllByRole("cell").map((c) => c.textContent);
    expect(cells.at(-1)).toBe("audience");
  });

  it("neither shows nor asks for Technische Angaben without the role", async () => {
    const details = vi.fn(async (): Promise<DetailsAnswer> => ({ kind: "found", details: DETAILS }));
    shown({ kind: "found", run: run({ technical: false }) }, { details });
    expect(await screen.findByRole("table")).toBeTruthy();
    expect(screen.queryByText("Technische Angaben")).toBeNull();
    expect(details).not.toHaveBeenCalled();
  });

  it("shows no Technische Angaben when flow-api refuses them", async () => {
    const details = vi.fn(async (): Promise<DetailsAnswer> => ({ kind: "refused" }));
    shown({ kind: "found", run: run({ technical: true }) }, { details });
    expect(await screen.findByRole("table")).toBeTruthy();
    await act(async () => undefined);
    expect(details).toHaveBeenCalled();
    expect(screen.queryByText("Technische Angaben")).toBeNull();
  });
});

describe("a run the workflow stopped with a message (#63)", () => {
  it("shows the message of the end step", async () => {
    shown({ kind: "found", run: run({ state: "failed", output: { step: "stop", outcome: "failed", message: "Kunde K-7 ist gesperrt" } }) });
    expect(await screen.findByText("Der Ablauf hat den Lauf beendet: Kunde K-7 ist gesperrt")).toBeTruthy();
  });

  it("shows none for a run that succeeded or whose output is withheld", () => {
    expect(stopMessage(run({ state: "succeeded", output: { message: "x" } }))).toBeNull();
    expect(stopMessage(run({ state: "failed", output: null }))).toBeNull();
  });
});

describe("the step inspector of the run view", () => {
  const FAILED_PROBLEM = { code: "FLOW-TARGET-UNREACHABLE", attempts: 3, next: "resume" } as const;
  const failing = (): Run =>
    run({
      state: "failed",
      steps: [step("lesen", { output: { betrag: 12 } }), step("ablegen", { status: "failed", writes: true, provider: "archive", attempts: 3, problem: FAILED_PROBLEM })],
      problem: { ...FAILED_PROBLEM, step: "ablegen" },
    });

  it("opens the failed step from the start and every other step on request", async () => {
    shown({ kind: "found", run: failing() });
    const open = await screen.findByRole("button", { name: /ablegen/, expanded: true });
    expect(document.getElementById(open.getAttribute("aria-controls") ?? "")?.textContent).toContain("FLOW-TARGET-UNREACHABLE");
    const closed = screen.getByRole("button", { name: /lesen/, expanded: false });
    fireEvent.click(closed);
    expect(closed.getAttribute("aria-expanded")).toBe("true");
    const panel = document.getElementById(closed.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(within(panel).getByText(/"betrag": 12/)).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "Ergebnis von lesen kopieren" })).toBeTruthy();
    fireEvent.click(closed);
    expect(closed.getAttribute("aria-expanded")).toBe("false");
  });

  it("copies the result of a step and says so", async () => {
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    shown({ kind: "found", run: failing() });
    fireEvent.click(await screen.findByRole("button", { name: /lesen/, expanded: false }));
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Ergebnis von lesen kopieren" }));
    });
    expect(writeText).toHaveBeenCalledWith(JSON.stringify({ betrag: 12 }, null, 2));
    expect(screen.getByText("Kopiert")).toBeTruthy();
  });

  it("shows no result of a step whose payload is withheld", async () => {
    shown({ kind: "found", run: { ...failing(), payloadView: "withheld" } });
    fireEvent.click(await screen.findByRole("button", { name: /lesen/, expanded: false }));
    expect(screen.queryByText(/"betrag"/)).toBeNull();
  });

  it("adds kind, integration, times and the error to flow-admin's inspector", async () => {
    const details = vi.fn(
      async (): Promise<DetailsAnswer> => ({
        kind: "found",
        details: {
          runId: 42,
          workflow: "Rechnungseingang",
          deploymentDigest: null,
          state: "failed",
          position: 1,
          held: false,
          holdCause: null,
          stuckReason: null,
          retryOf: null,
          originRun: null,
          failedStep: "ablegen",
          errorClass: "retryable",
          errorCode: "HTTP-503",
          errorReason: null,
          correlationId: null,
          traceId: null,
          startedAt: null,
          steps: [
            {
              id: "ablegen",
              status: "failed",
              type: "archive/put@1",
              provider: "archive",
              capability: "put",
              attempts: 3,
              notSent: 0,
              startedAt: "2026-11-22T09:14:00+00:00",
              finishedAt: "2026-11-22T09:14:02+00:00",
              durationS: 2.2,
              errorClass: "retryable",
              errorCode: "HTTP-503",
              errorReason: null,
            },
          ],
        },
      }),
    );
    shown({ kind: "found", run: { ...failing(), technical: true } }, { details });
    const open = await screen.findByRole("button", { name: /ablegen/, expanded: true });
    const panel = document.getElementById(open.getAttribute("aria-controls") ?? "") as HTMLElement;
    await within(panel).findByText("archive/put@1");
    for (const value of ["archive/put", "retryable", "HTTP-503"]) {
      expect(panel.textContent).toContain(value);
    }
  });

  it("reads a run that has not ended again every 5 seconds, in place", async () => {
    vi.useFakeTimers();
    try {
      const { read } = shown({ kind: "found", run: run({ state: "running" }) });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(screen.getByText(/aktualisiert sich alle 5 Sekunden/)).toBeTruthy();
      const before = read.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5000);
      });
      expect(read.mock.calls.length).toBe(before + 1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not read a run again by itself that waits for a person or holds", async () => {
    vi.useFakeTimers();
    try {
      for (const waiting of [run({ state: "waiting" }), run({ state: "running", held: true }), run({ state: "paused" })]) {
        const { read } = shown({ kind: "found", run: waiting });
        await act(async () => {
          await vi.advanceTimersByTimeAsync(12000);
        });
        expect(read).toHaveBeenCalledTimes(1);
        cleanup();
      }
    } finally {
      vi.useRealTimers();
    }
  });

  it("reads an ended run only when asked", async () => {
    vi.useFakeTimers();
    try {
      const { read } = shown({ kind: "found", run: run() });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(12000);
      });
      expect(read).toHaveBeenCalledTimes(1);
      expect(screen.queryByText(/aktualisiert sich/)).toBeNull();
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name: "Aktualisieren" }));
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(read).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });
});

// Debugging from a failed run (feedback 2026-12-30): the run of the field
// failed at its first step before that step began, since a value of its
// settings could not be computed; flow-api named the step only beside the run.
describe("debugging a failed run", () => {
  const TREE_UNTITLED = {
    triggers: [{ id: "von-hand", type: "manual@1" }],
    steps: [
      { id: "pruefen", type: "soap/lookup@1" },
      { id: "ablegen", type: "files/write_file@1" },
    ],
  };
  const NAMES: Record<string, string> = { "manual@1": "Von Hand starten", "soap/lookup@1": "SOAP-Abfrage", "files/write_file@1": "Datei schreiben" };
  const before = (extra: Partial<Run> = {}): Run =>
    run({
      workflow: "ust-id",
      state: "failed",
      steps: [],
      tree: TREE_UNTITLED,
      failedStep: "pruefen",
      errorClass: "expression",
      problem: { code: "FLOW-STEP-FAILED", attempts: 0, next: "ask_operator", step: "", reason: null },
      ...extra,
    });
  const named = { names: async () => (type: string) => NAMES[type] };

  it("names steps without a title by their block, as the editor does", async () => {
    shown({ kind: "found", run: before() }, named);
    const table = await screen.findByRole("table", { name: "Schritte" });
    expect(await within(table).findByRole("button", { name: "SOAP-Abfrage" })).toBeTruthy();
    expect(within(table).queryByRole("button", { name: "pruefen" })).toBeNull();
  });

  it("names the step a run failed at before it began, in plain words, with the editor as next step", async () => {
    shown({ kind: "found", run: before() }, named);
    const alert = await screen.findByRole("alert");
    await within(alert).findByRole("link", { name: "„SOAP-Abfrage“ im Editor öffnen" });
    expect(alert.querySelector('[data-pk-part="what"]')?.textContent).toBe(
      "Der Schritt „SOAP-Abfrage“ konnte nicht beginnen. Ein Wert im Schritt lässt sich mit dieser Eingabe nicht berechnen. Der Lauf hat dort angehalten; dieser Schritt und die folgenden liefen nicht.",
    );
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe(
      "Öffnen Sie den Schritt im Editor, prüfen Sie seine Werte und testen Sie mit den Daten dieses Laufs.",
    );
    expect(within(alert).getByRole("link", { name: "„SOAP-Abfrage“ im Editor öffnen" }).getAttribute("href")).toBe("/workflows/ust-id/edit?step=pruefen");
  });

  it("shows the step the run stopped at as an open row instead of an empty table", async () => {
    shown({ kind: "found", run: before() }, named);
    const table = await screen.findByRole("table", { name: "Schritte" });
    const row = await within(table).findByRole("button", { name: "SOAP-Abfrage", expanded: true });
    const panel = document.getElementById(row.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(within(panel).getByText("Ein Wert im Schritt lässt sich mit dieser Eingabe nicht berechnen.")).toBeTruthy();
    expect(within(panel).getByText(/hat nicht begonnen/)).toBeTruthy();
    expect(within(panel).getByRole("link", { name: "Im Editor an diesem Schritt öffnen" }).getAttribute("href")).toBe("/workflows/ust-id/edit?step=pruefen");
    // One row, and the details of the open step below it.
    expect(column("Zustand")).toEqual(["Fehlgeschlagen", ""]);
  });

  it("blames the time limit and never the values of the step when an expression ran out of time (issue 242)", async () => {
    const problem = { code: "FLOW-STEP-FAILED", attempts: 0, next: "resume", step: "pruefen", reason: "FLOW-EXPR-TIMEOUT" } as const;
    shown({ kind: "found", run: before({ problem, actions: ["resume"] }) }, named);
    const table = await screen.findByRole("table", { name: "Schritte" });
    const row = await within(table).findByRole("button", { name: "SOAP-Abfrage", expanded: true });
    const panel = document.getElementById(row.getAttribute("aria-controls") ?? "") as HTMLElement;
    expect(within(panel).getByText("Die Berechnung hat das Zeitlimit überschritten.")).toBeTruthy();
    const alert = screen.getByRole("alert");
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe("Meist war nur der Rechner ausgelastet. Wählen Sie „Noch einmal starten“.");
    expect(document.body.textContent).not.toContain("lässt sich mit dieser Eingabe nicht berechnen");
    expect(document.body.textContent).not.toContain("prüfen Sie seine Werte");
  });

  it("links every step to its place in the editor, a step in a branch by its own id", async () => {
    const steps = [step("write/check", { status: "failed", problem: { code: "FLOW-STEP-FAILED", attempts: 1, next: "check_input" } })];
    shown({ kind: "found", run: run({ workflow: "angebot", state: "failed", steps, problem: { code: "FLOW-STEP-FAILED", attempts: 1, next: "check_input", step: "write/check" } }) });
    const table = await screen.findByRole("table", { name: "Schritte" });
    expect(within(table).getByRole("link", { name: "Im Editor an diesem Schritt öffnen" }).getAttribute("href")).toBe("/workflows/angebot/edit?step=check");
  });

  it("offers the test with the run's data at once, at the failed step, where the person sees the values", async () => {
    window.sessionStorage.clear();
    shown({ kind: "found", run: before({ input: { id: "DE123" } }) }, named);
    const alert = await screen.findByRole("alert");
    const test = within(alert).getByRole("link", { name: "Mit den Daten dieses Laufs testen" });
    expect(test.getAttribute("href")).toBe("/workflows/ust-id/edit?step=pruefen");
    fireEvent.click(test);
    expect(window.sessionStorage.getItem("flow-trial-input:ust-id")).toBe('{"id":"DE123"}');
    window.sessionStorage.clear();
  });

  it("says why there is no test with the run's data in the redacted view, and hands no outline over", async () => {
    window.sessionStorage.clear();
    const outline = { id: { type: "string", size: 36, sha256: "0".repeat(64) } };
    shown({ kind: "found", run: before({ payloadView: "redacted", input: outline }) }, named);
    const alert = await screen.findByRole("alert");
    expect(within(alert).queryByRole("link", { name: "Mit den Daten dieses Laufs testen" })).toBeNull();
    expect(within(alert).getByText(/Ihre Rolle sieht sie nicht/)).toBeTruthy();
    expect(alert.querySelector('[data-pk-part="todo"]')?.textContent).toBe("Öffnen Sie den Schritt im Editor und prüfen Sie seine Werte.");
    expect(window.sessionStorage.length).toBe(0);
  });

  it("says that no step began instead of an empty table", async () => {
    shown({ kind: "found", run: run({ state: "running", steps: [] }) });
    expect(await screen.findByText("Es hat kein Schritt begonnen.")).toBeTruthy();
    expect(screen.queryByRole("table", { name: "Schritte" })).toBeNull();
  });

  it("adds no row for a run that has a row for its failed step or did not fail", () => {
    const failing = run({ state: "failed", failedStep: "ablegen", problem: { code: "FLOW-STEP-FAILED", attempts: 1, next: "ask_operator", step: "ablegen" } });
    expect(stepRows(failing).rows).toHaveLength(2);
    expect(stepRows(run({ state: "paused", steps: [], failedStep: "x" })).rows).toHaveLength(0);
  });

  it("shows the head as one band of facts with the refresh at its end", async () => {
    shown({ kind: "found", run: run() });
    const head = (await screen.findByText("Version 3")).closest(".flow-run-head") as HTMLElement;
    expect(within(head).getByRole("button", { name: "Aktualisieren" })).toBeTruthy();
    expect([...head.querySelectorAll("dt")].map((d) => d.textContent)).toEqual(["Ablauf", "Version", "Zustand", "Herkunft", "Läuft als", "Gestartet"]);
  });
});
