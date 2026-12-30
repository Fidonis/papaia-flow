import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { TestLauncher } from "../../src/editor/TestLauncher";
import { TrialPanel, trialMarks, type TrialShown } from "../../src/editor/TrialPanel";
import type { Result, Trial, TrialRequest, TrialSample } from "../../src/releaseApi";
import { samplesOf, stopsOf, withTestData } from "../../src/editor/testData";
import { isReal } from "../../src/trialHandoff";
import type { BlockChoice, Definition } from "../../src/editor/structure";
import { BLOCKS, fiveSteps, withoutUi } from "./fixtures";

afterEach(cleanup);

const TRIAL: Trial = {
  workflow: "purchase",
  outcome: "succeeded",
  steps: [
    { step: "request", state: "succeeded", writes: false, input: {}, output: { item: "Monitor" }, approval: null, problemClass: null, problemCode: null, read: false },
    { step: "check", state: "succeeded", writes: false, input: { item: "Monitor" }, output: { ok: true }, approval: null, problemClass: null, problemCode: null, read: false },
    { step: "lead", state: "succeeded", writes: false, input: { question: "Freigeben?" }, output: { decision: "approved" }, approval: "approved", problemClass: null, problemCode: null, read: false },
    { step: "both/mail", state: "would_send", writes: true, input: { to: "team@example.org" }, output: null, approval: null, problemClass: null, problemCode: null, read: false },
  ],
  notReached: ["book", "done"],
};

const SHOWN: TrialShown = { trial: TRIAL, input: { item: "Monitor", price: 340 }, approval: "approved" };

function editor(trial: TrialShown | null, onCloseTrial = vi.fn()) {
  render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} trial={trial} onCloseTrial={onCloseTrial} />);
  return { onCloseTrial };
}

function card(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(".flow-editor-step")].find((c) => c.querySelector(".flow-editor-step-name")?.textContent === name);
  if (found === undefined) {
    throw new Error(`no step ${name}`);
  }
  return found;
}

describe("test run on the canvas (FLO-06)", () => {
  it("marks every step with what the test run did there", () => {
    editor(SHOWN);
    expect(card("Bestellantrag").dataset.trial).toBe("succeeded");
    expect(card("Teamleitung").dataset.trial).toBe("succeeded");
    // A step inside a section is found by the last part of its path.
    expect(card("Mail").dataset.trial).toBe("would_send");
    expect(card("Buchen").dataset.trial).toBe("not_reached");
    expect(within(card("Mail")).getByText("Würde senden")).toBeTruthy();
  });

  it("builds nothing while the result is shown: no insert point, no building in the step menu, no palette", async () => {
    const user = userEvent.setup();
    editor(SHOWN);
    expect(screen.queryByRole("button", { name: /einfügen$/ })).toBeNull();
    // The step menu offers only the settings (power-user round, 2026-12-30).
    await user.click(screen.getByRole("button", { name: "Aktionen für Teamleitung" }));
    expect(screen.getAllByRole("menuitem").map((i) => i.textContent)).toEqual(["Einstellungen …"]);
    expect(screen.queryByRole("complementary", { name: "Bausteine" })).toBeNull();
    // The joints of the insert points stay, so the lines through them are drawn.
    expect(document.querySelectorAll(".flow-editor-joint").length).toBeGreaterThan(0);
  });

  it("opens the input and output of a step from the list and from the canvas", async () => {
    const user = userEvent.setup();
    editor(SHOWN);
    const panel = screen.getByRole("region", { name: /^Probelauf / });
    expect(within(panel).getByText("Durchlaufen: 4 Schritte. Würde senden: 1. Nicht erreicht: 2. Er endete nach „Mail“.")).toBeTruthy();
    // Without a chosen step the panel shows the input of the test run.
    expect(within(panel).getByText("Monitor")).toBeTruthy();
    await user.click(within(panel).getByRole("button", { name: /Teamleitung/ }));
    expect(within(panel).getByRole("button", { name: /Teamleitung/ }).getAttribute("aria-current")).toBe("step");
    expect(within(panel).getByText("Freigeben?")).toBeTruthy();
    expect(within(panel).getByText("approved")).toBeTruthy();
    // The decision was given for the test run, not taken by anyone.
    expect(card("Teamleitung").querySelector(".flow-editor-step-trial")?.textContent).toBe("Genehmigt (vorgegeben)");
    expect(within(panel).getByText("Die Entscheidung wurde für den Probelauf vorgegeben; niemand wurde gefragt.", { exact: false })).toBeTruthy();
    expect(card("Teamleitung").dataset.current).toBe("");
    await user.click(card("Mail"));
    expect(within(panel).getByText("Würde senden:")).toBeTruthy();
    expect(within(panel).getByText("team@example.org")).toBeTruthy();
    await user.click(card("Buchen"));
    expect(within(panel).getByText("Der Probelauf hat diesen Schritt nicht erreicht. Er endete nach „Mail“.")).toBeTruthy();
  });

  it("hands the hiding of the result to the page", async () => {
    const user = userEvent.setup();
    const { onCloseTrial } = editor(SHOWN);
    await user.click(screen.getByRole("button", { name: "Probelauf ausblenden" }));
    expect(onCloseTrial).toHaveBeenCalledOnce();
  });

  it("shows the canvas for building again without a result", () => {
    editor(null);
    expect(screen.queryByRole("region", { name: /^Probelauf / })).toBeNull();
    expect(card("Teamleitung").dataset.trial).toBeUndefined();
    expect(screen.getByRole("complementary", { name: "Bausteine" })).toBeTruthy();
  });
});

