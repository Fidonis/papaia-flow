// If/else in the editor: a new branch comes with "Wenn" and "Sonst", every way
// ends visibly, a lane rejoins later by dragging its end or through its menu
// (ADR 0154), and a step is guarded by an error path.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { LANE_END_TYPE } from "../../src/editor/Canvas";
import { text } from "../../src/i18n";
import type { BlockChoice, Definition } from "../../src/editor/structure";

afterEach(cleanup);

const BLOCKS: readonly BlockChoice[] = [
  { type: "files/new_file@1", kind: "trigger", name: "Neue Datei" },
  { type: "switch@1", kind: "step", name: "Verzweigung", group: "decisions", settings: "step", template: { cases: [{ when: "", steps: [] }], default: [] } },
  {
    type: "end@1",
    kind: "step",
    name: "Ende",
    group: "control",
    settings: "step",
    template: { outcome: "succeeded" },
    schema: { type: "object", required: ["outcome"], properties: { outcome: { enum: ["succeeded", "skipped", "failed"] }, message: { type: "string", "x-title": { de: "Meldung", en: "Message" } } } },
  },
  { type: "try@1", kind: "step", name: "Versuch mit Fehlerpfad", group: "control", settings: "step", template: { steps: [], catch: [] } },
  { type: "docs/pdf_text@1", kind: "step", name: "PDF-Text lesen" },
  { type: "notify@1", kind: "step", name: "Benachrichtigen", settings: "step" },
  { type: "artifact.put@1", kind: "step", name: "Archivieren", settings: "step" },
  {
    type: "set@1",
    kind: "step",
    name: "Werte setzen",
    settings: "step",
    schema: { type: "object", required: ["values"], properties: { values: { type: "object", "x-title": { de: "Werte", en: "Values" } } } },
  },
];

function pdf(): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "pdf", title: "PDF" },
    spec: {
      triggers: [{ id: "file", type: "files/new_file@1" }],
      steps: [
        {
          id: "pdf",
          type: "switch@1",
          cases: [{ when: "${trigger.data.content_type == 'application/pdf'}", steps: [{ id: "read", type: "docs/pdf_text@1" }] }],
          default: [],
        },
        { id: "notify", type: "notify@1" },
        { id: "archive", type: "artifact.put@1" },
      ],
    },
  };
}

function open(initial: Definition) {
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={onChange} lockedBy={null} />);
  const last = (): Record<string, unknown>[] => {
    const call = onChange.mock.calls.at(-1);
    if (call === undefined) {
      throw new Error("no change");
    }
    return (call[0].spec as { steps: Record<string, unknown>[] }).steps;
  };
  return { onChange, last };
}

// A value in the name of a lane is quoted inside the quotes of the sentence: ‚…‘.
const CASE_END = "Wie geht es nach Zweig „content_type ist gleich ‚application/pdf‘“ weiter?";

