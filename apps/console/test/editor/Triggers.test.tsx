// A trigger can be removed, replaced, noted and configured like a step (ADR 0211):
// its menu, the question before something is lost, the insert point
// and the finding of a draft without a trigger, undo, the palette and a drop on
// the trigger's card, its condition and its connection.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { BLOCK_TYPE } from "../../src/editor/Canvas";
import type { BlockChoice, Definition } from "../../src/editor/structure";
import { BLOCKS, fiveSteps } from "./fixtures";

afterEach(cleanup);

const MANUAL: BlockChoice = { type: "manual@1", kind: "trigger", name: "Von Hand starten", settings: "step" };
const MAIL: BlockChoice = { type: "mail/received@1", kind: "trigger", name: "Mail eingegangen", output: { type: "object", properties: { subject: { type: "string", title: "Betreff" } } } };
const ALL: readonly BlockChoice[] = [...BLOCKS, MANUAL, MAIL];

function open(initial: Definition, blocks: readonly BlockChoice[] = ALL, connections: readonly string[] = []) {
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={blocks} onChange={onChange} lockedBy={null} connections={connections} />);
  const last = (): Definition => {
    const call = onChange.mock.calls.at(-1);
    if (call === undefined) {
      throw new Error("no change");
    }
    return call[0];
  };
  return { onChange, last };
}

/** A form trigger with one field that a later step reads in its condition. */
function reading(): Definition {
  const base = fiveSteps();
  const spec = base.spec as Record<string, unknown>;
  return {
    ...base,
    spec: {
      ...spec,
      triggers: [{ id: "request", type: "form@1", title: "Bestellantrag", input_schema: { type: "object", properties: { amount: { type: "number", title: "Betrag" } } } }],
      steps: (spec.steps as Record<string, unknown>[]).map((s) => (s.id === "book" ? { ...s, when: "${trigger.data.amount > 500}" } : s)),
    },
  };
}

/** The steps after a trigger of a provider, the mail inbox. */
function inbox(): Definition {
  const base = fiveSteps();
  const spec = base.spec as Record<string, unknown>;
  return { ...base, spec: { ...spec, triggers: [{ id: "inbox", type: "mail/received@1" }] } };
}

const API: BlockChoice = { type: "api@1", kind: "trigger", name: "Über die Schnittstelle starten", settings: "step" };
const WEBHOOK: BlockChoice = { type: "webhook@1", kind: "trigger", name: "Webhook", settings: "step" };
const SCHEDULE: BlockChoice = { type: "schedule/cron@1", kind: "trigger", name: "Zeitplan", output: { type: "object", properties: {} } };

/** The five steps after other triggers, optionally with the identity of the workflow. */
function withTriggers(triggers: unknown[], runAs?: unknown): Definition {
  const base = fiveSteps();
  const spec = base.spec as Record<string, unknown>;
  return { ...base, spec: { ...spec, triggers, ...(runAs === undefined ? {} : { run_as: runAs }) } };
}

function triggersIn(definition: Definition): unknown {
  return (definition.spec as Record<string, unknown>).triggers;
}

async function menu(user: ReturnType<typeof userEvent.setup>, name: string): Promise<void> {
  await user.click(screen.getByRole("button", { name: `Aktionen für ${name}` }));
}