describe("replay of a test run", () => {
  it("shows the input and output of the step the replay stands at", () => {
    const names: Record<string, string> = { request: "Antrag", check: "Prüfen", lead: "Teamleitung", mail: "Mail", book: "Buchen", done: "Bestätigen" };
    render(
      <TrialPanel lang="de" shown={SHOWN} label={(id) => names[id] ?? id} inspected="request" onInspect={vi.fn()} replay={1} onReplay={vi.fn()} onClose={vi.fn()} />,
    );
    expect(screen.getByRole("heading", { level: 3 }).textContent).toContain("Prüfen");
    expect(screen.getByRole("button", { name: /Prüfen/ }).getAttribute("aria-current")).toBe("step");
    // A yes or no reads as a word.
    expect(screen.getByText("ja")).toBeTruthy();
  });

  it("shows the steps up to the replay's position only, the one at it as current", () => {
    const marks = trialMarks("de", TRIAL, 1, null);
    expect([...marks.keys()]).toEqual(["request", "check"]);
    expect(marks.get("check")?.current).toBe(true);
    expect(marks.get("request")?.current).toBe(false);
  });

  it("shows every step and the steps not reached once the replay is over", () => {
    const marks = trialMarks("de", TRIAL, null, "mail");
    expect([...marks.keys()]).toEqual(["request", "check", "lead", "mail", "book", "done"]);
    expect(marks.get("mail")?.current).toBe(true);
    expect(marks.get("book")?.state).toBe("not_reached");
  });
});

describe("the start fields in the trial form", () => {
  it("names them by their label, marks the required one and starts nothing while it is empty", async () => {
    const user = userEvent.setup();
    const draft: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "probe" },
      spec: {
        triggers: [
          {
            id: "manual",
            type: "manual@1",
            input_schema: { type: "object", required: ["kundenname"], properties: { kundenname: { type: "string", title: "Name des Kunden" }, menge: { type: "string", title: "Menge" } } },
          },
        ],
        steps: [],
      },
    };
    const empty = vi.fn(() => Promise.resolve({ kind: "ok", value: { trigger: "manual", input: {}, placeholders: [] } } as Result<TrialSample>));
    const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "/x" }));
    const prepare = vi.fn(() => Promise.resolve(true));
    render(<TestLauncher lang="de" csrf="c1" workflow="probe" prepare={prepare} run={run} sample={empty} go={vi.fn()} definition={() => draft} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    const name = within(form).getByRole("textbox", { name: "Name des Kunden (Pflichtfeld)" });
    expect(within(form).getByRole("textbox", { name: "Menge" })).toBeTruthy();
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(within(form).getByRole("alert").textContent).toBe("Füllen Sie die Pflichtfelder aus: Name des Kunden.");
    expect(prepare).not.toHaveBeenCalled();
    await user.type(name, "Muster GmbH");
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(run).toHaveBeenCalledOnce();
  });
});

