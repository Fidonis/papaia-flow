// The identity of a workflow in the editor (FL-14, oberflaeche 6.1 "Weitere
// Einstellungen › Identität"; FLO-27-A4/A5, FLO-28; ADR 0169): the person who
// starts the run or one of the service accounts flow-api lists for the person.
// flow-api checks the choice again when the draft is saved.
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import type { Definition } from "../../src/editor/structure";
import { BLOCKS, emptyDraft } from "./fixtures";

afterEach(cleanup);

function withRunAs(runAs: Record<string, unknown>): Definition {
  const draft = emptyDraft();
  return { ...draft, spec: { ...(draft.spec as Record<string, unknown>), run_as: runAs } };
}

function open(initial: Definition, accounts: readonly string[], lockedBy: string | null = null) {
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={BLOCKS} accounts={accounts} onChange={onChange} lockedBy={lockedBy} />);
  const runAs = (): unknown => {
    const call = onChange.mock.calls.at(-1);
    if (call === undefined) {
      throw new Error("no change");
    }
    return (call[0].spec as Record<string, unknown>).run_as;
  };
  return { onChange, runAs };
}

describe("identity of the workflow", () => {
  it("offers the starting person and the usable accounts and writes run_as", async () => {
    const user = userEvent.setup();
    const { runAs } = open(withRunAs({ mode: "caller" }), ["svc-flow-d1", "svc-flow-events"]);
    await user.click(screen.getByText("Weitere Einstellungen"));
    const field = screen.getByRole("combobox", { name: "Identität" });
    expect(field).toHaveProperty("value", "caller");
    const options = within(field).getAllByRole("option").map((o) => o.textContent);
    expect(options).toEqual([
      "Person, die den Lauf startet",
      "Ich, auch wenn er von selbst startet (meine Vollmacht)",
      "Dienstkonto svc-flow-d1",
      "Dienstkonto svc-flow-events",
    ]);

    await user.selectOptions(field, "svc-flow-d1");
    expect(runAs()).toEqual({ mode: "service", identity: "svc-flow-d1" });
    expect(screen.getByRole("status").textContent).toBe("Identität geändert: Dienstkonto svc-flow-d1");

    await user.selectOptions(field, "caller");
    expect(runAs()).toEqual({ mode: "caller" });
  });

  it("points to the grant page when the workflow runs as its owner", async () => {
    const user = userEvent.setup();
    open(withRunAs({ mode: "owner" }), []);
    await user.click(screen.getByText("Weitere Einstellungen"));
    expect(screen.getByText(/Dieser Ablauf braucht Ihre Vollmacht für Abläufe\./)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Vollmacht erteilen oder erneuern" }).getAttribute("href")).toBe("/delegation");
  });

  it("shows an account the person may not use, but not as a choice", async () => {
    const user = userEvent.setup();
    open(withRunAs({ mode: "service", identity: "svc-flow-x" }), ["svc-flow-d1"]);
    await user.click(screen.getByText("Weitere Einstellungen"));
    const kept = screen.getByRole("option", { name: "Dienstkonto svc-flow-x (nicht wählbar)" });
    expect(kept).toHaveProperty("disabled", true);
    expect(screen.getByRole("combobox", { name: "Identität" })).toHaveProperty("value", "svc-flow-x");
    expect(screen.getByRole("option", { name: "Dienstkonto svc-flow-d1" })).toHaveProperty("disabled", false);
  });

  it("changes only mode and identity and keeps the account of a 'service' section", async () => {
    const user = userEvent.setup();
    // A caller workflow followed by a 'service' section (AR-06, ADR 0092):
    // run_as.identity names the account of that section.
    const sectioned = (runAs: Record<string, unknown>): Definition => {
      const draft = withRunAs(runAs);
      const spec = draft.spec as Record<string, unknown>;
      const steps = [{ id: "later", type: "block@1", as: "service", steps: [] }];
      return { ...draft, spec: { ...spec, steps } };
    };
    let opened = open(sectioned({ mode: "service", identity: "svc-flow-d1", note: "kept" }), ["svc-flow-d1", "svc-flow-e2"]);
    await user.click(screen.getByText("Weitere Einstellungen"));
    await user.selectOptions(screen.getByRole("combobox", { name: "Identität" }), "caller");
    expect(opened.runAs()).toEqual({ mode: "caller", identity: "svc-flow-d1", note: "kept" });
    await user.selectOptions(screen.getByRole("combobox", { name: "Identität" }), "svc-flow-e2");
    expect(opened.runAs()).toEqual({ mode: "service", identity: "svc-flow-e2", note: "kept" });
    cleanup();

    // Without a 'service' section the starting person names no account.
    opened = open(withRunAs({ mode: "service", identity: "svc-flow-d1", note: "kept" }), ["svc-flow-d1"]);
    await user.click(screen.getByText("Weitere Einstellungen"));
    await user.selectOptions(screen.getByRole("combobox", { name: "Identität" }), "caller");
    expect(opened.runAs()).toEqual({ mode: "caller", note: "kept" });
  });

  it("is undone like every other change and read-only while someone else edits", async () => {
    const user = userEvent.setup();
    const { runAs } = open(withRunAs({ mode: "caller" }), ["svc-flow-d1"]);
    await user.click(screen.getByText("Weitere Einstellungen"));
    await user.selectOptions(screen.getByRole("combobox", { name: "Identität" }), "svc-flow-d1");
    await user.click(screen.getByRole("button", { name: "Rückgängig" }));
    expect(runAs()).toEqual({ mode: "caller" });
    cleanup();

    open(withRunAs({ mode: "caller" }), ["svc-flow-d1"], "Ben");
    await user.click(screen.getByText("Weitere Einstellungen"));
    expect(screen.getByRole("combobox", { name: "Identität" })).toHaveProperty("disabled", true);
  });
});
