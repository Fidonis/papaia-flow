// The start-field list of a person's trigger (spec E Q1): fields are added,
// named, typed, ordered and removed without the source view.
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StartFields, type StartFieldsChange } from "../../src/editor/StartFields";

afterEach(cleanup);

const SCHEMA = {
  type: "object",
  required: ["order"],
  properties: {
    order: { type: "string", title: "Bestellnummer" },
    amount: { type: "number", title: "Betrag" },
    address: { type: "object", properties: { city: { type: "string" } } },
  },
};

function last(spy: ReturnType<typeof vi.fn>): StartFieldsChange {
  return spy.mock.calls.at(-1)?.[0] as StartFieldsChange;
}

describe("the start fields of a trigger", () => {
  it("shows the stored fields and does not call back on mount", () => {
    const onChange = vi.fn();
    render(<StartFields lang="de" id="t" schema={SCHEMA} onChange={onChange} />);
    expect(screen.getByRole("group", { name: "Feld 1: Bestellnummer" })).toBeTruthy();
    expect(screen.getByRole("group", { name: "Feld 2: Betrag" })).toBeTruthy();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("adds a field whose key follows its label", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<StartFields lang="de" id="t" schema={undefined} onChange={onChange} />);
    expect(screen.getByText("Noch keine Startfelder: Der Ablauf startet ohne Angaben.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Feld hinzufügen" }));
    expect(last(onChange).valid).toBe(false);
    const group = screen.getByRole("group", { name: "Feld 1: feld" });
    await user.type(within(group).getByLabelText("Bezeichnung"), "Größe");
    expect((within(screen.getByRole("group", { name: "Feld 1: Größe" })).getByLabelText("Name in den Daten") as HTMLInputElement).value).toBe("groesse");
    expect(last(onChange)).toStrictEqual({ schema: { type: "object", properties: { groesse: { type: "string", title: "Größe" } } }, valid: true });
  });

  it("sets the kind, required and the example", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<StartFields lang="de" id="t" schema={SCHEMA} onChange={onChange} />);
    const group = screen.getByRole("group", { name: "Feld 2: Betrag" });
    await user.selectOptions(within(group).getByLabelText("Art"), "integer");
    await user.click(within(group).getByLabelText("Pflichtangabe"));
    await user.type(within(group).getByLabelText("Beispielwert"), "12");
    const schema = last(onChange).schema as { properties: Record<string, unknown>; required: string[] };
    expect(schema.properties.amount).toStrictEqual({ type: "integer", title: "Betrag", examples: [12] });
    expect(schema.required).toStrictEqual(["order", "amount"]);
  });

  it("moves and removes fields", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<StartFields lang="de" id="t" schema={SCHEMA} onChange={onChange} />);
    await user.click(within(screen.getByRole("group", { name: "Feld 2: Betrag" })).getByRole("button", { name: "Nach oben" }));
    expect(Object.keys((last(onChange).schema as { properties: object }).properties)).toStrictEqual(["amount", "order", "address"]);
    await user.click(within(screen.getByRole("group", { name: "Feld 2: Bestellnummer" })).getByRole("button", { name: "Entfernen" }));
    const schema = last(onChange).schema as { properties: object; required?: unknown };
    expect(Object.keys(schema.properties)).toStrictEqual(["amount", "address"]);
    expect(schema.required).toBeUndefined();
  });

  it("keeps a field it cannot show untouched and read-only", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<StartFields lang="de" id="t" schema={SCHEMA} onChange={onChange} />);
    const kept = screen.getByRole("group", { name: "Feld 3: address" });
    expect(within(kept).queryByRole("textbox")).toBeNull();
    expect(within(kept).getByText(/Quelltextansicht/)).toBeTruthy();
    await user.type(within(screen.getByRole("group", { name: "Feld 1: Bestellnummer" })).getByLabelText("Hilfetext"), "x");
    expect((last(onChange).schema as { properties: Record<string, unknown> }).properties.address).toStrictEqual(SCHEMA.properties.address);
  });

  it("reports a problem and shows it at the field once checked", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const { rerender } = render(<StartFields lang="de" id="t" schema={SCHEMA} onChange={onChange} />);
    const group = screen.getByRole("group", { name: "Feld 2: Betrag" });
    await user.clear(within(group).getByLabelText("Name in den Daten"));
    await user.type(within(group).getByLabelText("Name in den Daten"), "order");
    expect(last(onChange).valid).toBe(false);
    rerender(<StartFields lang="de" id="t" schema={SCHEMA} checked onChange={onChange} />);
    const key = within(group).getByLabelText("Name in den Daten");
    expect(key.getAttribute("aria-invalid")).toBe("true");
    expect(within(group).getByText("Diesen Namen hat schon ein anderes Feld.")).toBeTruthy();
    expect(within(group).getByText("Schritte, die den Wert unter „amount“ lesen, finden ihn danach nicht mehr.")).toBeTruthy();
  });
});
