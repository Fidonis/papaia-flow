import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { BLOCK_TYPE, STEP_TYPE } from "../../src/editor/Canvas";
import { stepIds, type BlockChoice, type Definition } from "../../src/editor/structure";
import { BLOCKS, emptyDraft, fiveSteps, keys, withoutUi } from "./fixtures";

afterEach(cleanup);

function open(initial: Definition, lockedBy: string | null = null, blocks: readonly BlockChoice[] = BLOCKS) {
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={blocks} onChange={onChange} lockedBy={lockedBy} />);
  const last = (): Definition => {
    const call = onChange.mock.calls.at(-1);
    if (call === undefined) {
      throw new Error("no change");
    }
    return call[0];
  };
  return { onChange, last };
}

/** Presses Tab until the element with this accessible name has the focus. */
async function tabTo(user: ReturnType<typeof userEvent.setup>, name: string): Promise<void> {
  for (let n = 0; n < 80; n += 1) {
    const active = document.activeElement;
    if (active instanceof HTMLElement && (active.getAttribute("aria-label") ?? active.textContent) === name) {
      return;
    }
    await user.tab();
  }
  throw new Error(`Tab never reached ${name}`);
}

function transfer(type: string, value: string): { dataTransfer: Partial<DataTransfer> } {
  return { dataTransfer: { types: [type], getData: (t: string) => (t === type ? value : ""), dropEffect: "none" } };
}

function dropBlock(point: string, block: string): void {
  const target = screen.getByRole("button", { name: point });
  fireEvent.dragOver(target, transfer(BLOCK_TYPE, block));
  fireEvent.drop(target, transfer(BLOCK_TYPE, block));
}

async function buildByKeyboard(): Promise<Definition> {
  const user = userEvent.setup();
  const { last } = open(emptyDraft());
  const choose = async (point: string, block: string) => {
    await tabTo(user, point);
    await user.keyboard("{Enter}");
    const dialog = screen.getByRole("dialog", { name: "Baustein wählen" });
    for (let n = 0; n < 10 && document.activeElement?.textContent !== block; n += 1) {
      await user.keyboard("{ArrowDown}");
    }
    expect(within(dialog).getByRole("button", { name: block })).toBe(document.activeElement);
    await user.keyboard("{Enter}");
  };
  await choose("Auslöser einfügen", "Formular ausgefüllt");
  await choose("Schritt nach Formular ausgefüllt einfügen", "Genehmigung");
  await choose("Schritt nach Genehmigung einfügen", "E-Mail senden");
  await choose("Schritt nach E-Mail senden einfügen", "Werte setzen");
  return last();
}

describe("the block chooser", () => {
  const many: BlockChoice[] = [
    ...BLOCKS,
    ...["CSV lesen", "CSV schreiben", "XML lesen", "PDF-Text lesen", "Datei schreiben", "Datei verschieben", "HTTP abrufen", "SQL abfragen", "SOAP aufrufen"].map(
      (name, i) => ({ type: `x/a${i}@1`, kind: "step" as const, name, group: "connections", source: "files" }),
    ),
  ];

  it("searches and groups many blocks, and Enter in the search takes the first hit", async () => {
    const user = userEvent.setup();
    const { last } = open(fiveSteps(), null, many);
    await user.click(screen.getAllByRole("button", { name: /^Schritt nach .* einfügen$/ })[0] as HTMLElement);
    const dialog = screen.getByRole("dialog", { name: "Baustein wählen" });
    const search = within(dialog).getByRole("searchbox", { name: "Bausteine suchen" });
    expect(search).toBe(document.activeElement);
    expect(within(dialog).getAllByRole("heading", { level: 3 }).length).toBeGreaterThan(1);
    await user.type(search, "verschieben");
    expect(within(dialog).getAllByRole("button").map((b) => b.textContent)).toEqual(["Datei verschieben", "Schließen"]);
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("dialog", { name: "Baustein wählen" })).toBeNull();
    expect(JSON.stringify(last().spec)).toContain("x/a5@1");
  });
});

