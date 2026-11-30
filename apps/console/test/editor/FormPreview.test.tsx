// FLO-10-A1: the preview of a built-in form in the editor is the form page's
// own component with the same fields, switchable to 320 px, and sends nothing.
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { Editor } from "../../src/editor/Editor";
import { formOf, FormPreview } from "../../src/editor/FormPreview";
import type { Definition } from "../../src/editor/structure";
import { FormPage } from "../../src/Forms";
import { ENTRIES } from "./catalog.fixtures";

afterEach(cleanup);

// Five fields of FLO-10-A1: text, number, date, choice, and a required field.
const SCHEMA = {
  type: "object",
  required: ["subject", "amount"],
  additionalProperties: false,
  properties: {
    subject: { type: "string", title: "Betreff", maxLength: 80 },
    amount: { type: "number", title: "Betrag", minimum: 1, maximum: 5000 },
    day: { type: "string", format: "date", title: "Datum" },
    kind: { enum: ["travel", "training"], title: "Art" },
    urgent: { type: "boolean", title: "Eilig" },
  },
};

// The fields as flow-api lists the same form at `GET /api/v1/forms` (forms.fields).
const LISTED = [
  { name: "subject", label: "Betreff", kind: "text", required: true, max_length: 80 },
  { name: "amount", label: "Betrag", kind: "number", required: true, min: 1, max: 5000 },
  { name: "day", label: "Datum", kind: "date", required: false },
  { name: "kind", label: "Art", kind: "choice", required: false, options: ["travel", "training"] },
  { name: "urgent", label: "Eilig", kind: "boolean", required: false },
];

function draft(): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "request", title: "Antrag" },
    spec: {
      triggers: [{ id: "form", type: "form@1", title: "Antrag stellen", input_schema: SCHEMA }],
      steps: [
        { id: "check", type: "approval@1", title: "Prüfen", form: { schema: { type: "object", properties: { note: { type: "string", title: "Notiz" } } } } },
        { id: "mail-send", type: "mail/send@1", title: "Bestätigung", input: { to: "a@example.test", subject: "x" } },
      ],
    },
  };
}

/** What a person sees of a form: per field its label, the kind of control and whether it is required. */
function shape(root: HTMLElement): string[] {
  return Array.from(root.querySelectorAll(".pk-field")).map((field) => {
    const label = field.querySelector("label")?.textContent ?? "";
    const control = field.querySelector("input, select, textarea");
    const kind = control?.tagName === "INPUT" ? (control as HTMLInputElement).type : (control?.tagName.toLowerCase() ?? "");
    return `${label}|${kind}|${control?.hasAttribute("required") ? "required" : ""}|${control?.getAttribute("min") ?? ""}-${control?.getAttribute("max") ?? ""}`;
  });
}

describe("the form preview of the editor", () => {
  it("finds the form of a form trigger and of a form step, and none elsewhere", () => {
    expect(formOf(draft(), "form")).toEqual({ title: "Antrag stellen", description: null, schema: SCHEMA });
    expect(formOf(draft(), "check")?.title).toBe("Prüfen");
    expect(formOf(draft(), "mail-send")).toBeNull();
    expect(formOf(draft(), "gone")).toBeNull();
  });

  it("shows the five fields exactly as the form page does", async () => {
    render(<FormPreview lang="de" form={{ title: "Antrag stellen", description: null, schema: SCHEMA }} />);
    const preview = screen.getByRole("region", { name: "Vorschau" });
    const shown = shape(preview);
    cleanup();
    const fetcher = vi.fn(async () => new Response(JSON.stringify({ forms: [{ workflow: "request", title: "Antrag stellen", fields: LISTED }] }), { status: 200 }));
    render(<FormPage lang="de" name="request" csrf="tok" fetcher={fetcher} />);
    await screen.findByRole("heading", { name: "Antrag stellen" });
    expect(shown).toHaveLength(5);
    expect(shape(document.body)).toEqual(shown);
  });

  it("checks like the page and never sends", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    render(<FormPreview lang="de" form={{ title: "Antrag stellen", description: null, schema: SCHEMA }} />);
    const preview = screen.getByRole("region", { name: "Vorschau" });
    fireEvent.change(within(preview).getByLabelText(/Betrag/), { target: { value: "9000" } });
    fireEvent.click(within(preview).getByRole("button", { name: "Senden" }));
    expect(within(preview).getByText("Bitte füllen Sie „Betreff“ aus.")).toBeTruthy();
    expect(within(preview).getByText("„Betrag“ muss zwischen 1 und 5000 liegen.")).toBeTruthy();
    expect(fetcher).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("switches to the narrowest width of the console", () => {
    render(<FormPreview lang="de" form={{ title: "Antrag stellen", description: null, schema: SCHEMA }} />);
    const toggle = screen.getByRole("button", { name: "Schmal (320 px)" });
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelector(".flow-editor-preview-frame")?.hasAttribute("data-narrow")).toBe(true);
  });

  it("opens beside the settings of a form trigger and a form step only", async () => {
    const user = userEvent.setup();
    const { blocks, hidden } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");
    render(<Editor lang="de" initial={draft()} blocks={blocks} hidden={hidden} onChange={vi.fn()} lockedBy={null} />);
    // A trigger has its settings menu (FLOW-064); a form trigger also has its preview.
    expect(screen.getByRole("button", { name: "Aktionen für Antrag stellen" })).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Vorschau des Formulars „Antrag stellen“" }));
    const preview = screen.getByRole("region", { name: "Vorschau" });
    expect(within(preview).getByRole("heading", { name: "Antrag stellen" })).toBeTruthy();
    expect(shape(preview)).toHaveLength(5);
    await user.click(screen.getByRole("button", { name: "Vorschau des Formulars „Antrag stellen“" }));
    expect(screen.queryByRole("region", { name: "Vorschau" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Aktionen für Prüfen" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(within(screen.getByRole("region", { name: "Vorschau" })).getByLabelText("Notiz")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Abbrechen" }));
    await user.click(screen.getByRole("button", { name: "Aktionen für Bestätigung" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    expect(screen.queryByRole("region", { name: "Vorschau" })).toBeNull();
  });
});