describe("the data of a provider's trigger in the trial form", () => {
  it("offers what the trigger hands on, prefilled with the catalogue's example, and sends it as typed", async () => {
    const user = userEvent.setup();
    const draft: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "eingang" },
      spec: { triggers: [{ id: "neu", type: "files/new_file@1", config: { folder: "eingang" } }], steps: [] },
    };
    const blocks: BlockChoice[] = [
      {
        type: "files/new_file@1",
        kind: "trigger",
        name: "Neue oder geänderte Datei",
        output: {
          type: "object",
          required: ["path", "size"],
          properties: {
            path: { type: "string", "x-title": { de: "Pfad", en: "Path" } },
            size: { type: "integer", "x-title": { de: "Größe in Byte", en: "Size in bytes" } },
          },
        },
        example: { title: "Ein Scan", output: { path: "eingang/scan-0815.pdf", size: 48213 } },
      },
    ];
    const empty = vi.fn(() => Promise.resolve({ kind: "ok", value: { trigger: "neu", input: {}, placeholders: [] } } as Result<TrialSample>));
    const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "/x" }));
    render(<TestLauncher lang="de" csrf="c1" workflow="eingang" prepare={() => Promise.resolve(true)} run={run} sample={empty} go={vi.fn()} definition={() => draft} blocks={blocks} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    expect(within(form).queryByText(/bringt keine Felder mit/)).toBeNull();
    expect(within(form).getByText("Beispielwerte, wie sie der Auslöser „Neue oder geänderte Datei“ mitbringt. Passen Sie sie an Ihren Fall an.")).toBeTruthy();
    const path = within(form).getByRole("textbox", { name: "Pfad (Pflichtfeld)" }) as HTMLInputElement;
    expect(path.value).toBe("eingang/scan-0815.pdf");
    expect((within(form).getByRole("textbox", { name: "Größe in Byte (Pflichtfeld)" }) as HTMLInputElement).value).toBe("48213");
    await user.clear(path);
    await user.type(path, "eingang/rechnung.pdf");
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    await waitFor(() => expect(run).toHaveBeenCalledOnce());
    expect(run.mock.calls[0]?.[0].input).toEqual({ path: "eingang/rechnung.pdf", size: 48213 });
  });
});

describe("Testen in the editor (FL-05)", () => {
  const sample = (): Promise<Result<TrialSample>> =>
    Promise.resolve({ kind: "ok", value: { trigger: "request", input: { item: "Stuhl", price: 120, urgent: false }, placeholders: [] } });

  function launcher(prepare = vi.fn(() => Promise.resolve(true))) {
    const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "https://id.example/authorize?x=1" }));
    const go = vi.fn();
    render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={prepare} run={run} sample={sample} go={go} />);
    return { prepare, run, go };
  }

  it("asks for the trigger's fields, saves the draft, and comes back to the editor", async () => {
    const user = userEvent.setup();
    const { prepare, run, go } = launcher();
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    const price = await within(form).findByRole("textbox", { name: "Price" });
    expect((within(form).getByRole("textbox", { name: "Item" }) as HTMLInputElement).value).toBe("Stuhl");
    await user.clear(price);
    await user.type(price, "340");
    await user.click(within(form).getByRole("checkbox", { name: "Urgent" }));
    await user.click(within(form).getByRole("radio", { name: "abgelehnt" }));
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(prepare).toHaveBeenCalledOnce();
    expect(run).toHaveBeenCalledWith(
      { workflow: "purchase", definition: null, input: { item: "Stuhl", price: 340, urgent: true }, approval: "rejected", page: "editor" },
      "c1",
    );
    expect(go).toHaveBeenCalledWith("https://id.example/authorize?x=1");
  });

  it("starts nothing when the draft could not be saved", async () => {
    const user = userEvent.setup();
    const { run } = launcher(vi.fn(() => Promise.resolve(false)));
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    await within(form).findByRole("textbox", { name: "Item" });
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(run).not.toHaveBeenCalled();
    expect(screen.getByText("Der Probelauf konnte nicht starten. Es wurde nichts ausgeführt.")).toBeTruthy();
  });

  it("takes the input as text and refuses text that is no object", async () => {
    const user = userEvent.setup();
    const { run } = launcher();
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    await within(form).findByRole("textbox", { name: "Item" });
    await user.click(within(form).getByRole("button", { name: "Als Text bearbeiten" }));
    const raw = within(form).getByRole("textbox", { name: "Beispieleingabe (JSON-Objekt)" });
    await user.clear(raw);
    await user.type(raw, "[[1]");
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(run).not.toHaveBeenCalled();
    expect(within(form).getByRole("alert").textContent).toBe("Die Beispieleingabe ist kein JSON-Objekt.");
  });
});

