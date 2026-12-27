import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { classes } from "@papaia/kit";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { Editor } from "../../src/editor/Editor";
import type { Definition } from "../../src/editor/structure";
import { ENTRIES } from "./catalog.fixtures";

afterEach(cleanup);

function draft(input: Record<string, unknown> = { to: "${steps.gone.output.mail}" }): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "notice" },
    spec: {
      triggers: [{ id: "form", type: "form@1" }],
      steps: [{ id: "mail-send", type: "mail/send@1", title: "Bestätigung", input }],
    },
  };
}

function open(initial: Definition = draft()) {
  const { blocks, hidden } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={blocks} hidden={hidden} onChange={onChange} lockedBy={null} />);
  return { onChange };
}

describe("configuration by form", () => {
  it("shows an invalid configuration in plain words at the step and in the problem list", () => {
    open();
    const list = screen.getByRole("region", { name: "Probleme (2)" });
    const texts = within(list).getAllByRole("listitem").map((a) => a.textContent ?? "");
    expect(texts).toEqual([
      expect.stringContaining("Im Schritt „Bestätigung“ fehlt „Betreff“. Einreichen ist gesperrt."),
      expect.stringContaining("Der Schritt „Bestätigung“ verwendet einen Wert („steps.gone.output.mail“), den es im Ablauf nicht mehr gibt. Einreichen ist gesperrt."),
    ]);
    for (const message of texts) {
      expect(message).not.toMatch(/FLOW-|required|missing/i);
    }
    expect(screen.getByText("2 Probleme")).toBeTruthy();
  });

  it("fixes the step through its form and clears the messages", async () => {
    const user = userEvent.setup();
    const { onChange } = open();
    await user.click(within(screen.getByRole("region", { name: "Probleme (2)" })).getAllByRole("button", { name: "Zum Feld" })[0]!);
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    const subject = within(form).getByRole("textbox", { name: "Betreff" });
    expect(subject).toBe(document.activeElement);
    expect(subject.getAttribute("aria-invalid")).toBe("true");
    expect(within(form).getByText("Kurzer Betreff der Nachricht.")).toBeTruthy();
    await user.type(subject, "Ihr Antrag");
    const to = within(form).getByRole("textbox", { name: "Empfänger" });
    await user.clear(to);
    await user.type(to, "team@example.test");
    await user.selectOptions(within(form).getByRole("combobox", { name: "Wichtigkeit" }), "hoch");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as { spec: { steps: { input: unknown }[] } };
    expect(saved.spec.steps[0]?.input).toEqual({ to: "team@example.test", subject: "Ihr Antrag", priority: "high" });
    expect(screen.queryByRole("region", { name: /Probleme/ })).toBeNull();
    await user.keyboard("{Control>}z{/Control}");
    expect(screen.getByRole("region", { name: "Probleme (2)" })).toBeTruthy();
  });

  it("opens the focus view: the settings take the window, the palette folds to its rail and keeps its choice", async () => {
    window.localStorage.removeItem("flow.editor.palette");
    const user = userEvent.setup();
    open();
    const body = () => document.querySelector(".flow-editor-body");
    const stage = () => document.querySelector(".flow-editor-stage");
    expect(body()?.getAttribute("data-palette")).toBe("open");
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(stage()?.getAttribute("data-side")).toBe("focus");
    expect(body()?.getAttribute("data-palette")).toBe("closed");
    // No switch for the size any more: the focus view is the size.
    expect(screen.queryByRole("button", { name: /Vergrößern|Verkleinern/ })).toBeNull();
    // The head names the kind of step and its block; the name is edited in place.
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    expect(within(form).getByText(/^Schritt · /)).toBeTruthy();
    expect((within(form).getByRole("textbox", { name: "Bezeichnung" }) as HTMLInputElement).value).toBe("Bestätigung");
    // The palette lies over the context column on demand, without changing the folding chosen.
    await user.click(screen.getByRole("button", { name: "Bausteine zeigen" }));
    expect(document.querySelector(".flow-editor-palette-over")).not.toBeNull();
    expect(window.localStorage.getItem("flow.editor.palette")).toBeNull();
    await user.keyboard("{Escape}");
    expect(document.querySelector(".flow-editor-palette-over")).toBeNull();
    await user.keyboard("{Escape}");
    expect(stage()?.getAttribute("data-side")).toBeNull();
    expect(body()?.getAttribute("data-palette")).toBe("open");
    // Escape gives the focus back to the step's card.
    await vi.waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: "Aktionen für Bestätigung" })));
  });

  it("walks to the step before and after, and asks before it leaves changes", async () => {
    const user = userEvent.setup();
    const { onChange } = open();
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    let form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    expect((within(form).getByRole("button", { name: "Nächster ›" }) as HTMLButtonElement).disabled).toBe(true);
    // Without changes the walk goes on at once.
    await user.click(within(form).getByRole("button", { name: "‹ Voriger" }));
    expect(screen.getByRole("form", { name: /^Einstellungen für / }).textContent).toContain("Auslöser · ");
    await user.click(screen.getByRole("button", { name: "Nächster ›" }));
    form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    await user.type(within(form).getByRole("textbox", { name: "Betreff" }), "Ihr Antrag");
    // With changes: "Änderungen übernehmen?", "Zurück" first.
    await user.click(within(form).getByRole("button", { name: "‹ Voriger" }));
    let dialog = screen.getByRole("dialog", { name: "Änderungen übernehmen?" });
    expect(within(dialog).getByRole("button", { name: "Zurück" })).toBe(document.activeElement);
    await user.click(within(dialog).getByRole("button", { name: "Zurück" }));
    expect((within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).getByRole("textbox", { name: "Betreff" }) as HTMLInputElement).value).toBe("Ihr Antrag");
    expect(onChange).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    dialog = screen.getByRole("dialog", { name: "Änderungen übernehmen?" });
    await user.click(within(dialog).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as { spec: { steps: { input: Record<string, unknown> }[] } };
    expect(saved.spec.steps[0]?.input.subject).toBe("Ihr Antrag");
    expect(document.querySelector(".flow-editor-stage")?.getAttribute("data-side")).toBeNull();
    // "Verwerfen" leaves without a change.
    onChange.mockClear();
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    await user.type(within(form).getByRole("textbox", { name: "Betreff" }), " neu");
    await user.click(within(form).getByRole("button", { name: "‹ Voriger" }));
    await user.click(within(screen.getByRole("dialog", { name: "Änderungen übernehmen?" })).getByRole("button", { name: "Verwerfen" }));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("form", { name: /^Einstellungen für / }).textContent).toContain("Auslöser · ");
  });

  it("shows a finding that does not block as a hint, in amber, never as a problem", () => {
    const form = { id: "form", type: "form@1", input_schema: { type: "object", properties: { mail: { type: "string", title: "E-Mail" } } } };
    const initial = draft({ to: "${trigger.data.number}", subject: "Hallo" });
    (initial.spec as { triggers: unknown[] }).triggers = [form];
    open(initial);
    const list = screen.getByRole("region", { name: "Hinweise (1)" });
    expect(list.getAttribute("data-tone")).toBe("hint");
    expect(list.querySelector(".flow-editor-hint")).not.toBeNull();
    expect(list.querySelector(`.${classes.error.split(" ")[0]}`)).toBeNull();
    expect(screen.getByText("1 Hinweis").closest("[data-tone]")?.getAttribute("data-tone")).toBe("warning");
    expect(screen.queryByText(/\d Problem/)).toBeNull();
  });

  it("names an unknown read of the trigger at its field by the field, never by its key", async () => {
    const user = userEvent.setup();
    const form = { id: "form", type: "form@1", input_schema: { type: "object", properties: { mail: { type: "string", title: "E-Mail" } } } };
    const initial = draft({ to: "${trigger.data.number}", subject: "Hallo" });
    (initial.spec as { triggers: unknown[] }).triggers = [form];
    open(initial);
    await user.click(within(screen.getByRole("region", { name: "Hinweise (1)" })).getByRole("button", { name: "Zum Feld" }));
    const settings = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    expect(settings.textContent).toContain("liest im Feld „Empfänger“ einen Wert, den der Auslöser nicht liefert");
    expect(settings.textContent).not.toContain("number aus dem Auslöser");
  });

  it("goes to another field of the open step without losing what was typed", async () => {
    const user = userEvent.setup();
    open();
    const zum = () => within(screen.getByRole("region", { name: /^Probleme/ })).getAllByRole("button", { name: "Zum Feld" });
    await user.click(zum()[0]!);
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    await user.type(within(form).getByRole("textbox", { name: "Betreff" }), "Ihr Antrag");
    await user.click(zum()[1]!);
    expect(screen.queryByRole("dialog", { name: "Änderungen übernehmen?" })).toBeNull();
    const again = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    expect((within(again).getByRole("textbox", { name: "Betreff" }) as HTMLInputElement).value).toBe("Ihr Antrag");
    await vi.waitFor(() => expect(document.activeElement).toBe(within(again).getByRole("textbox", { name: "Empfänger" })));
  });

  it("asks before a finding of another step leaves changes", async () => {
    const user = userEvent.setup();
    const initial = draft({ to: "a@example.test" });
    const spec = initial.spec as { steps: unknown[] };
    spec.steps = [...spec.steps, { id: "mail-two", type: "mail/send@1", title: "Erinnerung", input: { to: "b@example.test" } }];
    open(initial);
    const zum = () => within(screen.getByRole("region", { name: /^Probleme/ })).getAllByRole("button", { name: "Zum Feld" });
    await user.click(zum()[0]!);
    await user.type(within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).getByRole("textbox", { name: "Betreff" }), "Ihr Antrag");
    await user.click(zum()[1]!);
    const dialog = screen.getByRole("dialog", { name: "Änderungen übernehmen?" });
    await user.click(within(dialog).getByRole("button", { name: "Verwerfen" }));
    expect(screen.getByRole("form", { name: "Einstellungen für Erinnerung" })).toBeTruthy();
  });

  it("names every button of the toolbar and the focus view by the text it shows", async () => {
    const user = userEvent.setup();
    open();
    expect(screen.getByRole("button", { name: "Weitere Einstellungen" }).getAttribute("aria-expanded")).toBe("false");
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const buttons = [
      ...document.querySelectorAll<HTMLButtonElement>(".flow-editor-toolbar button"),
      ...screen.getByRole("form", { name: "Einstellungen für Bestätigung" }).querySelectorAll<HTMLButtonElement>("button"),
    ];
    expect(buttons.length).toBeGreaterThan(5);
    const mismatched = buttons
      .map((b) => ({ shown: (b.textContent ?? "").replace(/\s+/g, " ").trim(), label: b.getAttribute("aria-label") }))
      .filter(({ shown, label }) => shown !== "" && label !== null && !label.includes(shown));
    expect(mismatched).toEqual([]);
  });

  it("asks before undo on the canvas leaves changes, and keeps the field's own undo", async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const subject = within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).getByRole("textbox", { name: "Betreff" });
    await user.type(subject, "Ihr Antrag");
    // Inside the field the key is the field's own: no question.
    fireEvent.keyDown(subject, { key: "z", ctrlKey: true });
    expect(screen.queryByRole("dialog", { name: "Änderungen übernehmen?" })).toBeNull();
    // On the canvas it undoes the workflow: the form asks first.
    fireEvent.keyDown(screen.getByRole("button", { name: "Aktionen für Bestätigung" }), { key: "z", ctrlKey: true });
    expect(screen.getByRole("dialog", { name: "Änderungen übernehmen?" })).toBeTruthy();
  });

  it("asks when Escape leaves changes", async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const subject = within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).getByRole("textbox", { name: "Betreff" });
    await user.type(subject, "Ihr Antrag");
    // The key is taken, so the browser does not cancel the question it opens.
    expect(fireEvent.keyDown(subject, { key: "Escape" })).toBe(false);
    expect(screen.getByRole("dialog", { name: "Änderungen übernehmen?" })).toBeTruthy();
  });

  it("opens the form from the menu of a step", async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "Bezeichnung" })).toBe(document.activeElement);
  });

  it("announces the problem count once in a polite status, not every problem as an alert", () => {
    open(draft({ to: "${steps.gone.output.mail} ${steps.gone.output.mail}" }));
    expect(screen.queryAllByRole("alert")).toEqual([]);
    const list = screen.getByRole("region", { name: "Probleme (3)" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
    const live = [...document.querySelectorAll('[aria-live="polite"]')].filter((s) => s.textContent === "Probleme (3)");
    expect(live).toHaveLength(1);
  });

  it("keeps stored values the form cannot show and their type", async () => {
    const user = userEvent.setup();
    const input = { to: "team@example.test", subject: 42, urgent: "${trigger.urgent}", copies: "${trigger.copies}" };
    const { onChange } = open(draft(input));
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    for (const name of ["Dringend", "Kopien"]) {
      const field = within(form).getByRole("textbox", { name }) as HTMLInputElement;
      expect(field.readOnly).toBe(true);
      expect(field.getAttribute("aria-describedby") ?? "").not.toBe("");
    }
    expect((within(form).getByRole("textbox", { name: "Kopien" }) as HTMLInputElement).value).toBe("${trigger.copies}");
    // A number taken whole with the value picker stays a picked value; only
    // the reference in a yes/no field is kept as it is.
    expect(within(form).getAllByText("Dieser Wert lässt sich hier nicht bearbeiten und bleibt unverändert.")).toHaveLength(1);
    expect(within(form).getByRole("button", { name: "Eigene Zahl für „Kopien“ eingeben" })).toBeTruthy();
    expect((within(form).getByRole("textbox", { name: "Betreff" }) as HTMLInputElement).value).toBe("42");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as { spec: { steps: { input: unknown }[] } } | undefined;
    expect(saved === undefined ? input : saved.spec.steps[0]?.input).toEqual(input);

    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const again = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    await user.clear(within(again).getByRole("textbox", { name: "Empfänger" }));
    await user.type(within(again).getByRole("textbox", { name: "Empfänger" }), "office@example.test");
    await user.click(within(again).getByRole("button", { name: "Übernehmen" }));
    const changed = onChange.mock.calls.at(-1)?.[0] as { spec: { steps: { input: unknown }[] } };
    expect(changed.spec.steps[0]?.input).toEqual({ ...input, to: "office@example.test" });
  });
});