describe("if/else on the canvas", () => {
  it("inserts a branch with \"Wenn\" and \"Sonst\" and asks for its condition", async () => {
    const user = userEvent.setup();
    const { last } = open({ ...pdf(), spec: { triggers: [{ id: "file", type: "files/new_file@1" }], steps: [] } });
    await user.click(screen.getByRole("button", { name: "Schritt nach Neue Datei einfügen" }));
    await user.click(within(screen.getByRole("dialog", { name: "Baustein wählen" })).getByRole("button", { name: "Verzweigung" }));
    expect(last()).toEqual([{ id: "switch", type: "switch@1", cases: [{ when: "", steps: [] }], default: [] }]);
    expect(screen.getByText("Fall 1: Bedingung fehlt")).toBeTruthy();
    // An empty "Sonst" goes on after the branch, and is no finding.
    expect(screen.getByText("Sonst: weiter")).toBeTruthy();
    // The settings open with the focus on the condition of the case.
    expect(document.activeElement?.id).toMatch(/-case-0-subject$/);
    expect(screen.getByText("Ende · erfolgreich")).toBeTruthy();
  });

  it("draws an end as an end and lets an ended lane rejoin nowhere", () => {
    const ended = pdf();
    ((ended.spec as { steps: Record<string, unknown>[] }).steps[0] as { default: unknown[] }).default = [{ id: "stop", type: "end@1", outcome: "failed", message: "Kein PDF" }];
    open(ended);
    expect(screen.getByText("Ablauf endet mit Fehler: Kein PDF")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: CASE_END }));
    const menu = screen.getByRole("menu", { name: CASE_END });
    expect(within(menu).queryByRole("menuitem", { name: /einmünden/ })).toBeNull();
    expect(within(menu).getByText(/Der andere Zweig beendet den Ablauf/)).toBeTruthy();
  });

  it("rejoins a lane later through the menu of its end, by keyboard", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    screen.getByRole("button", { name: CASE_END }).focus();
    await user.keyboard("{Enter}");
    const menu = screen.getByRole("menu", { name: CASE_END });
    expect(within(menu).getAllByRole("menuitem").map((b) => b.textContent)).toEqual([
      "Erst nach „Benachrichtigen“ einmünden (überspringt „Benachrichtigen“)",
      "Erst nach „Archivieren“ einmünden (überspringt „Benachrichtigen“, „Archivieren“)",
      "Ablauf hier beenden (erfolgreich)",
      "Ablauf hier mit Fehler beenden",
    ]);
    expect(document.activeElement?.textContent).toBe("Erst nach „Benachrichtigen“ einmünden (überspringt „Benachrichtigen“)");
    await user.keyboard("{Enter}");
    const steps = last();
    expect(steps.map((s) => s.id)).toEqual(["pdf", "archive"]);
    expect(steps[0]?.default).toEqual([{ id: "notify", type: "notify@1" }]);
    expect(screen.getByRole("status").textContent).toBe("„Benachrichtigen“ läuft jetzt nur noch im Zweig „Sonst“.");
  });

  it("rejoins a lane later when its end is dropped on an insert point", async () => {
    const { last, onChange } = open(pdf());
    const handle = screen.getByRole("button", { name: CASE_END });
    const data = new Map<string, string>();
    const transfer = { types: [LANE_END_TYPE], setData: (t: string, v: string) => data.set(t, v), getData: (t: string) => data.get(t) ?? "", effectAllowed: "none", dropEffect: "none" };
    vi.useFakeTimers();
    fireEvent.dragStart(handle, { dataTransfer: transfer });
    act(() => vi.runAllTimers());
    vi.useRealTimers();
    // Only the places where the lane may join are offered while it is dragged.
    const target = screen.getByRole("button", { name: "Erst nach „Benachrichtigen“ einmünden (überspringt „Benachrichtigen“)" });
    expect(target.hasAttribute("data-rejoin")).toBe(true);
    fireEvent.dragOver(target, { dataTransfer: transfer });
    fireEvent.drop(target, { dataTransfer: transfer });
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(last()[0]?.default).toEqual([{ id: "notify", type: "notify@1" }]);
  });

  it("ends a lane with a failure through its menu and asks for the message", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" }));
    await user.click(screen.getByRole("menuitem", { name: "Ablauf hier mit Fehler beenden" }));
    expect(last()[0]?.default).toEqual([{ id: "end", type: "end@1", outcome: "failed" }]);
    expect(screen.getByText("Ablauf endet mit Fehler")).toBeTruthy();
    // The message is asked for where it is written: the field has the focus.
    expect(document.activeElement?.id).toMatch(/-f-message$/);
  });

  it("refuses a rejoin that moves a step away from a step it reads, and says why", async () => {
    const user = userEvent.setup();
    const reading = pdf();
    (reading.spec as { steps: Record<string, unknown>[] }).steps[1] = { id: "notify", type: "notify@1", input: { text: "${steps.read.output.text}" } };
    open(reading);
    await user.click(screen.getByRole("button", { name: CASE_END }));
    const menu = screen.getByRole("menu", { name: CASE_END });
    expect(within(menu).queryByRole("menuitem", { name: /einmünden/ })).toBeNull();
    expect(within(menu).getByText("Später einmünden geht nicht: „Benachrichtigen“ verwendet „PDF-Text lesen“, das im Zweig „Sonst“ nicht läuft.")).toBeTruthy();
  });

  it("offers only the places where a rejoin of \"Sonst\" keeps every read, and names the others", async () => {
    const user = userEvent.setup();
    const reading = pdf();
    const steps = (reading.spec as { steps: Record<string, unknown>[] }).steps;
    (steps[0] as { default: unknown[] }).default = [{ id: "fetch", type: "notify@1" }];
    steps[2] = { id: "archive", type: "artifact.put@1", input: { text: "${steps.notify.output.id}" } };
    const { last } = open(reading);
    const otherwise = "Wie geht es nach Zweig „Sonst“ weiter?";
    await user.click(screen.getByRole("button", { name: otherwise }));
    const menu = screen.getByRole("menu", { name: otherwise });
    expect(within(menu).getAllByRole("menuitem", { name: /einmünden/ }).map((b) => b.textContent)).toEqual([
      "Erst nach „Archivieren“ einmünden (überspringt „Benachrichtigen“, „Archivieren“)",
    ]);
    expect(within(menu).getByText("Nicht an jeder Stelle: „Archivieren“ verwendet „Benachrichtigen“, das im Zweig „Sonst“ nicht läuft.")).toBeTruthy();
    await user.click(within(menu).getByRole("menuitem", { name: /einmünden/ }));
    expect((last()[0]?.cases as { steps: { id: string }[] }[])[0]?.steps.map((s) => s.id)).toEqual(["read", "notify", "archive"]);
  });

  it("blocks nothing for notes and a reply that read a step, and names a later read of a trigger", () => {
    const after = pdf();
    Object.assign(after.spec as object, { notes: { summary: "${steps.read.output.text}" }, conversation: { reply: { text: "${steps.archive.output.id}" } } });
    open(after);
    expect(screen.queryByText(/erst später läuft/)).toBeNull();
    cleanup();
    const early = pdf();
    Object.assign(early.spec as object, { concurrency: { key: "${steps.read.output.text}" } });
    open(early);
    const finding = screen.getByText(/^Der Schlüssel für gleichzeitige Läufe verwendet „PDF-Text lesen“, der erst später läuft\./);
    // A place of the whole workflow: no "Zum Feld" that would lead nowhere.
    expect(within(finding.closest("li") as HTMLElement).queryByRole("button", { name: "Zum Feld" })).toBeNull();
  });

  it("leads from a later read in a trigger's condition to that condition", async () => {
    const user = userEvent.setup();
    const early = pdf();
    (early.spec as { triggers: Record<string, unknown>[] }).triggers[0]!.when = "${steps.read.output.text == 'x'}";
    open(early);
    const finding = screen.getByText(/^Der Auslöser „Neue Datei“ verwendet „PDF-Text lesen“, der erst später läuft\./);
    await user.click(within(finding.closest("li") as HTMLElement).getByRole("button", { name: "Zum Feld" }));
    // The value the condition reads, not the choice of its mode (backlog #11).
    expect((document.activeElement as HTMLElement | null)?.id ?? "").toMatch(/-start-subject$/);
  });

  it("names an end with a condition and draws the way on after it", () => {
    const gated = pdf();
    (gated.spec as { steps: Record<string, unknown>[] }).steps.splice(1, 0, { id: "stop", type: "end@1", outcome: "skipped", when: "${trigger.data.size == 0}" });
    open(gated);
    expect(screen.getByText(/^Ablauf endet · übersprungen, wenn size ist gleich ‚?0‘?$/)).toBeTruthy();
    expect(screen.queryByText("Wird nie erreicht")).toBeNull();
  });
});

