import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { Editor } from "../../src/editor/Editor";
import type { BlockChoice, Definition } from "../../src/editor/structure";

afterEach(cleanup);

const SUBFLOW: BlockChoice = {
  type: "subflow@1",
  kind: "step",
  name: "Unterablauf",
  group: "control",
  settings: "step",
  schema: {
    type: "object",
    properties: {
      workflow: { type: "string", "x-title": { de: "Ablauf", en: "Workflow" } },
      channel: { type: "string", "x-title": { de: "Freigabekanal", en: "Release channel" } },
    },
    required: ["workflow", "channel"],
  },
};
const LLM: BlockChoice = { type: "llm@1", kind: "step", name: "Sprachmodell", group: "data", platform: true };
const FORM: BlockChoice = { type: "form@1", kind: "trigger", name: "Formular", group: "triggers" };

function draft(): Definition {
  return {
    apiVersion: "flow.papaia/v1beta1",
    kind: "Workflow",
    metadata: { name: "leave-request", title: "Urlaubsantrag" },
    spec: {
      triggers: [{ id: "form", type: "form@1", title: "Antrag" }],
      steps: [
        { id: "letter", type: "llm@1", title: "Bescheid formulieren" },
        { id: "overview", type: "subflow@1", title: "Übersicht", workflow: "weekly-overview", channel: "stable" },
      ],
    },
  };
}

const WORKFLOWS = [
  { workflow: "leave-request", title: "Urlaubsantrag" },
  { workflow: "weekly-overview", title: "Wochenübersicht" },
  { workflow: "invoice-check", title: "Rechnungsprüfung" },
];

function card(name: string): HTMLElement {
  const found = [...document.querySelectorAll<HTMLElement>(".flow-editor-step")].find((c) => c.querySelector(".flow-editor-step-name")?.textContent === name);
  if (found === undefined) {
    throw new Error(`no step ${name}`);
  }
  return found;
}

describe("a workflow calls another one (ADR 0064)", () => {
  it("names the workflow a subflow step runs on its card and opens it from its menu", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={draft()} blocks={[FORM, LLM, SUBFLOW]} onChange={vi.fn()} lockedBy={null} workflows={WORKFLOWS} />);
    expect(within(card("Übersicht")).getByText("Ruft „Wochenübersicht“ auf")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Aktionen für Übersicht" }));
    const open = screen.getByRole("menuitem", { name: "„Wochenübersicht“ öffnen" });
    expect(open.getAttribute("href")).toBe("/workflows/weekly-overview/edit");
  });

  it("offers the workflows of the library, not the workflow itself, and keeps a typed name", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={draft()} blocks={[FORM, LLM, SUBFLOW]} onChange={vi.fn()} lockedBy={null} workflows={WORKFLOWS} />);
    await user.click(screen.getByRole("button", { name: "Aktionen für Übersicht" }));
    await user.click(screen.getByRole("menuitem", { name: "Einstellungen …" }));
    const field = screen.getByRole("combobox", { name: "Ablauf" }) as HTMLInputElement;
    expect(field.value).toBe("weekly-overview");
    const offered = document.getElementById(field.getAttribute("list") ?? "");
    expect([...(offered?.querySelectorAll("option") ?? [])].map((o) => [o.value, o.textContent])).toEqual([
      ["weekly-overview", "Wochenübersicht"],
      ["invoice-check", "Rechnungsprüfung"],
    ]);
  });

  it("warns on the card when the called workflow is not active", () => {
    const listed = [{ workflow: "weekly-overview", title: "Wochenübersicht", status: "draft" }];
    render(<Editor lang="de" initial={draft()} blocks={[FORM, LLM, SUBFLOW]} onChange={vi.fn()} lockedBy={null} workflows={listed} />);
    expect(card("Übersicht").querySelector(".flow-editor-step-problem")?.textContent).toBe("„Wochenübersicht“ ist nicht aktiv");
    cleanup();
    const active = [{ workflow: "weekly-overview", title: "Wochenübersicht", status: "active" }];
    render(<Editor lang="de" initial={draft()} blocks={[FORM, LLM, SUBFLOW]} onChange={vi.fn()} lockedBy={null} workflows={active} />);
    expect(card("Übersicht").querySelector(".flow-editor-step-problem")).toBeNull();
  });

  it("shows the short name when the library does not know the workflow", () => {
    render(<Editor lang="de" initial={draft()} blocks={[FORM, LLM, SUBFLOW]} onChange={vi.fn()} lockedBy={null} />);
    expect(within(card("Übersicht")).getByText("Ruft „weekly-overview“ auf")).toBeTruthy();
  });
});

describe("blocks of the papaia platform", () => {
  it("marks the suite's apps and the platform's own blocks, not a plain provider or a built-in block", () => {
    const entries = readCatalogue({
      entries: [
        { type: "llm@1", kind: "action", origin: "builtin", group: "action", title: { de: "Sprachmodell", en: "Language model" } },
        { type: "set@1", kind: "action", origin: "builtin", group: "action", title: { de: "Werte setzen", en: "Set values" } },
        { type: "paperless/file_document@1", kind: "action", origin: "link", addon: "Paperless", title: { de: "Dokument ablegen", en: "File a document" } },
        { type: "calendar/add_event@1", kind: "action", origin: "provider", provider: "calendar", title: { en: "Add an event" } },
      ],
    });
    const { blocks } = choicesOf(entries, "de");
    expect(blocks.filter((b) => b.platform === true).map((b) => b.name)).toEqual(["Sprachmodell", "Dokument ablegen"]);
  });

  it("carries the mark on the card beside the block's name", () => {
    render(<Editor lang="de" initial={draft()} blocks={[FORM, LLM, SUBFLOW]} onChange={vi.fn()} lockedBy={null} />);
    expect(within(card("Bescheid formulieren")).getByText("papaia")).toBeTruthy();
    expect(within(card("Bescheid formulieren")).getByText("Sprachmodell")).toBeTruthy();
    expect(within(card("Antrag")).queryByText("papaia")).toBeNull();
  });
});
