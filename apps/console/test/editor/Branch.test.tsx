import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { readCondition, writeCondition } from "../../src/editor/branch";
import { Editor } from "../../src/editor/Editor";
import type { BlockChoice, Definition } from "../../src/editor/structure";

afterEach(cleanup);

describe("conditions of a branch", () => {
  it("writes and reads back each comparison", () => {
    for (const [condition, when] of [
      [{ subject: "steps.lead.output.decision", comparison: "eq", value: "approve" }, "${steps.lead.output.decision == 'approve'}"],
      [{ subject: "trigger.data.days", comparison: "gt", value: "3" }, "${trigger.data.days > 3}"],
      [{ subject: "trigger.data.reason", comparison: "contains", value: "Kur's" }, "${trigger.data.reason.contains('Kur\\'s')}"],
      [{ subject: "trigger.data.note", comparison: "empty", value: "" }, "${size(trigger.data.note) == 0}"],
      [{ subject: "trigger.data.note", comparison: "filled", value: "" }, "${size(trigger.data.note) > 0}"],
    ] as const) {
      expect(writeCondition(condition)).toBe(when);
      expect(readCondition(when)).toEqual(condition);
    }
  });

  it("leaves an incomplete condition unwritten and an unknown expression unread", () => {
    expect(writeCondition({ subject: "", comparison: "eq", value: "x" })).toBeNull();
    expect(writeCondition({ subject: "trigger.data.days", comparison: "gt", value: " " })).toBeNull();
    expect(readCondition("${a.b > 1 && a.c < 2}")).toBeNull();
  });
});

const BRANCH: BlockChoice = { type: "switch@1", kind: "step", name: "Verzweigung", group: "control", settings: "step" };
const APPROVAL: BlockChoice = { type: "approval@1", kind: "step", name: "Freigabe", group: "decisions", settings: "step" };
const FORM: BlockChoice = { type: "form@1", kind: "trigger", name: "Formular", group: "triggers" };

function draft(): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "leave", title: "Urlaub" },
    spec: {
      triggers: [{ id: "form", type: "form@1", title: "Antrag" }],
      steps: [
        { id: "lead", type: "approval@1", title: "Leitung", outcomes: ["approve", "reject"] },
        {
          id: "check",
          type: "switch@1",
          title: "Genehmigt?",
          cases: [{ when: "${steps.lead.output.decision == 'approve'}", steps: [{ id: "book", type: "set@1", title: "Buchen" }] }],
          default: [],
        },
      ],
    },
  };
}

describe("settings of a branch in the editor", () => {
  it("names a lane by its condition and edits, adds and removes cases keeping their steps", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Editor lang="de" initial={draft()} blocks={[FORM, APPROVAL, BRANCH]} onChange={onChange} lockedBy={null} />);
    expect(screen.getByText("Entscheidung ist gleich genehmigt")).toBeTruthy();
    expect(screen.getByText("Sonst: weiter")).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Aktionen für Genehmigt?" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const form = screen.getByRole("form", { name: "Einstellungen für Genehmigt?" });
    const first = within(form).getByRole("group", { name: "Fall 1" });
    expect((within(first).getByLabelText("Wenn") as HTMLSelectElement).value).toBe("steps.lead.output.decision");
    expect(within(within(first).getByLabelText("Wenn")).getByRole("option", { name: "Entscheidung: Leitung" })).toBeTruthy();

    await user.click(within(form).getByRole("button", { name: "Fall hinzufügen" }));
    const second = within(form).getByRole("group", { name: "Fall 2" });
    // An incomplete case is not applied.
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    expect(within(second).getByText("Wählen Sie einen Wert und geben Sie an, womit er verglichen wird.")).toBeTruthy();
    await user.selectOptions(within(second).getByLabelText("Wenn"), "steps.lead.output.decision");
    await user.type(within(second).getByLabelText("Wert"), "reject");
    await user.click(within(form).getByRole("checkbox", { name: /Sonst/ }));
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));

    const last = onChange.mock.calls.at(-1)?.[0] as Definition;
    const step = (last.spec as { steps: Record<string, unknown>[] }).steps[1]!;
    expect(step.cases).toEqual([
      { when: "${steps.lead.output.decision == 'approve'}", steps: [{ id: "book", type: "set@1", title: "Buchen" }] },
      { when: "${steps.lead.output.decision == 'reject'}", steps: [] },
    ]);
    expect(step.default).toBeUndefined();
  });
});

describe("the name of an approval step", () => {
  it("says the deciding person reads it as the task", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={draft()} blocks={[FORM, APPROVAL, BRANCH]} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Leitung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const name = screen.getByRole("textbox", { name: "Bezeichnung" });
    const hint = document.getElementById(name.getAttribute("aria-describedby") ?? "");
    expect(hint?.textContent).toMatch(/^Diesen Namen liest die entscheidende Person als Aufgabe\./);
  });
});