describe("the submission follows the findings", () => {
  it("is blocked exactly while a finding that blocks is listed", async () => {
    const user = userEvent.setup();
    const blocking = vi.fn<(blocked: boolean) => void>();
    const open = pdf();
    ((open.spec as { steps: { cases: { when: string }[] }[] }).steps[0]!.cases[0]!).when = "";
    render(<Editor lang="de" initial={open} blocks={BLOCKS} onChange={() => undefined} lockedBy={null} onBlocking={blocking} />);
    expect(blocking).toHaveBeenLastCalledWith(true);
    expect(screen.getByRole("region", { name: /^Probleme/ })).toBeTruthy();
    // Settled through the source: the finding goes, and so does the block.
    await user.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    const source = screen.getByRole("textbox", { name: "Definition als Text" }) as HTMLTextAreaElement;
    fireEvent.change(source, { target: { value: JSON.stringify(pdf(), null, 2) } });
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(blocking).toHaveBeenLastCalledWith(false);
    expect(screen.queryByRole("region", { name: /^Probleme/ })).toBeNull();
  });
});

describe("a note of flow-api about the assignees", () => {
  it("is listed as a hint and does not block the submission", () => {
    const blocking = vi.fn<(blocked: boolean) => void>();
    const note = {
      code: "FLOW-APPROVAL-GROUP-UNCHECKED" as const,
      step: "read",
      field: "assignees",
      values: { step: "PDF-Text lesen", kind: "Gruppe", name: "/sales/clerk" },
      warning: true as const,
    };
    render(<Editor lang="de" initial={pdf()} blocks={BLOCKS} onChange={() => undefined} lockedBy={null} remoteProblems={[note]} onBlocking={blocking} />);
    expect(blocking).toHaveBeenLastCalledWith(false);
    expect(screen.queryByRole("region", { name: /^Probleme/ })).toBeNull();
  });
});

