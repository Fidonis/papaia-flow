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

  const SET: BlockChoice = { type: "set@1", kind: "step", name: "Werte setzen", group: "data", settings: "step" };
  const FORM: BlockChoice = { type: "form@1", kind: "trigger", name: "Formular", group: "triggers" };

  it("sets a condition, a time limit and attempts on a step and offers none on a trigger", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const initial: Definition = {
      apiVersion: "flow.papaia/v1beta1",
      kind: "Workflow",
      metadata: { name: "x", title: "X" },
      spec: { triggers: [{ id: "form", type: "form@1", title: "Antrag" }], steps: [{ id: "book", type: "set@1", title: "Buchen" }] },
    };
    render(<Editor lang="de" initial={initial} blocks={[FORM, SET]} onChange={onChange} lockedBy={null} />);

    await user.click(screen.getByRole("button", { name: "Aktionen für Antrag" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(screen.queryByText("Experteneinstellungen")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Abbrechen" }));

    await user.click(screen.getByRole("button", { name: "Aktionen für Buchen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Buchen" });
    await user.click(within(form).getByText("Experteneinstellungen"));
    await user.selectOptions(within(form).getByLabelText("Wann läuft dieser Schritt?"), "text");
    await user.type(within(form).getByLabelText("Bedingung als Text"), "${{size(trigger.data.days) > 0}");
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
      type: "set@1",
      title: "Buchen",
      when: "${size(trigger.data.days) > 0}",
      timeout: "30m",
      on_error: "continue",
      retry: { max_attempts: 3, backoff: "exponential" },
    });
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
    await user.click(within(form).getByText("Experteneinstellungen"));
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
