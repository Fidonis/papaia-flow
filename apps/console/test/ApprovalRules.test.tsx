import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ApprovalRulesCard, summary } from "../src/ApprovalRules";
import { documentOf, readRules, type RuleRow, type Rules, type RulesLoaded, type Saved } from "../src/approvalRulesApi";
import type { Directory } from "../src/directoryApi";

afterEach(cleanup);

const DIRECTORY: Directory = { search: async () => [], names: async () => [] };

function body(team: Record<string, unknown> = {}, high: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    version: 2,
    rows: [
      { level: "G", choices: ["none"], mode: "none", entries: [], entries_allowed: false, two_persons: false },
      { level: "T", choices: ["before_use", "none"], mode: "before_use", entries: [], entries_allowed: true, two_persons: false, ...team },
      { level: "H", choices: ["before_use"], mode: "before_use", entries: [], entries_allowed: true, two_persons: false, ...high },
      { level: "K", choices: ["before_use"], mode: "before_use", entries: [], entries_allowed: false, two_persons: true },
    ],
  };
}

function rules(team: Record<string, unknown> = {}, high: Record<string, unknown> = {}): Rules {
  const read = readRules(body(team, high));
  if (read === null) {
    throw new Error("fixture");
  }
  return read;
}

const NAMED = { entries: [{ alternatives: [{ kind: "person", id: "P-anna", label: "Anna Muster" }, { kind: "role", id: "data_owner", label: "data_owner" }] }] };

function reading(value: Rules) {
  return vi.fn(async (): Promise<RulesLoaded> => ({ kind: "ok", value }));
}

describe("what flow-api is sent", () => {
  it("is empty while nothing differs from the fixed rules", () => {
    expect(documentOf(rules().rows)).toEqual({});
  });

  it("names the choice of the team level and the entries, without labels", () => {
    expect(documentOf(rules({ mode: "none" }, NAMED).rows)).toEqual({
      tiers: {
        T: { mode: "none" },
        H: { mode: "before_use", entries: [{ alternatives: [{ kind: "person", id: "P-anna" }, { kind: "role", id: "data_owner" }] }] },
      },
    });
  });

  it("leaves out an entry nobody was named for and entries of a level without approval", () => {
    const rows: RuleRow[] = rules(NAMED).rows.map((r) => (r.level === "T" ? { ...r, mode: "none" as const } : r.level === "H" ? { ...r, entries: [[]] } : r));
    expect(documentOf(rows)).toEqual({ tiers: { T: { mode: "none" } } });
  });

  it("refuses an answer without the four levels", () => {
    expect(readRules({ rows: [] })).toBeNull();
    expect(readRules({ environment: "prod" })).toBeNull();
  });
});

describe("the card on the settings page", () => {
  it("says for each level whether and by whom a version is approved", async () => {
    render(<ApprovalRulesCard lang="de" read={reading(rules({ mode: "none" }, NAMED))} />);
    expect(await screen.findByRole("heading", { name: "Freigabe von Versionen" })).toBeTruthy();
    expect(screen.getAllByText("Keine Freigabe nötig")).toHaveLength(2);
    expect(screen.getByText("Freigabe durch Anna Muster oder Datenverantwortung")).toBeTruthy();
    expect(screen.getByText("Datenverantwortung und Datenschutz, zwei Personen")).toBeTruthy();
    // Without the session's token nothing can be changed.
    expect(screen.queryByRole("button", { name: "Ändern" })).toBeNull();
  });

  it("warns about an approval nobody known can give", async () => {
    const gone = { entries: [{ known: false, alternatives: [{ kind: "group", id: "/leads" }] }] };
    render(<ApprovalRulesCard lang="de" read={reading(rules({}, gone))} />);
    expect(await screen.findByText(/Im Verzeichnis ist niemand bekannt, der diese Freigabe geben kann/)).toBeTruthy();
    cleanup();
    // A level without an approval asks nobody: no warning.
    render(<ApprovalRulesCard lang="de" read={reading(rules({ mode: "none", ...gone }))} />);
    await screen.findByRole("heading", { name: "Freigabe von Versionen" });
    expect(screen.queryByText(/Im Verzeichnis ist niemand bekannt/)).toBeNull();
  });

  it("stays away when the rules cannot be read", async () => {
    const read = vi.fn(async (): Promise<RulesLoaded> => ({ kind: "forbidden" }));
    const { container } = render(<ApprovalRulesCard lang="de" read={read} />);
    await act(async () => undefined);
    expect(container.textContent).toBe("");
  });

  it("names two approvals in one sentence", () => {
    const two = rules({ entries: [...NAMED.entries, { alternatives: [{ kind: "group", id: "/leads" }] }] }).rows[1];
    expect(two && summary("en", two)).toBe("Approval by Anna Muster or Data owner, in addition /leads");
  });
});

