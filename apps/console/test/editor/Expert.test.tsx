import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { expertDraft, expertValue } from "../../src/editor/ExpertFields";
import type { BlockChoice, Definition } from "../../src/editor/structure";

afterEach(cleanup);

describe("expert settings of a step", () => {
  it("reads and writes them back unchanged", () => {
    const step = {
      description: "Bucht den Urlaub",
      when: "${trigger.data.days > 3}",
      timeout: "2h",
      on_error: "continue",
      retry: { max_attempts: 3, backoff: "exponential", initial: "10s", max_interval: "5m" },
      idempotency_key: "${trigger.data.id}",
    };
    expect(expertValue(expertDraft(step))).toEqual(step);
    expect(expertValue(expertDraft({}))).toEqual({});
  });

  const BOOK: BlockChoice = { type: "acme/book@1", kind: "step", name: "Buchen", group: "actions", settings: "step" };
  const FORM: BlockChoice = { type: "form@1", kind: "trigger", name: "Formular", group: "triggers" };

  it("sets a condition, a time limit and attempts on a step and offers none on a trigger", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const initial: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "x", title: "X" },
      spec: { triggers: [{ id: "form", type: "form@1", title: "Antrag" }], steps: [{ id: "book", type: "acme/book@1", title: "Buchen" }] },
    };
    render(<Editor lang="de" initial={initial} blocks={[FORM, BOOK]} onChange={onChange} lockedBy={null} />);

    await user.click(screen.getByRole("button", { name: "Aktionen für Antrag" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    // A trigger has no failure settings; nothing is hidden behind an expert switch.
    expect(screen.queryByRole("button", { name: "Wenn etwas schiefgeht" })).toBeNull();
    expect(screen.queryByText(/Experteneinstellungen|Bedingung, Zeitlimit und Fehler/)).toBeNull();
    await user.click(screen.getByRole("button", { name: "Abbrechen" }));

    await user.click(screen.getByRole("button", { name: "Aktionen für Buchen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Buchen" });
    // The condition is a closed row at the end of the inputs; the failure settings say in one line what holds.
    expect(within(form).getByText("Ablauf hält an · ein Versuch · kein eigenes Zeitlimit")).toBeTruthy();
    await user.click(within(form).getByRole("button", { name: "Nur ausführen, wenn …" }));
    await user.selectOptions(within(form).getByLabelText("Wann läuft dieser Schritt?"), "text");
    await user.type(within(form).getByLabelText("Bedingung als Text"), "${{size(trigger.data.days) > 0}");
    const failure = within(form).getByRole("button", { name: "Wenn etwas schiefgeht" });
    expect(failure.getAttribute("aria-expanded")).toBe("false");
    await user.click(failure);
    await user.type(within(form).getByLabelText("Zeitlimit"), "0");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(within(form).getByText("Geben Sie eine ganze Zahl größer als 0 an.")).toBeTruthy();
    await user.clear(within(form).getByLabelText("Zeitlimit"));
    await user.type(within(form).getByLabelText("Zeitlimit"), "30");
    await user.selectOptions(within(form).getByLabelText("Wenn der Schritt scheitert"), "continue");
    await user.type(within(form).getByLabelText("Versuche insgesamt"), "3");
    await user.selectOptions(within(form).getByLabelText("Abstand zwischen den Versuchen"), "exponential");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));

    const last = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect((last.spec as { steps: unknown[] }).steps[0]).toEqual({
      id: "book",
      type: "acme/book@1",
      title: "Buchen",
      when: "${size(trigger.data.days) > 0}",
      timeout: "30m",
      on_error: "continue",
      retry: { max_attempts: 3, backoff: "exponential" },
    });
  });
});