describe("an error path around a step", () => {
  it("guards a step from its menu and ends the error path with a failure", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: "Aktionen für Benachrichtigen" }));
    await user.click(screen.getByRole("menuitem", { name: "Bei Fehler absichern …" }));
    const dialog = screen.getByRole("dialog", { name: "„Benachrichtigen“ bei Fehler absichern?" });
    expect((within(dialog).getByLabelText("Ablauf mit Fehler beenden") as HTMLInputElement).checked).toBe(true);
    await user.click(within(dialog).getByRole("button", { name: "Absichern" }));
    expect(last()[1]).toEqual({
      id: "try",
      type: "try@1",
      steps: [{ id: "notify", type: "notify@1" }],
      catch: [{ id: "end", type: "end@1", outcome: "failed" }],
    });
    // The try step is named by the step it guards.
    expect(screen.getByRole("button", { name: "Aktionen für Abgesichert: Benachrichtigen" })).toBeTruthy();
    // Taking it out again from the guarded step itself asks first, as the error path has a step.
    await user.click(screen.getByRole("button", { name: "Aktionen für Benachrichtigen" }));
    expect(screen.queryByRole("menuitem", { name: "Bei Fehler absichern …" })).toBeNull();
    await user.click(screen.getByRole("menuitem", { name: "Absicherung aufheben" }));
    expect(screen.getByText("Der Schritt in „Bei Fehler“ oder „Zum Schluss“ wird entfernt.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Absicherung aufheben" }));
    expect(last()[1]).toEqual({ id: "notify", type: "notify@1" });
  });

  it("lets the run go on after a failure without an error path, and takes that back", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: "Aktionen für Benachrichtigen" }));
    await user.click(screen.getByRole("menuitem", { name: "Bei Fehler absichern …" }));
    const dialog = screen.getByRole("dialog", { name: "„Benachrichtigen“ bei Fehler absichern?" });
    await user.click(within(dialog).getByLabelText("Weitermachen, als wäre nichts passiert"));
    await user.click(within(dialog).getByRole("button", { name: "Absichern" }));
    // No try step with an empty error path, which could not be saved.
    expect(last()[1]).toEqual({ id: "notify", type: "notify@1", on_error: "continue" });
    // The card says so, by a mark beside the name that stays with a finding too.
    expect(document.querySelector('[data-guard][title="Abgesichert: weiter bei Fehler"]')).not.toBeNull();
    await user.click(screen.getByRole("button", { name: "Aktionen für Benachrichtigen" }));
    expect(screen.queryByRole("menuitem", { name: "Bei Fehler absichern …" })).toBeNull();
    await user.click(screen.getByRole("menuitem", { name: "Absicherung aufheben" }));
    expect(last()[1]).toEqual({ id: "notify", type: "notify@1" });
  });

  it("lets a branch go on after a failure only in a try step, as the planner ignores its on_error", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: "Aktionen für Verzweigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Bei Fehler absichern …" }));
    const dialog = screen.getByRole("dialog", { name: "„Verzweigung“ bei Fehler absichern?" });
    await user.click(within(dialog).getByLabelText("Weitermachen, als wäre nichts passiert"));
    await user.click(within(dialog).getByRole("button", { name: "Absichern" }));
    const guarded = last()[0] as Record<string, unknown>;
    expect(guarded).toMatchObject({ id: "try", type: "try@1", catch: [{ id: "go-on", type: "set@1", title: "Weitermachen", values: {} }] });
    expect(guarded).not.toHaveProperty("on_error");
    expect((guarded.steps as Record<string, unknown>[])[0]).toMatchObject({ id: "pdf", type: "switch@1" });
    expect((guarded.steps as Record<string, unknown>[])[0]).not.toHaveProperty("on_error");
    // Taken back without a question: the error path only goes on.
    await user.click(screen.getByRole("button", { name: "Aktionen für Verzweigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Absicherung aufheben" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(last()[0]).toMatchObject({ id: "pdf", type: "switch@1" });
  });

  it("marks a step that reads a file (docs/pdf_text@1) as going on after a failure", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: "Aktionen für PDF-Text lesen" }));
    await user.click(screen.getByRole("menuitem", { name: "Bei Fehler absichern …" }));
    const dialog = screen.getByRole("dialog", { name: "„PDF-Text lesen“ bei Fehler absichern?" });
    await user.click(within(dialog).getByLabelText("Weitermachen, als wäre nichts passiert"));
    await user.click(within(dialog).getByRole("button", { name: "Absichern" }));
    expect((last()[0]?.cases as { steps: unknown[] }[])[0]?.steps[0]).toEqual({ id: "read", type: "docs/pdf_text@1", on_error: "continue" });
    const card = screen.getByRole("button", { name: "Aktionen für PDF-Text lesen" }).closest(".flow-editor-step") as HTMLElement;
    expect(card.querySelector('[data-guard][title="Abgesichert: weiter bei Fehler"]')).not.toBeNull();
    // A symbol the kit's sprite has (a test of the console checks every symbol against it).
    expect(card.querySelector("[data-guard] use")?.getAttribute("href")).toMatch(/sprite\.svg#pk-icon-shield-check$/);
  });

  it("lets a value step (set@1) go on only in a try step, and does not count its on_error as a guard", async () => {
    const user = userEvent.setup();
    const values = pdf();
    (values.spec as { steps: Record<string, unknown>[] }).steps[2] = { id: "keep", type: "set@1", title: "Merken", values: { a: 1 }, on_error: "continue" };
    const { last } = open(values);
    // on_error on set@1 does not guard: the guard is offered.
    await user.click(screen.getByRole("button", { name: "Aktionen für Merken" }));
    expect(screen.queryByRole("menuitem", { name: "Absicherung aufheben" })).toBeNull();
    await user.click(screen.getByRole("menuitem", { name: "Bei Fehler absichern …" }));
    const dialog = screen.getByRole("dialog", { name: "„Merken“ bei Fehler absichern?" });
    await user.click(within(dialog).getByLabelText("Weitermachen, als wäre nichts passiert"));
    await user.click(within(dialog).getByRole("button", { name: "Absichern" }));
    expect(last()[2]).toMatchObject({ type: "try@1", steps: [{ id: "keep", type: "set@1" }], catch: [{ type: "set@1", values: {} }] });
    // The step that only goes on is no card and no finding (flow-api takes `values: {}`);
    // the lane of the guarded step says it.
    expect(screen.queryByRole("button", { name: "Aktionen für Weitermachen" })).toBeNull();
    expect(screen.queryByText(/fehlt „Werte“/)).toBeNull();
    expect(screen.getAllByText("Bei Fehler: weiter")[0]).toBeTruthy();
    // A lane name cut off on the canvas keeps its full text, read out and as its tooltip.
    for (const lane of document.querySelectorAll<HTMLElement>(".flow-editor-lane-name")) {
      expect(lane.textContent).not.toMatch(/…$/);
      expect(lane.title.startsWith(lane.textContent ?? "-")).toBe(true);
    }
  });

  it("says that an error path of its own needs a step", async () => {
    const user = userEvent.setup();
    open(pdf());
    await user.click(screen.getByRole("button", { name: "Aktionen für Benachrichtigen" }));
    await user.click(screen.getByRole("menuitem", { name: "Bei Fehler absichern …" }));
    const dialog = screen.getByRole("dialog", { name: "„Benachrichtigen“ bei Fehler absichern?" });
    await user.click(within(dialog).getByLabelText("Schritte für den Fehlerfall selbst einfügen"));
    expect(within(dialog).getByText(/mindestens einen Schritt in „Bei Fehler“/)).toBeTruthy();
    await user.click(within(dialog).getByRole("button", { name: "Absichern" }));
    // The finding names the empty lane and the guard as the canvas does.
    expect(screen.getByText(/^Im Zweig „Bei Fehler[^“]*“ von „Abgesichert: Benachrichtigen“ fehlt ein Schritt\./)).toBeTruthy();
  });
});

