// Accessibility baseline of the console content (FLO-13, PLT-75; interface spec
// 5 and 6.1 no. 9, 10): axe-core with the tags of the kit's baseline over every
// state of the start page and of the editor, keyboard-only building in the
// outline view, focus return without traps, and the fixed sentence of the
// narrow view. The frame around the content is the kit's and is checked by the
// kit's own audit against the running console.
import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/App";
import { Editor } from "../src/editor/Editor";
import { WIDE_QUERY } from "../src/editor/wide";
import type { Definition } from "../src/editor/structure";
import type { SessionState } from "../src/session";
import { BLOCKS, emptyDraft, fiveSteps, withoutUi } from "./editor/fixtures";

// The rule tags of the kit's axe baseline (pk-audit, PLT-75-A1): WCAG 2.1 A and AA.
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function violations(): Promise<string[]> {
  const result = await axe.run(document.body, { runOnly: { type: "tag", values: TAGS }, resultTypes: ["violations"] });
  return result.violations.map((v) => `${v.impact ?? "unknown"} ${v.id}: ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
}

function editor(initial: Definition = fiveSteps(), lockedBy: string | null = null): { changed: () => Definition } {
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={onChange} lockedBy={lockedBy} />);
  return {
    changed: () => {
      const call = onChange.mock.calls.at(-1);
      if (call === undefined) {
        throw new Error("no change");
      }
      return call[0];
    },
  };
}

/** A window of the given width as far as the editor's media query goes. */
function windowWidth(px: number): { resize: (to: number) => void } {
  const listeners = new Set<() => void>();
  let width = px;
  vi.stubGlobal("matchMedia", (query: string) => {
    expect(query).toBe(WIDE_QUERY);
    return {
      get matches() {
        return width >= 1024;
      },
      media: query,
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    };
  });
  return {
    resize: (to) => {
      width = to;
      act(() => listeners.forEach((listener) => listener()));
    },
  };
}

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

describe("axe baseline of the console content", () => {
  const states: [string, SessionState][] = [
    ["signed in", { kind: "signed-in", name: "Anna Albrecht", roles: ["flow-member"], csrf: "c" }],
    ["no access", { kind: "no-access", name: "Carla", contact: "IT-Service", reference: "k-1", csrf: "c" }],
    ["unreachable", { kind: "unreachable" }],
  ];
  it.each(states)("start page %s", async (_, state) => {
    render(<App lang="de" read={async () => state} go={() => undefined} />);
    await screen.findAllByText(/Anna|Zugang|erreichbar/);
    expect(await violations()).toEqual([]);
  });

  const editorStates: [string, (user: ReturnType<typeof userEvent.setup>) => Promise<void>][] = [
    ["at rest", async () => undefined],
    ["with an open step menu", async (user) => {
      await tabTo(user, "Aktionen für Teamleitung");
      await user.keyboard("{Enter}");
    }],
    ["with the open block choice", async (user) => {
      await tabTo(user, "Schritt nach Prüfen einfügen");
      await user.keyboard("{Enter}");
    }],
    ["with the open note", async (user) => {
      await tabTo(user, "Aktionen für Teamleitung");
      await user.keyboard("{Enter}");
      await user.click(screen.getByRole("menuitem", { name: "Notiz …" }));
    }],
    ["while moving a step", async (user) => {
      await tabTo(user, "Aktionen für Beide");
      await user.keyboard("{Enter}{Enter}");
    }],
    ["in the outline", async (user) => {
      await user.click(screen.getByRole("button", { name: "Gliederung" }));
    }],
    ["in the outline with an open step menu", async (user) => {
      await user.click(screen.getByRole("button", { name: "Gliederung" }));
      await tabTo(user, "Aktionen für Buchen");
      await user.keyboard("{Enter}");
    }],
  ];
  it.each(editorStates)("editor %s", async (_, reach) => {
    const user = userEvent.setup();
    editor();
    await reach(user);
    expect(await violations()).toEqual([]);
  });

  it("editor read-only, in both views", async () => {
    const user = userEvent.setup();
    editor(fiveSteps(), "Anna Albrecht");
    expect(await violations()).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Gliederung" }));
    expect(await violations()).toEqual([]);
  });

  it("editor in a narrow window", async () => {
    windowWidth(390);
    editor();
    expect(await violations()).toEqual([]);
  });
});

describe("outline view of the editor (interface spec 6.1 no. 9)", () => {
  it("lists triggers, steps and branches in workflow order with the same insert points", async () => {
    const user = userEvent.setup();
    editor();
    const toggle = screen.getByRole("button", { name: "Gliederung" });
    expect(toggle.getAttribute("aria-pressed")).toBe("false");
    await user.click(toggle);
    expect(toggle.getAttribute("aria-pressed")).toBe("true");
    expect(screen.queryByRole("region", { name: "Zeichenfläche" })).toBeNull();
    const outline = screen.getByRole("region", { name: "Gliederung des Ablaufs" });
    const triggers = within(outline).getByRole("list", { name: "Auslöser" });
    expect(within(triggers).getByText("Bestellantrag")).toBeTruthy();
    const steps = within(outline).getByRole("list", { name: "Schritte" });
    const items = within(steps)
      .getAllByRole("listitem")
      .map((li) => li.querySelector(".flow-editor-step-name")?.textContent ?? li.querySelector("button")?.textContent ?? li.textContent);
    expect(items).toEqual([
      "Schritt nach Bestellantrag einfügen",
      "Prüfen",
      "Schritt nach Prüfen einfügen",
      "Teamleitung",
      "Schritt nach Teamleitung einfügen",
      "Beide",
      "Schritt am Anfang von Zweig 1 in Beide einfügen",
      "Mail",
      "Schritt nach Mail einfügen",
      "Schritt am Anfang von Zweig 2 in Beide einfügen",
      "Schritt nach Beide einfügen",
      "Buchen",
      "Schritt nach Buchen einfügen",
      "Bestätigen",
      "Schritt nach Bestätigen einfügen",
      "Ende · erfolgreich",
    ]);
    expect(within(steps).getByRole("list", { name: "Zweig 2" })).toBeTruthy();
  });

  it("builds a trigger and three steps with the keyboard only, as on the canvas", async () => {
    const user = userEvent.setup();
    const { changed } = editor(emptyDraft());
    await tabTo(user, "Gliederung");
    await user.keyboard("{Enter}");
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
    expect(withoutUi(changed())).toEqual({
      ...emptyDraft(),
      spec: {
        triggers: [{ id: "form", type: "form@1" }],
        steps: [
          { id: "approval", type: "approval@1" },
          { id: "mail-send", type: "mail/send@1" },
          { id: "set", type: "set@1" },
        ],
      },
    });
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Aktionen für Werte setzen");
    expect(screen.getByRole("status").textContent).toBe("„Werte setzen“ eingefügt.");
  });

  it("moves a step by keyboard in the outline", async () => {
    const user = userEvent.setup();
    const { changed } = editor();
    await user.click(screen.getByRole("button", { name: "Gliederung" }));
    await tabTo(user, "Aktionen für Bestätigen");
    await user.keyboard("{Enter}{Enter}");
    await tabTo(user, "„Bestätigen“ nach Prüfen verschieben");
    await user.keyboard("{Enter}");
    const spec = changed().spec as { steps: { id: string }[] };
    expect(spec.steps.map((s) => s.id)).toEqual(["check", "done", "lead", "both", "book"]);
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Aktionen für Bestätigen");
  });

  it("offers no change in the outline while another person edits", async () => {
    const user = userEvent.setup();
    editor(fiveSteps(), "Anna Albrecht");
    await user.click(screen.getByRole("button", { name: "Gliederung" }));
    const outline = screen.getByRole("region", { name: "Gliederung des Ablaufs" });
    expect(within(outline).getByText("Teamleitung")).toBeTruthy();
    expect(within(outline).queryAllByRole("button")).toEqual([]);
  });
});

describe("keyboard: focus return and no trap (PLT-75-A2)", () => {
  function around(element: ReactElement): void {
    render(
      <>
        <button type="button">vorher</button>
        {element}
        <button type="button">nachher</button>
      </>,
    );
  }

  it("returns the focus to the trigger when a menu, the block choice or the note closes with Escape", async () => {
    const user = userEvent.setup();
    editor();
    await tabTo(user, "Aktionen für Teamleitung");
    await user.keyboard("{Enter}");
    expect(screen.getByRole("menu")).toBeTruthy();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Aktionen für Teamleitung");

    await tabTo(user, "Schritt nach Prüfen einfügen");
    await user.keyboard("{Enter}");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Schritt nach Prüfen einfügen");

    await tabTo(user, "Aktionen für Buchen");
    await user.keyboard("{Enter}");
    await user.click(screen.getByRole("menuitem", { name: "Notiz …" }));
    expect(document.activeElement?.tagName).toBe("TEXTAREA");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement?.getAttribute("aria-label")).toBe("Aktionen für Buchen");
  });

  it.each([false, true])("tabs through the whole editor and out of it (outline: %s)", async (outline) => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    around(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={onChange} lockedBy={null} />);
    if (outline) {
      await user.click(screen.getByRole("button", { name: "Gliederung" }));
    }
    screen.getByRole("button", { name: "vorher" }).focus();
    const seen: string[] = [];
    for (let n = 0; n < 60 && document.activeElement?.textContent !== "nachher"; n += 1) {
      await user.tab();
      seen.push(document.activeElement?.getAttribute("aria-label") ?? document.activeElement?.textContent ?? "");
    }
    expect(seen.at(-1)).toBe("nachher");
    // Reading order: the toolbar, then the workflow from the top.
    expect(seen).toEqual(
      expect.arrayContaining(["Gliederung", "Schritt nach Bestellantrag einfügen", "Aktionen für Prüfen", "Aktionen für Bestätigen"]),
    );
    expect(seen.indexOf("Gliederung")).toBeLessThan(seen.indexOf("Schritt nach Bestellantrag einfügen"));
    expect(seen.indexOf("Aktionen für Prüfen")).toBeLessThan(seen.indexOf("Aktionen für Bestätigen"));
    for (let n = 0; n < 60 && document.activeElement?.textContent !== "vorher"; n += 1) {
      await user.tab({ shift: true });
    }
    expect(document.activeElement?.textContent).toBe("vorher");
    expect(onChange).not.toHaveBeenCalled();
  });

  it("keeps an open step menu above the steps drawn after it", async () => {
    const user = userEvent.setup();
    editor();
    await tabTo(user, "Aktionen für Prüfen");
    await user.keyboard("{Enter}");
    const node = (name: string): HTMLElement | null =>
      screen.getByText(name, { selector: ".flow-editor-step-name" }).closest<HTMLElement>(".react-flow__node");
    const open = Number(node("Prüfen")?.style.zIndex);
    const next = Number(node("Teamleitung")?.style.zIndex || "0");
    expect(open).toBeGreaterThan(next);
  });
});

describe("narrow window (PLT-75-A8, interface spec 6.1 no. 10)", () => {
  it("shows the fixed sentence and a link back instead of the editor below 1024 px", async () => {
    windowWidth(390);
    editor();
    expect(screen.getByText("Zum Bauen wird ein breiteres Fenster gebraucht.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Zurück zu den Abläufen" }).getAttribute("href")).toBe("/workflows");
    expect(screen.queryByRole("region", { name: "Zeichenfläche" })).toBeNull();
    expect(screen.queryAllByRole("button")).toEqual([]);
  });

  it("links back to the address the caller names", () => {
    windowWidth(320);
    render(<Editor lang="en" initial={fiveSteps()} blocks={BLOCKS} onChange={() => undefined} lockedBy={null} back="/workflows/purchase" />);
    expect(screen.getByText("Building needs a wider window.")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Back to the workflows" }).getAttribute("href")).toBe("/workflows/purchase");
  });

  it("follows the window when it gets wider or narrower and keeps the changes", async () => {
    const user = userEvent.setup();
    const size = windowWidth(1280);
    const { changed } = editor(emptyDraft());
    await tabTo(user, "Auslöser einfügen");
    await user.keyboard("{Enter}{Enter}");
    size.resize(800);
    expect(screen.getByText("Zum Bauen wird ein breiteres Fenster gebraucht.")).toBeTruthy();
    size.resize(1280);
    // The palette names the block too; the trigger itself is on the canvas.
    expect(within(screen.getByRole("region", { name: "Zeichenfläche" })).getByText("Formular ausgefüllt")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Rückgängig" })).toHaveProperty("disabled", false);
    expect((changed().spec as { triggers: unknown[] }).triggers).toHaveLength(1);
  });
});