describe("stored settings of a step in the focus view (ADR 0213)", () => {
  const SET: BlockChoice = { type: "set@1", kind: "step", name: "Werte setzen", group: "data", settings: "step" };
  const SWITCH: BlockChoice = { type: "switch@1", kind: "step", name: "Verzweigung", group: "decisions", settings: "step" };
  const stored = {
    description: "Bucht den Urlaub",
    when: "${trigger.data.days > 3}",
    timeout: "2h",
    on_error: "continue",
    retry: { max_attempts: 3, backoff: "exponential", initial: "10s", max_interval: "5m" },
    idempotency_key: "${trigger.data.id}",
  };

  function open(steps: Record<string, unknown>[], blocks: BlockChoice[] = [SET, SWITCH]) {
    const onChange = vi.fn();
    const initial: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "x", title: "X" },
      spec: { triggers: [{ id: "form", type: "form@1", title: "Antrag" }], steps },
    };
    render(<Editor lang="de" initial={initial} blocks={blocks} onChange={onChange} lockedBy={null} />);
    return onChange;
  }

  it("keeps the description, the condition, the attempts and the key when only the name changes", async () => {
    const user = userEvent.setup();
    const onChange = open([{ id: "book", type: "set@1", title: "Buchen", ...stored }]);
    await user.click(screen.getByRole("button", { name: "Aktionen für Buchen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Buchen" });
    // Stored values are shown, never hidden: the description, the condition and the failure settings.
    expect((within(form).getByLabelText("Beschreibung") as HTMLTextAreaElement).value).toBe("Bucht den Urlaub");
    expect(within(form).getByRole("button", { name: "Wenn etwas schiefgeht" }).getAttribute("aria-expanded")).toBe("true");
    // A value step is worked out by the planner: what is stored stays, with a note that it has no effect.
    expect(within(form).getAllByText("Diese Angabe wirkt bei diesem Baustein nicht; sie bleibt gespeichert.").length).toBeGreaterThanOrEqual(3);
    const name = within(form).getByRole("textbox", { name: "Bezeichnung" });
    await user.type(name, " jetzt");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const last = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect((last.spec as { steps: unknown[] }).steps[0]).toEqual({ id: "book", type: "set@1", title: "Buchen jetzt", ...stored });
  });

  it("offers no condition on a branch, unless one is stored", async () => {
    const user = userEvent.setup();
    open([{ id: "pick", type: "switch@1", title: "Wählen", cases: [{ when: "${trigger.data.days > 3}", steps: [] }] }]);
    await user.click(screen.getByRole("button", { name: "Aktionen für Wählen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Wählen" });
    expect(within(form).queryByRole("button", { name: "Nur ausführen, wenn …" })).toBeNull();
    expect(within(form).queryByRole("button", { name: "Wenn etwas schiefgeht" })).toBeNull();
    cleanup();
    open([{ id: "pick", type: "switch@1", title: "Wählen", when: "${trigger.data.days > 1}", cases: [{ when: "${trigger.data.days > 3}", steps: [] }] }]);
    await user.click(screen.getByRole("button", { name: "Aktionen für Wählen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(within(screen.getByRole("form", { name: "Einstellungen für Wählen" })).getByRole("group", { name: "Nur ausführen, wenn …" })).toBeTruthy();
  });
});

describe("a nested setting written as JSON", () => {
  const LLM: BlockChoice = {
    type: "llm@1",
    kind: "step",
    name: "Sprachmodell",
    group: "data",
    settings: "step",
    schema: {
      type: "object",
      properties: {
        model: { type: "string", "x-title": { de: "Modell", en: "Model" } },
        output_schema: { type: "object", "x-widget": "json", "x-title": { de: "Form der Antwort", en: "Shape of the answer" } },
      },
      required: ["model"],
    },
  };

  it("refuses text that is not JSON and writes the parsed value", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const initial: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "x", title: "X" },
      spec: { triggers: [{ id: "form", type: "form@1", title: "Antrag" }], steps: [{ id: "ask", type: "llm@1", title: "Fragen", model: "m" }] },
    };
    render(<Editor lang="de" initial={initial} blocks={[LLM]} onChange={onChange} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Fragen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Fragen" });
    const field = within(form).getByLabelText("Form der Antwort");
    await user.click(field);
    await user.paste('{"type": "object"');
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(within(form).getByText(/kein gültiges JSON/)).toBeTruthy();
    await user.click(field);
    await user.keyboard("{End}");
    await user.paste("}");
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const last = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect((last.spec as { steps: Record<string, unknown>[] }).steps[0]?.output_schema).toEqual({ type: "object" });
  });
});

describe("a person's run that takes too long (FLOW-IDENTITY-SECTION-TOO-LONG)", () => {
  const SET: BlockChoice = { type: "set@1", kind: "step", name: "Werte setzen", group: "data", settings: "step" };
  const initial: Definition = {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "x", title: "X" },
    spec: {
      run_as: { mode: "caller" },
      triggers: [{ id: "start", type: "manual@1", title: "Start" }],
      steps: ["a", "b", "c"].map((id) => ({ id, type: "set@1", title: id })),
    },
  };

  it("is named only once a save was refused for it, then as a problem in plain words", () => {
    const { rerender } = render(<Editor lang="de" initial={initial} blocks={[SET]} onChange={vi.fn()} lockedBy={null} />);
    expect(screen.queryByRole("region", { name: /Hinweise|Probleme/ })).toBeNull();
    rerender(<Editor lang="de" initial={initial} blocks={[SET]} onChange={vi.fn()} lockedBy={null} refusedCodes={["FLOW-IDENTITY-SECTION-TOO-LONG"]} />);
    const list = screen.getByRole("region", { name: "Probleme (1)" });
    expect(list.textContent).toContain("höchstens 10 Minuten");
    expect(list.textContent).toContain("Weitere Einstellungen › Identität");
  });
});

describe("durations in milliseconds", () => {
  it("keep their unit through the form", () => {
    const step = { timeout: "500ms", retry: { max_attempts: 3, initial: "250ms" } };
    expect(expertValue(expertDraft(step))).toEqual(step);
    expect(expertDraft(step).timeout).toEqual({ amount: "500", unit: "ms" });
  });
});
