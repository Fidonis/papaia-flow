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
      triggers: [{ id: "request", type: "form@1", title: "Bestellantrag", input_schema: { type: "object", properties: { amount: { type: "number" } } } }],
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
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label")).toBe("Auslöser einfügen"));
    expect(screen.getByText("Kein Auslöser: Der Ablauf hat nichts, womit er startet.")).toBeTruthy();

    // The finding leads to the block choice at the trigger's insert point.
    await user.click(screen.getByRole("button", { name: "Zum Feld" }));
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
    expect(dialog.textContent).toContain("1 Schritt verwendet Werte dieses Auslösers (z. B. „amount“).");
    expect(dialog.textContent).toContain("Felder des Formulars gehen verloren.");
    expect(within(dialog).getByRole("button", { name: "Abbrechen" })).toBe(document.activeElement);
    await user.click(within(dialog).getByRole("button", { name: "Abbrechen" }));
    expect(onChange).not.toHaveBeenCalled();

    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser entfernen" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Entfernen" }));
    expect(triggersIn(last())).toEqual([]);
    expect(screen.getByText(/verwendet „trigger\.data\.amount“/)).toBeTruthy();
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
    expect(screen.getByRole("dialog").textContent).toContain("1 Schritt verwendet Werte dieses Auslösers (z. B. „type“).");
  });

  it("replaces a trigger from its menu in one change; start fields of a person's trigger move along", async () => {
    const user = userEvent.setup();
    const { onChange, last } = open(reading());
    await menu(user, "Bestellantrag");
    await user.click(screen.getByRole("menuitem", { name: "Auslöser ersetzen …" }));
    const chooser = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ ersetzen" });
    expect(within(chooser).getAllByRole("button").map((b) => b.textContent)).toEqual(["Formular ausgefüllt", "Von Hand starten", "Mail eingegangen", "Schließen"]);
    await user.click(within(chooser).getByRole("button", { name: "Von Hand starten" }));
    // Nothing is lost: the fields move along and the step still reads "amount".
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(triggersIn(last())).toEqual([{ id: "manual", type: "manual@1", input_schema: { type: "object", properties: { amount: { type: "number" } } } }]);
    expect(screen.getByRole("status").textContent).toBe("„Bestellantrag“ durch „Von Hand starten“ ersetzt.");
  });

  it("replaces through the palette and by a drop on the trigger's card, asking when a read breaks", async () => {
    const user = userEvent.setup();
    const { last } = open(reading());
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    await user.click(within(palette).getByRole("button", { name: "Mail eingegangen" }));
    const dialog = screen.getByRole("dialog", { name: "Auslöser „Bestellantrag“ durch „Mail eingegangen“ ersetzen?" });
    expect(dialog.textContent).toContain("1 Schritt verwendet");
    await user.click(within(dialog).getByRole("button", { name: "Ersetzen" }));
    expect(triggersIn(last())).toEqual([{ id: "mail-received", type: "mail/received@1" }]);

    const card = screen.getByRole("button", { name: "Aktionen für Mail eingegangen" }).closest(".flow-editor-step")!;
    const data = { dataTransfer: { types: [BLOCK_TYPE], getData: (t: string) => (t === BLOCK_TYPE ? "manual@1" : ""), dropEffect: "none" } };
    fireEvent.dragOver(card, data);
    fireEvent.drop(card, data);
    expect(triggersIn(last())).toEqual([{ id: "manual", type: "manual@1" }]);
    // A step block dropped on the card changes nothing.
    fireEvent.drop(card, { dataTransfer: { ...data.dataTransfer, getData: () => "set@1" } });
    expect(triggersIn(last())).toEqual([{ id: "manual", type: "manual@1" }]);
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
  it("sets the condition to start over the trigger's own data, not hidden behind the expert settings", async () => {
    const user = userEvent.setup();
    const { last } = open(inbox(), ALL, ["imap-office"]);
    await menu(user, "Mail eingegangen");
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: /Mail eingegangen/ });
    expect(within(form).queryByText("Dieser Baustein hat keine weiteren Einstellungen im Formular.")).toBeNull();
    expect(within(form).queryByText("Bedingung, Zeitlimit und Fehler")).toBeNull();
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
    expect(screen.getByRole("group", { name: "Nur starten, wenn …" })).toBeTruthy();
  });
});