describe("changing the rules", () => {
  it("sets team workflows free of an approval and shows the stored rules", async () => {
    const save = vi.fn(async (rows: readonly RuleRow[]): Promise<Saved> => ({ ok: true, value: { version: 3, rows } }));
    render(<ApprovalRulesCard lang="de" csrf="t" read={reading(rules())} save={save} directory={DIRECTORY} />);
    fireEvent.click(await screen.findByRole("button", { name: "Ändern" }));
    const dialog = within(screen.getByRole("dialog", { name: "Freigabe von Versionen" }));
    const team = within(dialog.getByRole("group", { name: "Für ein Team" }));
    fireEvent.change(team.getByLabelText("Freigabe"), { target: { value: "none" } });
    // Nobody approves, so nobody is asked who does.
    expect(team.queryByLabelText("Wer gibt frei?")).toBeNull();
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Speichern" }));
    });
    expect(documentOf(save.mock.calls[0]?.[0] ?? [])).toEqual({ tiers: { T: { mode: "none" } } });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getAllByText("Keine Freigabe nötig")).toHaveLength(2);
  });

  it("names a person and a role for a level and a second approval", async () => {
    const save = vi.fn(async (rows: readonly RuleRow[]): Promise<Saved> => ({ ok: true, value: { version: 3, rows } }));
    render(<ApprovalRulesCard lang="de" csrf="t" read={reading(rules())} save={save} directory={DIRECTORY} />);
    fireEvent.click(await screen.findByRole("button", { name: "Ändern" }));
    const dialog = within(screen.getByRole("dialog"));
    const high = within(dialog.getByRole("group", { name: /Persönliche oder vertrauliche Daten/ }));
    // The level is fixed to an approval before use: no choice of that.
    expect(high.queryByLabelText("Freigabe")).toBeNull();
    fireEvent.change(high.getByLabelText("Wer gibt frei?"), { target: { value: "two" } });
    const first = within(high.getByRole("group", { name: "Erste Freigabe" }));
    fireEvent.change(first.getByLabelText("Person"), { target: { value: "P-anna" } });
    fireEvent.click(first.getByRole("button", { name: "Hinzufügen" }));
    fireEvent.change(first.getByLabelText("Art"), { target: { value: "role" } });
    fireEvent.change(first.getByLabelText("Rolle"), { target: { value: "dpo" } });
    fireEvent.click(first.getByRole("button", { name: "Hinzufügen" }));
    // The same one twice is not offered.
    fireEvent.change(first.getByLabelText("Rolle"), { target: { value: "dpo" } });
    expect((first.getByRole("button", { name: "Hinzufügen" }) as HTMLButtonElement).disabled).toBe(true);
    const second = within(high.getByRole("group", { name: "Zweite Freigabe" }));
    fireEvent.change(second.getByLabelText("Art"), { target: { value: "group" } });
    fireEvent.change(second.getByLabelText("Gruppe"), { target: { value: "/leads" } });
    fireEvent.click(second.getByRole("button", { name: "Hinzufügen" }));
    fireEvent.click(first.getByRole("button", { name: "Datenschutz entfernen" }));
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Speichern" }));
    });
    expect(documentOf(save.mock.calls[0]?.[0] ?? [])).toEqual({
      tiers: {
        H: {
          mode: "before_use",
          entries: [{ alternatives: [{ kind: "person", id: "P-anna" }] }, { alternatives: [{ kind: "group", id: "/leads" }] }],
        },
      },
    });
  });

  it("saves a name that was typed but not added", async () => {
    const save = vi.fn(async (rows: readonly RuleRow[]): Promise<Saved> => ({ ok: true, value: { version: 3, rows } }));
    render(<ApprovalRulesCard lang="de" csrf="t" read={reading(rules())} save={save} directory={DIRECTORY} />);
    fireEvent.click(await screen.findByRole("button", { name: "Ändern" }));
    const dialog = within(screen.getByRole("dialog"));
    const team = within(dialog.getByRole("group", { name: "Für ein Team" }));
    fireEvent.change(team.getByLabelText("Wer gibt frei?"), { target: { value: "one" } });
    fireEvent.change(team.getByLabelText("Art"), { target: { value: "group" } });
    fireEvent.change(team.getByLabelText("Gruppe"), { target: { value: " /leads " } });
    // Straight to "Speichern", without "Hinzufügen".
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Speichern" }));
    });
    expect(documentOf(save.mock.calls[0]?.[0] ?? [])).toEqual({
      tiers: { T: { mode: "before_use", entries: [{ alternatives: [{ kind: "group", id: "/leads" }] }] } },
    });
  });

  it("keeps the dialog and says why when flow-api refuses", async () => {
    const save = vi.fn(async (): Promise<Saved> => ({ ok: false, text: "Die Angabe ist ungültig." }));
    render(<ApprovalRulesCard lang="de" csrf="t" read={reading(rules())} save={save} directory={DIRECTORY} />);
    fireEvent.click(await screen.findByRole("button", { name: "Ändern" }));
    const dialog = within(screen.getByRole("dialog"));
    await act(async () => {
      fireEvent.click(dialog.getByRole("button", { name: "Speichern" }));
    });
    expect(dialog.getByText("Die Angabe ist ungültig.")).toBeTruthy();
    fireEvent.click(dialog.getByRole("button", { name: "Abbrechen" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
