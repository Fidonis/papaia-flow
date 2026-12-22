// If/else in the editor: a new branch comes with "Wenn" and "Sonst", every way
// ends visibly, a lane rejoins later by dragging its end or through its menu
// (ADR 0154), and a step is guarded by an error path.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { LANE_END_TYPE } from "../../src/editor/Canvas";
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
  { type: "set@1", kind: "step", name: "Werte setzen", settings: "step" },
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

  it("names an end with a condition and draws the way on after it", () => {
    const gated = pdf();
    (gated.spec as { steps: Record<string, unknown>[] }).steps.splice(1, 0, { id: "stop", type: "end@1", outcome: "skipped", when: "${trigger.data.size == 0}" });
    open(gated);
    expect(screen.getByText(/^Ablauf endet · übersprungen, wenn size ist gleich ‚?0‘?$/)).toBeTruthy();
    expect(screen.queryByText("Wird nie erreicht")).toBeNull();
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
    // The card says so.
    expect(screen.getByText("Abgesichert: weiter bei Fehler")).toBeTruthy();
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
