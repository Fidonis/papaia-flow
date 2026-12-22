import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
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

  it("enlarges the settings over the canvas and remembers it for the next step", async () => {
    window.localStorage.removeItem("flow.editor.settingsLarge");
    const user = userEvent.setup();
    open();
    await user.click(within(screen.getByRole("region", { name: "Probleme (2)" })).getAllByRole("button", { name: "Zum Feld" })[0]!);
    const stage = () => document.querySelector(".flow-editor-stage");
    expect(stage()?.getAttribute("data-side")).toBe("open");
    await user.click(screen.getByRole("button", { name: "Vergrößern" }));
    expect(stage()?.getAttribute("data-side")).toBe("large");
    // The button keeps the focus and now makes the settings small again.
    expect(screen.getByRole("button", { name: "Verkleinern" })).toBe(document.activeElement);
    expect(window.localStorage.getItem("flow.editor.settingsLarge")).toBe("1");
    await user.keyboard("{Escape}");
    expect(stage()?.getAttribute("data-side")).toBeNull();
    cleanup();
    open();
    await user.click(within(screen.getByRole("region", { name: "Probleme (2)" })).getAllByRole("button", { name: "Zum Feld" })[0]!);
    expect(stage()?.getAttribute("data-side")).toBe("large");
    await user.click(screen.getByRole("button", { name: "Verkleinern" }));
    expect(stage()?.getAttribute("data-side")).toBe("open");
    window.localStorage.removeItem("flow.editor.settingsLarge");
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
  function withConnections(connections: readonly string[], initial: Definition = draft({ to: "a@example.test", subject: "x" })) {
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

  it("asks for no connection when none is shared and the step names none", async () => {
    const user = userEvent.setup();
    withConnections([]);
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(within(screen.getByRole("form", { name: "Einstellungen für Bestätigung" })).queryByRole("combobox", { name: "Verbindung" })).toBeNull();
  });
});