describe("editor canvas", () => {
  it("builds a trigger and three steps by keyboard only, edges from the structure", async () => {
    const built = await buildByKeyboard();
    expect(built.spec).toEqual({
      triggers: [{ id: "form", type: "form@1" }],
      steps: [
        { id: "approval", type: "approval@1" },
        { id: "mail-send", type: "mail/send@1" },
        { id: "set", type: "set@1" },
      ],
    });
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Aktionen für Werte setzen");
  });

  it("builds the same definition by dropping blocks on insert points", async () => {
    const keyboard = await buildByKeyboard();
    cleanup();
    const { last } = open(emptyDraft());
    dropBlock("Auslöser einfügen", "form@1");
    dropBlock("Schritt nach Formular ausgefüllt einfügen", "approval@1");
    dropBlock("Schritt nach Genehmigung einfügen", "mail/send@1");
    dropBlock("Schritt nach E-Mail senden einfügen", "set@1");
    expect(withoutUi(last())).toEqual(withoutUi(keyboard));
  });

  it("ignores a dropped block that is not offered", () => {
    const { onChange } = open(emptyDraft());
    dropBlock("Auslöser einfügen", "approval@1");
    dropBlock("Schritt am Anfang des Ablaufs einfügen", "unknown@1");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("reports a block it cannot insert instead of failing", async () => {
    const user = userEvent.setup();
    const broken: BlockChoice = { type: "Broken Type", kind: "step", name: "Kaputt" };
    const { onChange } = open(fiveSteps(), null, [...BLOCKS, broken]);
    await tabTo(user, "Schritt nach Prüfen einfügen");
    await user.keyboard("{Enter}");
    await user.click(within(screen.getByRole("dialog", { name: "Baustein wählen" })).getByRole("button", { name: "Kaputt" }));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("status").textContent).toBe("„Kaputt“ lässt sich hier nicht einfügen.");
    dropBlock("Schritt nach Prüfen einfügen", "Broken Type");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("records no change when a note is saved unchanged", async () => {
    const user = userEvent.setup();
    const { onChange } = open(fiveSteps());
    await tabTo(user, "Aktionen für Teamleitung");
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("menuitem", { name: "Notiz …" }));
    await user.click(screen.getByRole("button", { name: "Notiz speichern" }));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Rückgängig" })).toHaveProperty("disabled", true);
  });

  it("deletes a step from its menu and keeps the others in order", async () => {
    const user = userEvent.setup();
    const { last } = open(fiveSteps());
    await tabTo(user, "Aktionen für Teamleitung");
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("menuitem", { name: "Löschen" }));
    expect(stepIds(last())).toEqual(["check", "both", "mail", "book", "done"]);
    expect(screen.getByRole("status").textContent).toBe("„Teamleitung“ gelöscht.");
    expect(screen.queryByRole("button", { name: "Aktionen für Teamleitung" })).toBeNull();
  });

  it("moves a step to another insert point by keyboard", async () => {
    const user = userEvent.setup();
    const { last } = open(fiveSteps());
    await tabTo(user, "Aktionen für Bestätigen");
    await user.keyboard("{Enter}");
    expect(screen.getByRole("menuitem", { name: "Verschieben …" })).toBe(document.activeElement);
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("button", { name: "Schritt nach Prüfen einfügen" })).toBeNull();
    await tabTo(user, "„Bestätigen“ nach Prüfen verschieben");
    await user.keyboard("{Enter}");
    expect(stepIds(last())).toEqual(["check", "done", "lead", "both", "mail", "book"]);
    expect(screen.getByRole("button", { name: "Schritt nach Prüfen einfügen" })).toBeTruthy();
  });

  it("does not offer the points inside the moving step", async () => {
    const user = userEvent.setup();
    open(fiveSteps());
    await tabTo(user, "Aktionen für Beide");
    await user.keyboard("{Enter}{Enter}");
    expect(screen.queryByRole("button", { name: "„Beide“ nach Mail verschieben" })).toBeNull();
    expect(screen.getByRole("button", { name: "„Beide“ nach Buchen verschieben" })).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("button", { name: "„Beide“ nach Buchen verschieben" })).toBeNull();
  });

  it("moves a step dropped on an insert point and leaves it in place when dropped elsewhere", () => {
    const { onChange, last } = open(fiveSteps());
    const pane = screen.getByRole("region", { name: "Zeichenfläche" });
    fireEvent.dragOver(pane, transfer(STEP_TYPE, "done"));
    fireEvent.drop(pane, transfer(STEP_TYPE, "done"));
    expect(onChange).not.toHaveBeenCalled();
    const target = screen.getByRole("button", { name: "Schritt nach Prüfen einfügen" });
    fireEvent.drop(target, transfer(STEP_TYPE, "done"));
    expect(stepIds(last())).toEqual(["check", "done", "lead", "both", "mail", "book"]);
    expect([...keys(last())].filter((k) => ["x", "y", "position"].includes(k))).toEqual([]);
  });

  it("keeps a note next to its step without changing the behaviour", async () => {
    const user = userEvent.setup();
    const { last } = open(fiveSteps());
    await tabTo(user, "Aktionen für Teamleitung");
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("menuitem", { name: "Notiz …" }));
    const dialog = screen.getByRole("dialog", { name: "Notiz zu Teamleitung" });
    await user.type(within(dialog).getByLabelText("Notiz"), "Vertretung beachten");
    await user.click(within(dialog).getByRole("button", { name: "Notiz speichern" }));
    expect(last().spec).toMatchObject({ ui: { notes: { lead: "Vertretung beachten" } } });
    expect(withoutUi(last())).toEqual(withoutUi(fiveSteps()));
    expect(screen.getByText("Vertretung beachten")).toBeTruthy();
    cleanup();
    open(last());
    expect(screen.getByText("Vertretung beachten")).toBeTruthy();
  });

  it("undoes and redoes five changes with the keyboard", async () => {
    const user = userEvent.setup();
    const { last } = open(emptyDraft());
    const states: Definition[] = [emptyDraft()];
    dropBlock("Auslöser einfügen", "form@1");
    states.push(last());
    dropBlock("Schritt nach Formular ausgefüllt einfügen", "approval@1");
    states.push(last());
    dropBlock("Schritt nach Genehmigung einfügen", "set@1");
    states.push(last());
    dropBlock("Schritt nach Werte setzen einfügen", "set@1");
    states.push(last());
    dropBlock("Schritt nach Formular ausgefüllt einfügen", "mail/send@1");
    states.push(last());
    act(() => screen.getByRole("button", { name: "Rückgängig" }).focus());
    for (let n = 4; n >= 0; n -= 1) {
      await user.keyboard("{Control>}z{/Control}");
      expect(last()).toEqual(states[n]);
    }
    expect(screen.getByRole("button", { name: "Rückgängig" })).toHaveProperty("disabled", true);
    for (let n = 1; n <= 5; n += 1) {
      await user.keyboard("{Shift>}{Meta>}z{/Meta}{/Shift}");
      expect(last()).toEqual(states[n]);
    }
  });

  it("shows who edits the workflow and offers no change", () => {
    const { onChange } = open(fiveSteps(), "Anna Albrecht");
    expect(screen.getByText("Wird von Anna Albrecht bearbeitet. Sie sehen den Ablauf nur lesend.")).toBeTruthy();
    expect(screen.getByText("Teamleitung")).toBeTruthy();
    expect(screen.queryAllByRole("button", { name: /einfügen$/ })).toEqual([]);
    expect(screen.queryByRole("button", { name: /^Aktionen für/ })).toBeNull();
    fireEvent.keyDown(screen.getByRole("region", { name: "Zeichenfläche" }), { key: "z", ctrlKey: true });
    expect(onChange).not.toHaveBeenCalled();
  });

  it("keeps the actions of the draft mounted when the width changes", () => {
    // A media list whose answer the test changes, as a resized window does.
    let wide = true;
    const listeners = new Set<() => void>();
    const list = {
      get matches() {
        return wide;
      },
      addEventListener: (_: string, changed: () => void) => listeners.add(changed),
      removeEventListener: (_: string, changed: () => void) => listeners.delete(changed),
    };
    vi.stubGlobal("matchMedia", () => list);
    let mounts = 0;
    function Actions() {
      const [count, setCount] = useState(0);
      useEffect(() => {
        mounts += 1;
      }, []);
      return (
        <button type="button" onClick={() => setCount(count + 1)}>
          {`Gezählt ${count}`}
        </button>
      );
    }
    try {
      render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} draftActions={<Actions />} />);
      fireEvent.click(screen.getByRole("button", { name: "Gezählt 0" }));
      for (const next of [false, true]) {
        wide = next;
        act(() => listeners.forEach((changed) => changed()));
        expect(screen.getByRole("button", { name: "Gezählt 1" })).toBeTruthy();
      }
      expect(screen.queryByRole("button", { name: "Rückgängig" })).toBeTruthy();
      expect(mounts).toBe(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
