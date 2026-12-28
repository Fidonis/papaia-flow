// "Firmenwissen mitgeben" of a model step (ADR 0219): on for a new step, off
// for one without the setting, and a remark when the result leaves the house.

import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { Editor } from "../../src/editor/Editor";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { sentBy } from "../../src/editor/form";
import { stepFromBlock, type BlockChoice, type Definition } from "../../src/editor/structure";
import raw from "../fixtures/catalogue.json";

const BLOCKS = choicesOf(readCatalogue(raw), "de").blocks;
const ENGLISH = choicesOf(readCatalogue(raw), "en").blocks;

function block(type: string): BlockChoice {
  const found = BLOCKS.find((b) => b.type === type);
  if (found === undefined) {
    throw new Error(`no block ${type}`);
  }
  return found;
}

type Steps = Record<string, unknown>[];

function workflow(steps: Steps): Definition {
  return { apiVersion: "flow.papaia/v1beta1", kind: "Workflow", metadata: { name: "x", folder: "office" }, spec: { triggers: [{ id: "start", type: "manual@1" }], steps } };
}

const ASK = { id: "ask", type: "llm@1", title: "Entwurf", model: "standard", prompt: "Schreibe." };
const SEND = { id: "send", type: "mail/send@1", title: "Antwort senden", input: { to: "a@example.org", subject: "x", text: "${steps.ask.output.text}" } };

afterEach(cleanup);

describe("a new model step", () => {
  it.each(["llm@1", "llm.tools@1"])("%s starts with the company memory on", (type) => {
    expect(stepFromBlock(workflow([]), block(type))).toMatchObject({ type, company_memory: true });
  });

  it("changes no stored step", () => {
    expect(block("set@1").template).toBeUndefined();
    expect(ASK).not.toHaveProperty("company_memory");
  });
});

describe("where the result goes", () => {
  it("finds a step that sends it, also through a step between them", () => {
    expect(sentBy(workflow([ASK, SEND]), "ask", BLOCKS)).toBe("Antwort senden");
    const between = { id: "fix", type: "set@1", values: { text: "${steps.ask.output.text}" } };
    const later = { ...SEND, input: { ...SEND.input, text: "${steps.fix.output.text}" } };
    expect(sentBy(workflow([ASK, between, later]), "ask", BLOCKS)).toBe("Antwort senden");
  });

  it("names none for a mail that does not take it, or a notice to a colleague", () => {
    expect(sentBy(workflow([ASK, { ...SEND, input: { ...SEND.input, text: "Hallo" } }]), "ask", BLOCKS)).toBeNull();
    expect(sentBy(workflow([ASK, { id: "tell", type: "notify@1", to: { groups: ["office"] }, text: "${steps.ask.output.text}" }]), "ask", BLOCKS)).toBeNull();
  });

  it("counts an answer only when a connected system started the run", () => {
    const reply = { id: "reply", type: "answer@1", title: "Antworten", body: "${steps.ask.output.text}" };
    expect(sentBy(workflow([ASK, reply]), "ask", BLOCKS)).toBeNull();
    const hooked = { ...workflow([ASK, reply]), spec: { triggers: [{ id: "hook", type: "webhook/receive@1" }], steps: [ASK, reply] } };
    expect(sentBy(hooked, "ask", BLOCKS)).toBe("Antworten");
  });

  it("counts a model that may send itself", () => {
    const tools = { id: "ask", type: "llm.tools@1", title: "Recherche", tools: [{ name: "mail", type: "mail/send@1" }] };
    expect(sentBy(workflow([tools]), "ask", BLOCKS)).toBe("Recherche");
  });
});

describe("the setting in the form", () => {
  async function open(lang: "de" | "en", steps: Steps): Promise<{ form: HTMLElement; onChange: ReturnType<typeof vi.fn>; user: ReturnType<typeof userEvent.setup> }> {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Editor lang={lang} initial={workflow(steps)} blocks={lang === "de" ? BLOCKS : ENGLISH} onChange={onChange} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: lang === "de" ? "Aktionen für Entwurf" : "Actions for Entwurf" }));
    await user.click(screen.getByRole("menuitem", { name: lang === "de" ? "Einstellungen …" : "Settings …" }));
    const form = await screen.findByRole("form", { name: lang === "de" ? "Einstellungen für Entwurf" : "Settings for Entwurf" });
    return { form, onChange, user };
  }

  it("is off without the setting, says what it does, and is written when it is ticked", async () => {
    const { form, onChange, user } = await open("de", [ASK]);
    const box = within(form).getByRole("checkbox", { name: "Firmenwissen mitgeben" });
    expect((box as HTMLInputElement).checked).toBe(false);
    expect(form.textContent).toContain("Schalten Sie es aus, wenn das Ergebnis nach außen geht.");
    await user.click(box);
    await user.click(within(form).getByRole("button", { name: "Übernehmen" }));
    const saved = onChange.mock.calls.at(-1)?.[0] as Definition;
    expect((saved.spec as { steps: Steps }).steps[0]).toMatchObject({ id: "ask", company_memory: true });
  });

  it("says which step sends the result while it is on, and belongs to the box", async () => {
    const { form, user } = await open("de", [{ ...ASK, company_memory: true }, SEND]);
    const box = within(form).getByRole("checkbox", { name: "Firmenwissen mitgeben" });
    const remark = within(form).getByText(/Der Schritt „Antwort senden“ gibt das Ergebnis nach außen\./);
    expect(box.getAttribute("aria-describedby")?.split(" ")).toContain(remark.closest("[id]")?.id);
    const found = await axe.run(document.body, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] }, resultTypes: ["violations"] });
    expect(found.violations).toEqual([]);
    await user.click(box);
    expect(within(form).queryByText(/gibt das Ergebnis nach außen/)).toBeNull();
  });

  it("speaks English", async () => {
    const { form } = await open("en", [{ ...ASK, company_memory: true }, SEND]);
    expect(within(form).getByRole("checkbox", { name: "Use company knowledge" })).toBeTruthy();
    expect(within(form).getByText(/The step “Antwort senden” sends the result outside\./)).toBeTruthy();
  });
});
