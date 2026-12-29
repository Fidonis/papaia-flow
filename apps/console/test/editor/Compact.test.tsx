import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import type { Definition } from "../../src/editor/structure";
import { BLOCKS, fiveSteps } from "./fixtures";

// The compact editor (feedback 2026-12-25 and 2026-12-29) replaces the
// outline toggle: less room and no ornament, remembered per browser like the
// folding of the palette. The list of steps stays where the context column is
// too narrow for readable cards.

const KEY = "flow.editor.compact";

afterEach(cleanup);
beforeEach(() => window.localStorage.removeItem(KEY));

function open(initial: Definition = fiveSteps()) {
  render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
  return document.querySelector<HTMLElement>(".flow-editor");
}

describe("the compact editor", () => {
  it("is off at first and has no outline toggle", () => {
    const editor = open();
    expect(editor?.hasAttribute("data-compact")).toBe(false);
    expect(screen.getByRole("button", { name: "Kompakt" }).getAttribute("aria-pressed")).toBe("false");
    expect(screen.queryByRole("button", { name: "Gliederung" })).toBeNull();
  });

  it("turns on and off with its button and keeps the canvas", () => {
    const editor = open();
    const button = screen.getByRole("button", { name: "Kompakt" });
    fireEvent.click(button);
    expect(editor?.hasAttribute("data-compact")).toBe(true);
    expect(button.getAttribute("aria-pressed")).toBe("true");
    expect(document.querySelector(".flow-editor-canvas")).not.toBeNull();
    expect(document.querySelector(".flow-editor-outline")).toBeNull();
    fireEvent.click(button);
    expect(editor?.hasAttribute("data-compact")).toBe(false);
  });

  it("remembers the choice for the next editor", () => {
    open();
    fireEvent.click(screen.getByRole("button", { name: "Kompakt" }));
    expect(window.localStorage.getItem(KEY)).toBe("1");
    cleanup();
    const again = open();
    expect(again?.hasAttribute("data-compact")).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Kompakt" }));
    expect(window.localStorage.getItem(KEY)).toBe("0");
  });

  it("lays the settings of a step out with their labels beside the fields and keeps required fields announced", () => {
    // jsdom applies no style sheets: the rules of the compact mode are read from its file.
    const css = readFileSync(resolve(process.cwd(), "src/editor/compact.css"), "utf8");
    expect(css).toMatch(/\.flow-focus-main \.pk-field \{[^}]*grid-template-columns: 10rem minmax\(0, 1fr\)/);
    expect(css).toMatch(/\.flow-editor-required \{\s*display: none;/);
    expect(css).toMatch(/label::after \{\s*content: " \*";/);
    expect(css).toMatch(/\.flow-editor-point-name \{\s*display: none;/);
  });
});