describe("connection of a step (FLO-12-A1)", () => {
  function withConnections(connections: readonly (string | { name: string; provider: string })[], initial: Definition = draft({ to: "a@example.test", subject: "x" })) {
    const { blocks, hidden } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");
    const onChange = vi.fn<(definition: Definition) => void>();
    render(<Editor lang="de" initial={initial} blocks={blocks} hidden={hidden} onChange={onChange} lockedBy={null} connections={connections} />);
    return { onChange };
  }

  it("offers the connections shared for the folder and writes the chosen one to the step", async () => {
    const user = userEvent.setup();
    const { onChange } = withConnections(["crm-read", "mail-out"]);
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Bestätigung" });
    const choice = within(form).getByRole("combobox", { name: "Verbindung" });
    expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual(["Keine Verbindung", "crm-read", "mail-out"]);
    await user.selectOptions(choice, "mail-out");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as { spec: { steps: { connection?: string }[] } };
    expect(saved.spec.steps[0]?.connection).toBe("mail-out");
  });

  it("offers only the connections of the step's provider, and none for a built-in step", async () => {
    const user = userEvent.setup();
    const initial = draft({ to: "a@example.test", subject: "x" });
    const spec = initial.spec as { steps: Record<string, unknown>[] };
    spec.steps.push({ id: "pause", type: "wait@1", title: "Pause", duration: "PT1H" });
    withConnections(
      [
        { name: "mail-out", provider: "mail" },
        { name: "e2e-hook-hmac", provider: "webhook" },
      ],
      initial,
    );
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const choice = within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).getByRole("combobox", { name: "Verbindung" });
    expect(within(choice).getAllByRole("option").map((o) => o.textContent)).toEqual(["Keine Verbindung", "mail-out"]);
    // The one connection of the provider is chosen at once.
    expect((choice as HTMLSelectElement).value).toBe("mail-out");
    await user.click(within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).getByRole("button", { name: "Abbrechen" }));
    await user.click(screen.getByRole("button", { name: "Aktionen für Pause" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const pause = screen.getByRole("form", { name: "Einstellungen für Pause" });
    expect(within(pause).queryByRole("combobox", { name: "Verbindung" })).toBeNull();
    expect(within(pause).queryByText(/Keine Verbindung/)).toBeNull();
  });

  it("asks for no connection when none is shared and the step names none", async () => {
    const user = userEvent.setup();
    withConnections([]);
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).queryByRole("combobox", { name: "Verbindung" })).toBeNull();
  });
});
