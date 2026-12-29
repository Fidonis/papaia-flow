import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { BLOCK_TYPE } from "../../src/editor/Canvas";
import { choicesOf, readCatalogue } from "../../src/editor/catalog";
import { Palette } from "../../src/editor/Palette";
import { ENGLISH_ONLY, ENTRIES, NEW_ENTRY } from "./catalog.fixtures";

afterEach(cleanup);

function show(entries: unknown[] = ENTRIES) {
  const { blocks, hidden } = choicesOf(readCatalogue({ entries }), "de");
  const onPick = vi.fn();
  render(<Palette lang="de" blocks={blocks} hidden={hidden} onPick={onPick} />);
  return { onPick };
}

describe("palette", () => {
  it("shows groups with symbol and plain name, never the technical type", () => {
    show();
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    expect(within(palette).getAllByRole("heading").map((h) => h.textContent)).toEqual([
      "Auslöser",
      "Aus crm",
      "E-Mail",
      "Entscheidungen",
      "Ablaufsteuerung",
      "Daten und Werte",
    ]);
    // The six block symbols; the symbol of the notice about hidden blocks is the alert's.
    expect(palette.querySelectorAll("li svg.pk-icon use")).toHaveLength(6);
    expect(palette.querySelectorAll(".pk-alert svg.pk-icon")).toHaveLength(1);
    expect(palette.textContent).not.toMatch(/@1|mail\/send|crm\//);
  });

  it("narrows the list to the hits of a search word", async () => {
    const user = userEvent.setup();
    show([...ENTRIES, NEW_ENTRY]);
    await user.type(screen.getByRole("searchbox", { name: "Bausteine suchen" }), "ticket");
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    // The name is the button's name; its description describes it and is not part of the name.
    const found = within(palette)
      .getAllByRole("button")
      .filter((b) => b.querySelector(".flow-editor-block-name") !== null);
    expect(found.map((b) => b.querySelector(".flow-editor-block-name")?.textContent)).toEqual(["Ticket schließen"]);
    expect(found[0]?.getAttribute("aria-describedby")).toBeTruthy();
    await user.clear(screen.getByRole("searchbox", { name: "Bausteine suchen" }));
    await user.type(screen.getByRole("searchbox", { name: "Bausteine suchen" }), "xyz");
    expect(screen.getByText("Kein Baustein passt zu Ihrer Suche.")).toBeTruthy();
  });

  it("counts the hidden blocks with their reason", () => {
    show();
    expect(screen.getByText("1 Baustein ist ausgeblendet: Sprachmodell ist nicht eingerichtet.")).toBeTruthy();
  });

  it("names no count for the tool block while no MCP server is registered", () => {
    const locked = ENTRIES.find((e) => (e as { locked?: unknown }).locked !== undefined) as Record<string, unknown>;
    const tool = { ...locked, type: "mcp@1", kind: "action", locked: { code: "FLOW-REL-UNKNOWN-CAPABILITY", reason: { de: "Es ist kein MCP-Server angemeldet.", en: "No MCP server is registered." } } };
    show([...ENTRIES, tool]);
    expect(screen.getByText("Funktionen anderer Systeme (MCP) erscheinen hier, sobald ein Server dafür angemeldet ist.")).toBeTruthy();
    expect(screen.queryByText(/kein MCP-Server angemeldet/)).toBeNull();
  });

  it("hands a block to the canvas by drag or by choosing it", async () => {
    const { onPick } = show();
    const button = screen.getByRole("button", { name: "E-Mail senden" });
    const setData = vi.fn();
    fireEvent.dragStart(button, { dataTransfer: { setData, effectAllowed: "none" } });
    expect(setData).toHaveBeenCalledWith(BLOCK_TYPE, "mail/send@1");
    await userEvent.setup().click(button);
    expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ type: "mail/send@1" }));
  });

  it("lists a block whose catalogue entry has only an English title", () => {
    show([...ENTRIES, ENGLISH_ONLY]);
    const palette = screen.getByRole("complementary", { name: "Bausteine" });
    expect(within(palette).getByRole("button", { name: "Create a wiki page" })).toBeTruthy();
  });
});