describe("names on the canvas (focus PR backlog)", () => {
  it("names both insert points of an empty canvas beside them", () => {
    open({ apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "e" }, spec: { triggers: [], steps: [] } });
    const names = [...document.querySelectorAll(".flow-editor-point-name")].map((n) => n.textContent ?? "");
    expect(names).toHaveLength(2);
    for (const name of names) {
      expect(name.trim()).not.toBe("");
    }
  });

  it("gives a lane name its full text as its accessible name, even where it is cut off", () => {
    const long = pdf();
    const branch = (long.spec as { steps: Record<string, unknown>[] }).steps[0]!;
    branch.cases = [{ when: "${size(trigger.data.items.filter(i, i.price > 100 && i.vendor != 'Muster GmbH')) > 3}", steps: [{ id: "read", type: "docs/pdf_text@1" }] }];
    open(long);
    const names = [...document.querySelectorAll<HTMLElement>(".flow-editor-lane-name")];
    expect(names.length).toBeGreaterThan(0);
    for (const name of names) {
      expect(name.getAttribute("role")).toBe("note");
      expect(name.getAttribute("aria-label")).toBe(name.getAttribute("title"));
      expect(name.getAttribute("aria-label")?.startsWith(name.textContent ?? "")).toBe(true);
    }
    // A condition the canvas cannot say in words keeps its text in the accessible name.
    expect(names.some((n) => n.getAttribute("aria-label")?.includes("i.price > 100") === true)).toBe(true);
  });

  it("names the lanes of an error path alike", () => {
    for (const lang of ["de", "en"] as const) {
      const [catchOn, tryGoesOn] = [text(lang, "editor.lane.catchOn"), text(lang, "editor.lane.tryGoesOn")];
      expect(catchOn.split(":")[0], lang).toBe(tryGoesOn.split(":")[0]);
    }
  });
});