describe("test data and partial trial runs (#63)", () => {
  const sample = (): Promise<Result<TrialSample>> => Promise.resolve({ kind: "ok", value: { trigger: "request", input: { item: "Stuhl" }, placeholders: [] } });

  it("sends the kept test data and the step to stop after", async () => {
    const user = userEvent.setup();
    const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "https://id.example/a" }));
    // Test data of an inline step (set@1) is never sent: the trial run would not use it.
    const draft = withTestData(withTestData(fiveSteps(), "done", { sent: true }), "check", { ok: true });
    render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} run={run} sample={sample} go={vi.fn()} definition={() => draft} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    expect(within(form).getByText("Ein Schritt nimmt seine festgehaltenen Testdaten statt eines Aufrufs.")).toBeTruthy();
    await within(form).findByRole("textbox", { name: "Item" });
    await user.selectOptions(within(form).getByLabelText("Anhalten nach"), "lead");
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(run.mock.calls[0]?.[0]).toMatchObject({ samples: { done: { output: { sent: true } } }, until: "lead" });
    expect(run.mock.calls[0]?.[0].samples).not.toHaveProperty("check");
  });

  const CALLED: TrialShown = {
    ...SHOWN,
    trial: { ...TRIAL, steps: [...TRIAL.steps.slice(0, 2), { ...TRIAL.steps[1]!, step: "done", output: { id: 7 } }], notReached: [] },
  };

  it("keeps the output of a step that calls a system as its test data, outside the behaviour", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={onChange} lockedBy={null} trial={CALLED} onCloseTrial={vi.fn()} />);
    const panel = document.querySelector<HTMLElement>(".flow-trial-panel")!;
    // An inline step is computed in every trial run; its output is no test data.
    await user.click(within(panel).getByRole("button", { name: /^Prüfen/ }));
    expect(within(panel).queryByRole("button", { name: "Als Testdaten festhalten" })).toBeNull();
    await user.click(within(panel).getByRole("button", { name: /^Bestätigen/ }));
    await user.click(within(panel).getByRole("button", { name: "Als Testdaten festhalten" }));
    const next = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect(samplesOf(next)).toEqual({ done: { output: { id: 7 } } });
    expect(withoutUi(next)).toEqual(withoutUi(fiveSteps()));
    expect(within(panel).getByRole("status").textContent).toBe("Testdaten festgehalten");
  });

  it("never keeps real data: not after a live read anywhere in the walk, not from a real run's input", () => {
    // The live read of "request" feeds "done": its output derives from real data too.
    const live: TrialShown = { ...CALLED, trial: { ...CALLED.trial, steps: CALLED.trial.steps.map((s, i) => (i === 0 ? { ...s, read: true } : s)) } };
    const { unmount } = render(<TrialPanel lang="de" shown={live} label={(id) => id} inspected="done" onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} onKeep={vi.fn()} />);
    expect(screen.getByText("Ausgabe")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Als Testdaten festhalten" })).toBeNull();
    unmount();
    render(<TrialPanel lang="de" shown={{ ...CALLED, real: true }} label={(id) => id} inspected="done" onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} onKeep={vi.fn()} />);
    expect(screen.getByText("Ausgabe")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Als Testdaten festhalten" })).toBeNull();
  });

  it("opens the trial form with the input of a past run handed over from its run page", async () => {
    window.sessionStorage.setItem("flow-trial-input:purchase", JSON.stringify({ item: "Lampe" }));
    render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} sample={sample} go={vi.fn()} />);
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    expect(((await within(form).findByRole("textbox", { name: "Item" })) as HTMLInputElement).value).toBe("Lampe");
    expect(window.sessionStorage.getItem("flow-trial-input:purchase")).toBeNull();
    expect(isReal("purchase")).toBe(false);
  });

  it("waits for the next call of a webhook and takes its input as real data (ADR 0188)", async () => {
    const user = userEvent.setup();
    const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "https://id.example/a" }));
    const hooked: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "purchase" },
      spec: { triggers: [{ id: "hook", type: "webhook/receive@1" }], steps: [] },
    };
    const listen = vi.fn(() => Promise.resolve({ kind: "ok" as const, input: { item: "Tisch", price: 99 }, runId: 7 }));
    render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} run={run} sample={sample} go={vi.fn()} definition={() => hooked} listen={listen} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    await within(form).findByRole("textbox", { name: "Item" });
    await user.click(within(form).getByRole("button", { name: "Nächsten Aufruf abwarten" }));
    await waitFor(() => expect((within(form).getByRole("textbox", { name: "Item" }) as HTMLInputElement).value).toBe("Tisch"));
    expect(within(form).getByText(/stammt aus einem echten Lauf/)).toBeTruthy();
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    expect(run.mock.calls[0]?.[0].input).toEqual({ item: "Tisch", price: 99 });
    expect(isReal("purchase")).toBe(true);
  });

  it("offers no recording without a webhook and says why a call gave no input", async () => {
    const user = userEvent.setup();
    const manual: Definition = { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "purchase" }, spec: { triggers: [{ id: "s", type: "manual@1" }], steps: [] } };
    const { unmount } = render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} sample={sample} go={vi.fn()} definition={() => manual} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    await screen.findByRole("textbox", { name: "Item" });
    expect(screen.queryByRole("button", { name: "Nächsten Aufruf abwarten" })).toBeNull();
    unmount();
    const hooked: Definition = { ...manual, spec: { triggers: [{ id: "h", type: "webhook@1" }], steps: [] } };
    const listen = vi.fn(() => Promise.resolve({ kind: "hidden" as const, runId: 8 }));
    render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} sample={sample} go={vi.fn()} definition={() => hooked} listen={listen} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    await screen.findByRole("textbox", { name: "Item" });
    await user.click(screen.getByRole("button", { name: "Nächsten Aufruf abwarten" }));
    expect((await screen.findByRole("alert")).textContent).toMatch(/nicht ganz sehen/);
  });

  it("marks a trial run of a real run's input as real until a trial run starts without it", async () => {
    const user = userEvent.setup();
    const run = vi.fn<(request: TrialRequest, csrf: string) => Promise<Result<string>>>(() => Promise.resolve({ kind: "ok", value: "https://id.example/a" }));
    window.sessionStorage.setItem("flow-trial-input:purchase", JSON.stringify({ item: "Lampe" }));
    const { unmount } = render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} run={run} sample={sample} go={vi.fn()} />);
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    await within(form).findByRole("textbox", { name: "Item" });
    await user.click(within(form).getByRole("button", { name: "Probelauf starten" }));
    await waitFor(() => expect(isReal("purchase")).toBe(true));
    unmount();
    render(<TestLauncher lang="de" csrf="c1" workflow="purchase" prepare={vi.fn(() => Promise.resolve(true))} run={run} sample={sample} go={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const again = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    await within(again).findByRole("textbox", { name: "Item" });
    await user.click(within(again).getByRole("button", { name: "Probelauf starten" }));
    await waitFor(() => expect(isReal("purchase")).toBe(false));
  });

  it("shows the message of an end step that fails on purpose", () => {
    const stopped: TrialShown = {
      ...SHOWN,
      trial: { ...TRIAL, outcome: "failed", steps: [{ ...TRIAL.steps[0]!, step: "done", state: "failed", output: null, problemClass: "failed", problemCode: "FLOW-STEP-FAILED", problemMessage: "Budget fehlt" }], notReached: [] },
    };
    render(<TrialPanel lang="de" shown={stopped} label={(id) => id} inspected="done" onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} />);
    expect(screen.getByRole("alert").textContent).toBe("Der Ablauf hat den Lauf beendet: Budget fehlt");
  });

  it("offers to stop only after a step the trial run answers one by one", () => {
    // check and book are set@1 and both is a section: the planner runs them inline.
    expect(stopsOf(fiveSteps()).map((s) => s.id)).toEqual(["lead", "mail", "done"]);
  });

  it("names the step a partial trial run stopped after and marks fixed data", () => {
    const partial: TrialShown = {
      ...SHOWN,
      trial: { ...TRIAL, steps: [{ ...TRIAL.steps[0]!, fixed: true }], notReached: ["check", "lead"], until: "request" },
    };
    render(<TrialPanel lang="de" shown={partial} label={(id) => id} inspected="request" onInspect={vi.fn()} replay={null} onReplay={vi.fn()} onClose={vi.fn()} />);
    expect(screen.getByText(/Angehalten nach „request“/)).toBeTruthy();
    expect(screen.getByText("Festgehaltene Testdaten")).toBeTruthy();
  });

  it("edits the test data in the example of a step", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={onChange} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Prüfen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const inline = screen.getByRole("form", { name: "Einstellungen für Prüfen" });
    expect(within(inline).queryByLabelText("Testdaten")).toBeNull();
    await user.click(within(inline).getByRole("button", { name: "Abbrechen" }));
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigen" });
    // The test data stand in the example, open, beside what the step passes on.
    expect(within(form).getByRole("heading", { name: "Beispiel" })).toBeTruthy();
    const field = within(form).getByLabelText("Testdaten");
    await user.click(field);
    await user.paste('{"ok": false');
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(screen.getAllByText(/kein gültiges JSON/).length).toBeGreaterThan(0);
    await user.click(field);
    await user.keyboard("{End}");
    await user.paste("}");
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(samplesOf(onChange.mock.calls.at(-1)?.[0] as Definition)).toEqual({ done: { output: { ok: false } } });
  });
});

