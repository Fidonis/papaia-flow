// The escalation of an approval as stages instead of JSON (round 2, no. 7).
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stagesOf, stagesText } from "../../src/editor/EscalationFields";
import { fieldsOf } from "../../src/editor/form";
import { StepForm } from "../../src/editor/StepForm";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import type { BlockChoice } from "../../src/editor/structure";
import catalogue from "../fixtures/catalogue.json";

const { blocks: BLOCKS } = choicesOf(readCatalogue(catalogue), "de");
const block = (type: string): BlockChoice => {
  const found = BLOCKS.find((b) => b.type === type);
  if (found === undefined) {
    throw new Error(`no block ${type}`);
  }
  return found;
};

afterEach(cleanup);

describe("escalation stages", () => {
  it("reads the stages it can show and writes the same JSON back", () => {
    const stored = [
      { after: "2d", remind: "assignees" },
      { after: "3bd", add: { groups: ["teamleitung"] } },
      { after: "5d", then: "reject" },
    ];
    const stages = stagesOf(JSON.stringify(stored));
    expect(stages?.map((s) => [s.amount, s.unit, s.action])).toEqual([
      ["2", "d", "remind"],
      ["3", "bd", "add"],
      ["5", "d", "reject"],
    ]);
    expect(JSON.parse(stagesText(stages ?? []))).toEqual(stored);
    expect(stagesOf("")).toEqual([]);
  });

  it("leaves a value of another form to the JSON field", () => {
    expect(stagesOf('[{"after": "2d", "remind": "assignees", "then": "cancel"}]')).toBeNull();
    expect(stagesOf('[{"after": "2d", "add": {"expression": "${x}"}}]')).toBeNull();
    expect(stagesOf('[{"after": "30s", "remind": "assignees"}]')).toBeNull();
    expect(stagesOf("kein JSON")).toBeNull();
  });
});

describe("escalation in the approval form", () => {
  it("adds a stage in plain fields and stores the JSON of the definition", async () => {
    const user = userEvent.setup();
    const onApply = vi.fn();
    const all = fieldsOf(block("approval@1").schema, "de");
    const escalation = all.find((f) => f.name === "escalation");
    expect(all.map((f) => f.name)).toContain("escalation");
    if (escalation === undefined) {
      return;
    }
    const fields = all.filter((f) => ["assignees", "outcomes", "escalation"].includes(f.name));
    render(
      <StepForm lang="de" step="Freigabe" title="" fields={fields} values={{ assignees: { roles: ["flow-reviewer"] }, outcomes: ["approve", "reject"] }} problems={[]} focus={null} onApply={onApply} onCancel={vi.fn()} />,
    );
    const group = screen.getByRole("group", { name: escalation.label });
    await user.click(within(group).getByRole("button", { name: "Stufe hinzufügen" }));
    await user.selectOptions(within(group).getByRole("combobox", { name: "Dann" }), "jemanden hinzunehmen");
    await user.type(within(group).getByRole("textbox", { name: "Wen" }), "teamleitung");
    await user.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(onApply).toHaveBeenCalledWith("", expect.objectContaining({ escalation: [{ after: "1d", add: { persons: ["teamleitung"] } }] }), "");
  });
});