describe("a change on the canvas while the open step holds changes (ADR 0213)", () => {
  it("keeps the condition typed in an open if/else when \"Sonst\" is ended with a failure", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: /^Aktionen für Verzweigung/ }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const value = document.querySelector<HTMLInputElement>('[id$="-case-0-value"]')!;
    await user.clear(value);
    await user.type(value, "application/zip");
    await user.click(screen.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" }));
    await user.click(screen.getByRole("menuitem", { name: "Ablauf hier mit Fehler beenden" }));
    expect(last()[0]?.default).toEqual([{ id: "end", type: "end@1", outcome: "failed" }]);
    // The new end opens next: the open branch asks for its changes first.
    await user.click(within(screen.getByRole("dialog", { name: "Änderungen übernehmen?" })).getByRole("button", { name: "Übernehmen" }));
    const branch = last()[0] as { cases: { when: string }[]; default: unknown[] };
    expect(branch.cases[0]?.when).toContain("application/zip");
    expect(branch.default).toEqual([{ id: "end", type: "end@1", outcome: "failed" }]);
  });

  it("keeps \"Sonst\" taken away in the form when steps were moved into it on the canvas meanwhile", async () => {
    const user = userEvent.setup();
    const { last } = open(pdf());
    await user.click(screen.getByRole("button", { name: /^Aktionen für Verzweigung/ }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    await user.click(screen.getByRole("checkbox", { name: /Zweig „Sonst“/ }));
    await user.click(screen.getByRole("button", { name: CASE_END }));
    await user.click(within(screen.getByRole("menu", { name: CASE_END })).getAllByRole("menuitem", { name: /einmünden/ })[0]!);
    expect((last()[0]?.default as { id: string }[]).map((s) => s.id)).toEqual(["notify"]);
    await user.click(within(screen.getByRole("form", { name: /^Einstellungen für / })).getByRole("button", { name: "Übernehmen" }));
    expect((last()[0]?.default as { id: string }[]).map((s) => s.id)).toEqual(["notify"]);
  });

  it("asks before the guard of the open step is taken away, and keeps it away after \"Übernehmen\"", async () => {
    const user = userEvent.setup();
    const going: Definition = {
      ...pdf(),
      spec: { triggers: [{ id: "file", type: "files/new_file@1" }], steps: [{ id: "notify", type: "notify@1", title: "Melden", on_error: "continue" }] },
    };
    const { last } = open(going);
    await user.click(screen.getByRole("button", { name: "Aktionen für Melden" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const title = within(screen.getByRole("form", { name: "Einstellungen für Melden" })).getByRole("textbox", { name: "Bezeichnung" });
    await user.type(title, " jetzt");
    await user.click(screen.getByRole("button", { name: "Aktionen für Melden" }));
    await user.click(screen.getByRole("menuitem", { name: "Absicherung aufheben" }));
    await user.click(within(screen.getByRole("dialog", { name: "Änderungen übernehmen?" })).getByRole("button", { name: "Übernehmen" }));
    await vi.waitFor(() => expect(last()[0]).toEqual({ id: "notify", type: "notify@1", title: "Melden jetzt" }));
  });

  it("keeps the changes of an open try step when a step inside it is deleted", async () => {
    const user = userEvent.setup();
    const guarded: Definition = {
      ...pdf(),
      spec: {
        triggers: [{ id: "file", type: "files/new_file@1" }],
        steps: [
          {
            id: "guard",
            type: "try@1",
            title: "Absicherung",
            steps: [
              { id: "read", type: "docs/pdf_text@1" },
              { id: "notify", type: "notify@1" },
            ],
            catch: [{ id: "archive", type: "artifact.put@1" }],
          },
        ],
      },
    };
    const { last } = open(guarded);
    await user.click(screen.getByRole("button", { name: "Aktionen für Absicherung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const title = within(screen.getByRole("form", { name: "Einstellungen für Absicherung" })).getByRole("textbox", { name: "Bezeichnung" });
    await user.clear(title);
    await user.type(title, "PDF absichern");
    await user.click(screen.getByRole("button", { name: "Aktionen für PDF-Text lesen" }));
    await user.click(screen.getByRole("menuitem", { name: "Löschen" }));
    expect(screen.queryByRole("dialog", { name: "Änderungen übernehmen?" })).toBeNull();
    const form = screen.getByRole("form", { name: /^Einstellungen für / });
    expect((within(form).getByRole("textbox", { name: "Bezeichnung" }) as HTMLInputElement).value).toBe("PDF absichern");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const step = last()[0] as { title: string; steps: { id: string }[]; catch: { id: string }[] };
    expect(step.title).toBe("PDF absichern");
    expect(step.steps.map((s) => s.id)).toEqual(["notify"]);
    expect(step.catch.map((s) => s.id)).toEqual(["archive"]);
  });
});
