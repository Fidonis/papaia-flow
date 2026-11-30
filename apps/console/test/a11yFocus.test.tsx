// Keyboard and structure defects the browser suite (e2e-a11y, FLOW-080) found
// on the built console, held here as unit tests (PLT-75-A2, A4):
// - the console's menus (kit `details.pk-menu`) are rendered after the frame's
//   script has enhanced the menus of the page, so they close with Escape, move
//   with the arrow keys and give the focus back to their summary on their own;
// - a dialog gives the focus back to the control that opened it;
// - no page skips a heading level: cards directly below the page heading are h2.
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SettingsPage } from "../src/Admin";
import { choicesOf, readCatalogue } from "../src/editor/catalog";
import { Palette } from "../src/editor/Palette";
import { Card, Dialog, Menu } from "../src/kit";
import { ENTRIES } from "./editor/catalog.fixtures";

afterEach(cleanup);

describe("menus of the pages", () => {
  function showMenu() {
    const picked = vi.fn();
    render(
      <Menu
        label="Weitere Aktionen"
        items={[
          { label: "Teilen", onSelect: picked },
          { label: "Löschen", onSelect: picked, destructive: true },
        ]}
      />,
    );
    const summary = screen.getByLabelText("Weitere Aktionen");
    const details = summary.closest("details")!;
    return { summary, details, picked };
  }

  it("close with Escape and give the focus back to the summary", () => {
    const { summary, details } = showMenu();
    details.open = true;
    const share = within(details).getByRole("button", { name: "Teilen" });
    share.focus();
    fireEvent.keyDown(share, { key: "Escape" });
    expect(details.open).toBe(false);
    expect(document.activeElement).toBe(summary);
  });

  it("move between the items with the arrow keys, Home and End", () => {
    const { summary, details } = showMenu();
    details.open = true;
    summary.focus();
    fireEvent.keyDown(summary, { key: "ArrowDown" });
    expect(document.activeElement?.textContent).toBe("Teilen");
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    expect(document.activeElement?.textContent).toBe("Löschen");
    fireEvent.keyDown(document.activeElement!, { key: "ArrowDown" });
    expect(document.activeElement?.textContent).toBe("Teilen");
    fireEvent.keyDown(document.activeElement!, { key: "End" });
    expect(document.activeElement?.textContent).toBe("Löschen");
    fireEvent.keyDown(document.activeElement!, { key: "ArrowUp" });
    expect(document.activeElement?.textContent).toBe("Teilen");
    fireEvent.keyDown(document.activeElement!, { key: "Home" });
    expect(document.activeElement?.textContent).toBe("Teilen");
  });

  it("leave a closed menu and other keys alone", () => {
    const { summary, details } = showMenu();
    summary.focus();
    fireEvent.keyDown(summary, { key: "Escape" });
    fireEvent.keyDown(summary, { key: "ArrowDown" });
    expect(details.open).toBe(false);
    expect(document.activeElement).toBe(summary);
  });
});

describe("dialogs", () => {
  function Opener() {
    const [open, setOpen] = useState(false);
    return (
      <>
        <button type="button" onClick={() => setOpen(true)}>
          Öffnen
        </button>
        {open && (
          <Dialog labelledBy="t" onCancel={() => setOpen(false)}>
            <h2 id="t">Titel</h2>
            <button type="button" onClick={() => setOpen(false)}>
              Abbrechen
            </button>
          </Dialog>
        )}
      </>
    );
  }

  it("give the focus back to the control that opened them", () => {
    render(<Opener />);
    const opener = screen.getByRole("button", { name: "Öffnen" });
    opener.focus();
    fireEvent.click(opener);
    const cancel = screen.getByRole("button", { name: "Abbrechen" });
    cancel.focus();
    act(() => {
      fireEvent.click(cancel);
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it("do not take the focus back from an element that is gone", () => {
    const { unmount } = render(<Opener />);
    const opener = screen.getByRole("button", { name: "Öffnen" });
    opener.focus();
    fireEvent.click(opener);
    unmount();
    expect(document.activeElement).toBe(document.body);
  });
});

describe("heading levels below the page heading", () => {
  it("a card can carry an h2 when no section stands above it", () => {
    render(<Card title="Gruppe" id="g" level={2} />);
    expect(screen.getByRole("heading", { name: "Gruppe" }).tagName).toBe("H2");
    cleanup();
    render(<Card title="Gruppe" id="g" />);
    expect(screen.getByRole("heading", { name: "Gruppe" }).tagName).toBe("H3");
  });

  it("the settings page starts with h2", async () => {
    const body = { connected_services: { mode: "standalone", services: [] } };
    const fetcher = vi.fn(async () => new Response(JSON.stringify(body), { status: 200 }));
    render(<SettingsPage lang="de" fetcher={fetcher} />);
    expect((await screen.findByRole("heading", { name: "Angebundene Dienste" })).tagName).toBe("H2");
  });

  it("the groups of the palette are h2 below the editor's h1", () => {
    const { blocks, hidden } = choicesOf(readCatalogue({ entries: ENTRIES }), "de");
    render(<Palette lang="de" blocks={blocks} hidden={hidden} onPick={vi.fn()} />);
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    expect(new Set(within(palette).getAllByRole("heading").map((h) => h.tagName))).toEqual(new Set(["H2"]));
  });
});