describe("live preview of a text that takes values (#63)", () => {
  it("evaluates the text over the trigger sample and the test data, and shows an error with its place", async () => {
    const user = userEvent.setup();
    const evaluate = vi.fn(async (template: string, context: Readonly<Record<string, unknown>>) =>
      template.includes("broken")
        ? ({ ok: false, message: "unknown name", line: 1, column: 3 } as const)
        : ({ ok: true, value: `Hallo ${String((context.steps as Record<string, { output: { ok: boolean } }>).mail?.output.ok)}`, type: "string" } as const),
    );
    const MAIL = { type: "mail/send@1", kind: "step" as const, name: "E-Mail senden", schema: { type: "object", properties: { subject: { type: "string", title: "Betreff" } }, required: ["subject"] } };
    const draft = withTestData(fiveSteps(), "mail", { ok: true });
    render(<Editor lang="de" initial={draft} blocks={[...BLOCKS.filter((b) => b.type !== "mail/send@1"), MAIL]} onChange={vi.fn()} lockedBy={null} evaluate={evaluate} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigen" });
    const field = within(form).getByLabelText("Betreff");
    await user.click(field);
    await user.paste("${steps.mail.output.ok}");
    expect(await within(form).findByText("Ergibt mit den Testdaten: Hallo true", undefined, { timeout: 2000 })).toBeTruthy();
    expect(evaluate.mock.calls.at(-1)?.[1]).toMatchObject({ steps: { mail: { output: { ok: true } } } });
    await user.paste(" broken");
    expect(await within(form).findByText(/Zeile 1, Spalte 3/, undefined, { timeout: 2000 })).toBeTruthy();
  });
});

describe("the trial form follows the draft in the editor", () => {
  it("asks for a start field the stored draft does not have yet", async () => {
    const user = userEvent.setup();
    const draft: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "probe" },
      spec: {
        triggers: [{ id: "manual", type: "manual@1", input_schema: { type: "object", properties: { kunde: { type: "string", title: "Kunde", examples: ["Muster GmbH"] } } } }],
        steps: [],
      },
    };
    const empty = vi.fn(() => Promise.resolve({ kind: "ok", value: { trigger: "manual", input: {}, placeholders: [] } } as Result<TrialSample>));
    render(<TestLauncher lang="de" csrf="c1" workflow="probe" prepare={vi.fn(() => Promise.resolve(true))} sample={empty} go={vi.fn()} definition={() => draft} />);
    await user.click(screen.getByRole("button", { name: "Testen" }));
    const form = await screen.findByRole("form", { name: "Probelauf mit Beispieldaten" });
    expect(within(form).queryByText("Der Auslöser bringt keine Felder mit. Der Probelauf startet ohne Eingabe.")).toBeNull();
    expect((within(form).getByLabelText(/kunde/i) as HTMLInputElement).value).toBe("Muster GmbH");
    // Without an approval in the draft, nothing asks how approvals end.
    expect(within(form).queryByRole("group", { name: "Freigaben im Probelauf" })).toBeNull();
  });
});