describe("trigger on the canvas (ADR 0211)", () => {
  it("offers settings, replacement, note and removal in this order, and no move", async () => {
    const user = userEvent.setup();
    open(fiveSteps());
    await menu(user, "Bestellantrag");
    const items = within(screen.getByRole("menu")).getAllByRole("menuitem").map((i) => i.textContent);
    expect(items).toEqual(["Einstellungen …", "Auslöser ersetzen …", "Notiz …", "Auslöser entfernen"]);
    expect(screen.getByRole("menuitem", { name: "Einstellungen …" })).toBe(document.activeElement);
  });

  it("removes a trigger nothing reads without asking; the insert point and the finding return, undo brings it back", async () => {
    const user = userEvent.setup();
    const { last } = open(fiveSteps());
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser entfernen" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(triggersIn(last())).toEqual([]);
    expect(screen.getByRole("status").textContent).toBe("„Bestellantrag“ entfernt. Wählen Sie einen neuen Auslöser.");
    // The insert point of the trigger names itself on the canvas, not only to a screen reader.
    expect(document.querySelector(".flow-editor-point-name")?.textContent).toBe("Auslöser einfügen");
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label")).toBe("Auslöser einfügen"));
    expect(screen.getByText("Kein Auslöser: Der Ablauf hat nichts, womit er startet.")).toBeTruthy();

    // The finding leads to the block choice at the trigger's insert point.
    await user.click(screen.getByRole("button", { name: "Auslöser wählen" }));
    expect(screen.getByRole("dialog", { name: "Baustein wählen" })).toBeTruthy();
    await user.keyboard("{Escape}");

    await user.keyboard("{Control>}z{/Control}");
    expect(triggersIn(last())).toEqual([{ id: "request", type: "form@1", title: "Bestellantrag" }]);
    expect(screen.queryByText("Kein Auslöser: Der Ablauf hat nichts, womit er startet.")).toBeNull();
  });

  it("asks before a removal that breaks a step and loses form fields, and does nothing on cancel", async () => {
    const user = userEvent.setup();
    const { onChange, last } = open(reading());
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser entfernen" }));
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ entfernen?" });
    expect(dialog.textContent).toContain("1 Schritt verwendet einen Wert dieses Auslösers (z. B. „Betrag“). Er zeigt danach einen Fehler, bis Sie ihn anpassen.");
    expect(dialog.textContent).toContain("Die Startfelder des Auslösers gehen verloren.");
    expect(dialog.textContent).not.toContain("Einstellungen des Auslösers");
    expect(within(dialog).getByRole("button", { name: "Abbrechen" })).toBe(document.activeElement);
    await user.click(within(dialog).getByRole("button", { name: "Abbrechen" }));
    expect(onChange).not.toHaveBeenCalled();

    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser entfernen" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Entfernen" }));
    expect(triggersIn(last())).toEqual([]);
    // The removed trigger still names the field by its label.
    expect(screen.getByText("Der Schritt „Buchen“ verwendet einen Wert („Betrag aus dem Auslöser“), den es im Ablauf nicht mehr gibt.")).toBeTruthy();
    // "Zum Feld" of the finding in the step's condition goes to the value the condition reads (backlog #11).
    const item = screen.getAllByRole("listitem").find((li) => li.textContent?.startsWith("Der Schritt „Buchen“") === true);
    await user.click(within(item!).getByRole("button", { name: "Zum Feld" }));
    const group = screen.getByRole("group", { name: "Nur ausführen, wenn …" });
    await vi.waitFor(() => expect(document.activeElement).toBe(within(group).getByLabelText("Wenn")));
  });

  it("removes a trigger with the keyboard only, the question opening on its cancel button", async () => {
    const user = userEvent.setup();
    const { last } = open(reading());
    for (let n = 0; n < 40 && document.activeElement?.getAttribute("aria-label") !== "Aktionen für Bestellantrag"; n += 1) {
      await user.tab();
    }
    await user.keyboard("{Enter}");
    for (let n = 0; n < 5 && document.activeElement?.textContent !== "Auslöser entfernen"; n += 1) {
      await user.keyboard("{ArrowDown}");
    }
    await user.keyboard("{Enter}");
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ entfernen?" });
    expect(within(dialog).getByRole("button", { name: "Abbrechen" })).toBe(document.activeElement);
    await user.tab();
    expect(within(dialog).getByRole("button", { name: "Entfernen" })).toBe(document.activeElement);
    await user.keyboard("{Enter}");
    expect(triggersIn(last())).toEqual([]);
  });

  it("asks before removing a trigger whose data a branch checks", async () => {
    const user = userEvent.setup();
    const base = fiveSteps();
    const spec = base.spec as Record<string, unknown>;
    const branched = {
      ...base,
      spec: {
        ...spec,
        steps: [...(spec.steps as unknown[]), { id: "kind", type: "switch@1", cases: [{ when: "${trigger.data.type == 'pdf'}", steps: [{ id: "noop", type: "set@1" }] }] }],
      },
    };
    open(branched);
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser entfernen" }));
    expect(screen.getByRole("dialog").textContent).toContain("1 Schritt verwendet einen Wert dieses Auslösers (z. B. „type“).");
  });

  it("replaces a trigger from its menu in one change; start fields of a person's trigger move along", async () => {
    const user = userEvent.setup();
    const { onChange, last } = open(reading());
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser ersetzen …" }));
    const chooser = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ ersetzen: neuen Auslöser wählen" });
    expect(within(chooser).getByRole("heading", { level: 2 }).textContent).toBe("Auslöser „Bestellantrag“ ersetzen: neuen Auslöser wählen");
    // The trigger in place is no choice.
    expect(within(chooser).getAllByRole("button").map((b) => b.textContent)).toEqual(["Von Hand starten", "Mail eingegangen", "Schließen"]);
    await user.click(within(chooser).getByRole("button", { name: "Von Hand starten" }));
    // The fields move along and the step still reads "amount"; only the name is lost.
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ durch „Von Hand starten“ ersetzen?" });
    expect(dialog.textContent).toContain("Die Einstellungen des Auslösers (z. B. Bedingung, Verbindung, Adresse) gehen verloren.");
    expect(dialog.textContent).not.toContain("Schritt");
    expect(dialog.textContent).not.toContain("Startfelder");
    await user.click(within(dialog).getByRole("button", { name: "Ersetzen" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(triggersIn(last())).toEqual([{ id: "manual", type: "manual@1", input_schema: { type: "object", properties: { amount: { type: "number", title: "Betrag" } } } }]);
    expect(screen.getByRole("status").textContent).toBe("„Bestellantrag“ durch „Von Hand starten“ ersetzt.");
  });

  it("replaces through the palette and by a drop on the trigger's card, asking when a read breaks", async () => {
    const user = userEvent.setup();
    const { last } = open(reading());
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    await user.click(within(palette).getByRole("button", { name: "Mail eingegangen" }));
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ durch „Mail eingegangen“ ersetzen?" });
    expect(dialog.textContent).toContain("1 Schritt verwendet einen Wert, den „Mail eingegangen“ nicht liefert (z. B. „Betrag“).");
    await user.click(within(dialog).getByRole("button", { name: "Ersetzen" }));
    expect(triggersIn(last())).toEqual([{ id: "mail-received", type: "mail/received@1" }]);

    const card = screen.getByRole("button", { name: "Aktionen für Mail eingegangen" }).closest(".flow-editor-step")!;
    const data = { dataTransfer: { types: [BLOCK_TYPE], getData: (t: string) => (t === BLOCK_TYPE ? "manual@1" : ""), dropEffect: "none" } };
    fireEvent.dragOver(card, data);
    fireEvent.drop(card, data);
    expect(triggersIn(last())).toEqual([{ id: "manual", type: "manual@1" }]);
    // A step block dropped on the card changes nothing, and says so.
    const manual = screen.getByRole("button", { name: "Aktionen für Von Hand starten" }).closest(".flow-editor-step")!;
    fireEvent.drop(manual, { dataTransfer: { ...data.dataTransfer, getData: () => "set@1" } });
    expect(triggersIn(last())).toEqual([{ id: "manual", type: "manual@1" }]);
    expect(screen.getByRole("status").textContent).toBe("„Werte setzen“ ist kein Auslöser und lässt sich hier nicht ablegen.");
  });

  it("asks before a replacement drops the trigger's condition (an API start with a condition)", async () => {
    const user = userEvent.setup();
    const { onChange } = open(withTriggers([{ id: "api", type: "api@1", when: "${trigger.data.amount > 5}" }]), [...ALL, API]);
    await menu(user, "Über die Schnittstelle starten");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser ersetzen …" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Von Hand starten" }));
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Über die Schnittstelle starten“ durch „Von Hand starten“ ersetzen?" });
    expect(dialog.textContent).toContain("Die Einstellungen des Auslösers (z. B. Bedingung, Verbindung, Adresse) gehen verloren.");
    await user.click(within(dialog).getByRole("button", { name: "Abbrechen" }));
    expect(onChange).not.toHaveBeenCalled();
  });

  it("asks before the palette drops a webhook's address and answer, and names the identity the new trigger needs", async () => {
    const user = userEvent.setup();
    const hook = { id: "hook", type: "webhook@1", config: { path: "orders", profile: "plain" }, answer: { mode: "step" } };
    const { last } = open(withTriggers([hook], { mode: "caller" }), [...ALL, WEBHOOK, SCHEDULE]);
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    await user.click(within(palette).getByRole("button", { name: "Zeitplan" }));
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Webhook“ durch „Zeitplan“ ersetzen?" });
    expect(dialog.textContent).toContain("Die Einstellungen des Auslösers (z. B. Bedingung, Verbindung, Adresse) gehen verloren.");
    expect(dialog.textContent).toContain("„Zeitplan“ startet ohne Person; stellen Sie unter „Weitere Einstellungen › Identität“ ein Dienstkonto ein.");
    await user.click(within(dialog).getByRole("button", { name: "Ersetzen" }));
    expect(triggersIn(last())).toEqual([{ id: "schedule-cron", type: "schedule/cron@1" }]);
    // The finding leads to the identity of the workflow, not into the trigger's form.
    const item = screen.getAllByRole("listitem").find((li) => li.textContent?.startsWith("Zeitgesteuerte Abläufe brauchen ein Dienstkonto.") === true);
    await user.click(within(item!).getByRole("button", { name: "Zum Feld" }));
    expect(document.activeElement).toBe(screen.getByLabelText("Identität"));
    expect(screen.queryByRole("form", { name: /Einstellungen für/ })).toBeNull();
  });

  it("leaves a trigger as it is when the same block is chosen again", async () => {
    const user = userEvent.setup();
    const { onChange } = open(reading());
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    await user.click(within(palette).getByRole("button", { name: "Formular ausgefüllt" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toBe("„Bestellantrag“ ist bereits der Auslöser.");
  });

  it("does not guess which of several triggers the palette replaces", async () => {
    const user = userEvent.setup();
    const { onChange } = open(withTriggers([{ id: "request", type: "form@1", title: "Bestellantrag" }, { id: "inbox", type: "mail/received@1" }]));
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    await user.click(within(palette).getByRole("button", { name: "Von Hand starten" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toContain("Der Ablauf hat mehrere Auslöser. Ziehen Sie „Von Hand starten“ auf den Auslöser");
  });

  it("keeps a note on a trigger", async () => {
    const user = userEvent.setup();
    const { last } = open(fiveSteps());
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Notiz …" }));
    await user.type(screen.getByRole("textbox", { name: "Notiz" }), "Kommt aus dem Intranet");
    await user.click(screen.getByRole("button", { name: "Notiz speichern" }));
    expect((last().spec as { ui?: { notes?: Record<string, string> } }).ui?.notes).toEqual({ request: "Kommt aus dem Intranet" });
  });
});

describe("settings of a trigger (ADR 0211)", () => {
  it("sets the condition to start over the trigger's own data from its own row, not behind expert settings", async () => {
    const user = userEvent.setup();
    const { last } = open(inbox(), ALL, ["imap-office"]);
    await menu(user, "Mail eingegangen");
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: /Mail eingegangen/ });
    expect(within(form).queryByText("Dieser Baustein hat keine weiteren Einstellungen im Formular.")).toBeNull();
    expect(within(form).queryByText("Bedingung, Zeitlimit und Fehler")).toBeNull();
    // Optional and empty: a closed row at the end of the settings (ADR 0213, rule of interface spec C 3.2).
    expect(within(form).queryByRole("group", { name: "Nur starten, wenn …" })).toBeNull();
    await user.click(within(form).getByRole("button", { name: "Nur starten, wenn …" }));
    const group = within(form).getByRole("group", { name: "Nur starten, wenn …" });
    await user.selectOptions(within(group).getByLabelText("Wann startet der Ablauf?"), "form");
    expect(within(within(group).getByLabelText("Wenn")).getAllByRole("option").map((o) => o.textContent)).toEqual(["Bitte wählen", "Betreff"]);
    await user.selectOptions(within(group).getByLabelText("Wenn"), "trigger.data.subject");
    await user.selectOptions(within(group).getByLabelText("Vergleich"), "contains");
    await user.type(within(group).getByLabelText("Wert"), "Rechnung");
    // A trigger of a provider names its connection.
    await user.selectOptions(within(form).getByLabelText("Verbindung"), "imap-office");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(triggersIn(last())).toEqual([{ id: "inbox", type: "mail/received@1", connection: "imap-office", when: "${trigger.data.subject.contains('Rechnung')}" }]);
  });

  it("offers no connection for a built-in trigger", async () => {
    const user = userEvent.setup();
    open(fiveSteps(), ALL, ["imap-office"]);
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(screen.queryByLabelText("Verbindung")).toBeNull();
    expect(screen.getByRole("button", { name: "Nur starten, wenn …" })).toBeTruthy();
  });
});

describe("the start fields in the focus view of a person's trigger", () => {
  it("writes the fields built there into the trigger on Übernehmen", async () => {
    const user = userEvent.setup();
    const { last } = open(withTriggers([{ id: "manual", type: "manual@1", title: "Start" }]));
    await menu(user, "Start");
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Start" });
    await user.click(within(form).getByRole("button", { name: "Feld hinzufügen" }));
    await user.type(within(within(form).getByRole("group", { name: "Feld 1: feld" })).getByLabelText("Bezeichnung"), "Betrag");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(triggersIn(last())).toEqual([
      { id: "manual", type: "manual@1", title: "Start", input_schema: { type: "object", properties: { betrag: { type: "string", title: "Betrag" } } } },
    ]);
  });

  it("is not offered for a trigger no person starts", async () => {
    const user = userEvent.setup();
    open(withTriggers([{ id: "tick", type: "schedule/cron@1", title: "Takt", config: { cron: "0 7 * * 1" } }], { mode: "service", identity: "svc-flow-office" }));
    await menu(user, "Takt");
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Takt" });
    expect(within(form).queryByRole("button", { name: "Feld hinzufügen" })).toBeNull();
  });
});

describe("a block picked from the palette", () => {
  it("opens its settings at once, with the whole width for the form", async () => {
    const user = userEvent.setup();
    const empty: Definition = { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "probe" }, spec: { run_as: { mode: "caller" }, triggers: [], steps: [] } };
    open(empty);
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    await user.click(within(palette).getByRole("button", { name: /^Von Hand starten/ }));
    expect(screen.getByRole("form", { name: "Einstellungen für Von Hand starten" })).toBeTruthy();
    const stage = document.querySelector(".flow-editor-stage")!;
    expect(stage.getAttribute("data-context")).toBeNull();
    // The canvas behind the form is out of reach, its cards included.
    expect(stage.querySelector(".flow-editor-canvas")?.hasAttribute("inert")).toBe(true);
    await user.click(screen.getByRole("button", { name: "Ablauf daneben zeigen" }));
    expect(stage.getAttribute("data-context")).toBe("shown");
    expect(stage.querySelector(".flow-editor-canvas")?.hasAttribute("inert")).toBe(false);
    expect(screen.getByRole("button", { name: "Ablauf ausblenden" }).getAttribute("aria-pressed")).toBe("true");
  });
});
