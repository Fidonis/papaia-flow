import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { EditorSubmit } from "../../src/EditorSubmit";
import { Problems } from "../../src/editor/StepForm";
import { asksFinder, findSteps, StepFinder, type FoundStep } from "../../src/editor/StepFinder";
import { foldKey, readFolds, stepsInside, unfoldAround, writeFolds } from "../../src/editor/folds";
import { layout } from "../../src/editor/layout";
import { nextProblem, problemStep } from "../../src/editor/problemKeys";
import type { Problem } from "../../src/editor/form";
import type { SubmitApi } from "../../src/submitApi";
import { BLOCKS, fiveSteps } from "./fixtures";

// Large workflows (power-user round, 2026-12-30): find a step, fold lanes,
// go through the problems, and a head of one line.

afterEach(cleanup);
beforeEach(() => window.localStorage.clear());

const STEPS: FoundStep[] = [
  { id: "request", title: "Bestellantrag", block: "Formular", problems: 0 },
  { id: "check", title: "Prüfen", block: "Werte setzen", problems: 2 },
  { id: "mail", title: "Mail", block: "Mail senden", problems: 0 },
  { id: "done", title: "Bestätigen", block: "Mail senden", problems: 0 },
];

describe("the step finder", () => {
  it("finds a step by title, block or id, every word", () => {
    expect(findSteps(STEPS, "mail").map((s) => s.id)).toEqual(["mail", "done"]);
    expect(findSteps(STEPS, "mail best").map((s) => s.id)).toEqual(["done"]);
    expect(findSteps(STEPS, "CHECK").map((s) => s.id)).toEqual(["check"]);
    expect(findSteps(STEPS, "  ")).toHaveLength(4);
  });

  it("opens with Ctrl+K or Cmd+K, not from inside a field", () => {
    const key = (over: Partial<KeyboardEvent>) =>
      ({ key: "k", ctrlKey: true, metaKey: false, altKey: false, shiftKey: false, defaultPrevented: false, target: document.body, ...over }) as KeyboardEvent;
    expect(asksFinder(key({}))).toBe(true);
    expect(asksFinder(key({ ctrlKey: false, metaKey: true, key: "K" }))).toBe(true);
    expect(asksFinder(key({ ctrlKey: false }))).toBe(false);
    expect(asksFinder(key({ shiftKey: true }))).toBe(false);
    expect(asksFinder(key({ target: document.createElement("input") }))).toBe(false);
  });

  it("is a combobox with a listbox: arrows, Enter picks, Escape gives the focus back", async () => {
    const user = userEvent.setup();
    const onPick = vi.fn();
    render(<StepFinder lang="de" steps={() => STEPS} onPick={onPick} />);
    const opener = screen.getByRole("button", { name: "Schritt suchen" });
    expect(opener.getAttribute("aria-keyshortcuts")).toBe("Control+K Meta+K");
    await user.keyboard("{Control>}k{/Control}");
    const box = screen.getByRole("combobox", { name: "Schritt nach Titel, Baustein oder Kennung" });
    expect(document.activeElement).toBe(box);
    const list = screen.getByRole("listbox", { name: "Gefundene Schritte" });
    expect(within(list).getAllByRole("option")).toHaveLength(4);
    expect(within(list).getByRole("option", { name: /Prüfen.*2 Probleme/ })).toBeTruthy();
    await user.type(box, "mail");
    expect(within(list).getAllByRole("option")).toHaveLength(2);
    await user.keyboard("{ArrowDown}");
    expect(box.getAttribute("aria-activedescendant")).toBe(within(list).getAllByRole("option")[1]?.id);
    await user.keyboard("{Enter}");
    expect(onPick).toHaveBeenCalledWith("done");
    expect(screen.queryByRole("combobox")).toBeNull();
    await user.click(opener);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(document.activeElement).toBe(opener);
  });

  it("says when no step matches", async () => {
    const user = userEvent.setup();
    render(<StepFinder lang="de" steps={() => STEPS} onPick={vi.fn()} />);
    await user.click(screen.getByRole("button", { name: "Schritt suchen" }));
    await user.type(screen.getByRole("combobox"), "gibtsnicht");
    expect(screen.getByText("Kein Schritt passt.")).toBeTruthy();
  });

  it("opens the settings of the step picked in the editor", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    await user.click(screen.getByRole("button", { name: "Schritt suchen" }));
    await user.type(screen.getByRole("combobox"), "Teamleitung");
    await user.keyboard("{Enter}");
    expect(await screen.findByRole("button", { name: "Übernehmen" })).toBeTruthy();
  });
});

describe("folded lanes", () => {
  const branchKey = foldKey("both", "/spec/steps/2", "/spec/steps/2/branches/0/steps");

  it("names a lane by its step and the rest of its pointer", () => {
    expect(branchKey).toBe("both/branches/0/steps");
  });

  it("draws a folded lane as one node with its steps instead of the steps", () => {
    const open = layout(fiveSteps());
    expect(open.nodes.some((n) => n.key === "step:mail")).toBe(true);
    const frame = open.frames.find((f) => f.fold?.key === branchKey);
    expect(frame?.fold?.folded).toBe(false);
    const shut = layout(fiveSteps(), false, new Set([branchKey]));
    expect(shut.nodes.some((n) => n.key === "step:mail")).toBe(false);
    const folded = shut.nodes.find((n) => n.kind === "folded");
    expect(folded?.inner).toEqual(["mail"]);
    expect(folded?.fold).toBe(branchKey);
    // The way goes on below the folded lane.
    expect(shut.edges.some((e) => e.from === folded?.key)).toBe(true);
    expect(shut.frames.find((f) => f.fold?.key === branchKey)?.fold?.folded).toBe(true);
  });

  it("keeps the frame of a folded lane to its one line", () => {
    const shut = layout(fiveSteps(), false, new Set([branchKey]));
    const folded = shut.nodes.find((n) => n.kind === "folded");
    const frame = shut.frames.find((f) => f.fold?.key === branchKey);
    if (folded === undefined || frame === undefined) {
      throw new Error("no folded lane");
    }
    // The frame holds the line and no more than its padding around it.
    expect(frame.y).toBeLessThanOrEqual(folded.y);
    expect(frame.y + frame.height).toBeGreaterThanOrEqual(folded.y + folded.height);
    expect(frame.height - folded.height).toBeLessThanOrEqual(2 * (folded.y - frame.y));
  });

  it("gives no fold to an empty lane", () => {
    const shut = layout(fiveSteps(), false, new Set(["both/branches/1/steps"]));
    expect(shut.nodes.some((n) => n.kind === "folded")).toBe(false);
  });

  it("lists the steps of a lane with those of its own lanes", () => {
    expect(stepsInside([{ id: "a" }, { id: "b", type: "block@1", steps: [{ id: "c" }] }], "/x")).toEqual(["a", "b", "c"]);
  });

  it("unfolds the lanes around a step that is shown", () => {
    const folded = new Set([branchKey, "other/steps"]);
    expect([...unfoldAround(fiveSteps(), folded, "mail")]).toEqual(["other/steps"]);
    expect(unfoldAround(fiveSteps(), folded, "book")).toBe(folded);
  });

  it("keeps the folds of a workflow in this browser", () => {
    writeFolds("purchase", new Set([branchKey]));
    expect([...readFolds("purchase")]).toEqual([branchKey]);
    writeFolds("purchase", new Set());
    expect(readFolds("purchase").size).toBe(0);
  });

  it("folds and unfolds a lane on the canvas", async () => {
    const user = userEvent.setup();
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    const fold = screen.getAllByRole("button", { name: /einklappen$/ }).find((b) => b.classList.contains("flow-editor-lane-fold"));
    expect(fold).toBeDefined();
    await user.click(fold as HTMLElement);
    const unfold = screen.getByRole("button", { name: /ausklappen, 1 Schritt$/ });
    expect(unfold.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("button", { name: "Aktionen für Mail" })).toBeNull();
    await user.click(unfold);
    expect(screen.getByRole("button", { name: "Aktionen für Mail" })).toBeTruthy();
  });
});

describe("going through the problems", () => {
  const problem = (step: string, nowhere = false): Problem => ({ code: "FLOW-REQUIRED-MISSING", step, field: "to", values: {}, ...(nowhere ? { nowhere: true as const } : {}) });

  it("F8 goes on, Shift+F8 back, nothing else", () => {
    const key = (over: Partial<KeyboardEvent>) => ({ key: "F8", shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, defaultPrevented: false, ...over }) as KeyboardEvent;
    expect(problemStep(key({}))).toBe(1);
    expect(problemStep(key({ shiftKey: true }))).toBe(-1);
    expect(problemStep(key({ ctrlKey: true }))).toBe(0);
    expect(problemStep(key({ key: "F7" }))).toBe(0);
  });

  it("skips a problem that has no place and goes round", () => {
    expect(nextProblem([true, false, true], -1, 1)).toBe(0);
    expect(nextProblem([true, false, true], 0, 1)).toBe(2);
    expect(nextProblem([true, false, true], 2, 1)).toBe(0);
    expect(nextProblem([true, false, true], 0, -1)).toBe(2);
    expect(nextProblem([false], 0, 1)).toBe(-1);
  });

  it("jumps with the keys and the buttons of the list", async () => {
    const user = userEvent.setup();
    const onJump = vi.fn();
    render(<Problems lang="de" problems={[problem("a"), problem("b", true), problem("c")]} onJump={onJump} />);
    await user.keyboard("{F8}");
    expect(onJump).toHaveBeenLastCalledWith(expect.objectContaining({ step: "a" }));
    await user.keyboard("{F8}");
    expect(onJump).toHaveBeenLastCalledWith(expect.objectContaining({ step: "c" }));
    await user.keyboard("{Shift>}{F8}{/Shift}");
    expect(onJump).toHaveBeenLastCalledWith(expect.objectContaining({ step: "a" }));
    const next = screen.getByRole("button", { name: "Nächstes" });
    expect(next.getAttribute("aria-keyshortcuts")).toBe("F8");
    await user.click(next);
    expect(onJump).toHaveBeenLastCalledWith(expect.objectContaining({ step: "c" }));
    expect(screen.getByRole("button", { name: "Voriges" }).getAttribute("aria-keyshortcuts")).toBe("Shift+F8");
  });

  it("offers no way through a single problem", () => {
    render(<Problems lang="de" problems={[problem("a")]} onJump={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Nächstes" })).toBeNull();
  });
});

describe("the head of one line", () => {
  it("keeps the names of its tools for assistive technology and as tooltips", () => {
    render(<Editor lang="de" initial={fiveSteps()} blocks={BLOCKS} onChange={vi.fn()} lockedBy={null} />);
    for (const name of ["Rückgängig", "Wiederholen", "Kompakt", "Code-Ansicht", "Weitere Einstellungen", "Schritt suchen"]) {
      const button = screen.getByRole("button", { name });
      expect(button.classList.contains("flow-editor-tool")).toBe(true);
    }
    expect(screen.getByRole("button", { name: "Rückgängig" }).getAttribute("aria-keyshortcuts")).toBe("Control+Z Meta+Z");
  });

  it("says why the submission waits on a press of its button", async () => {
    const user = userEvent.setup();
    const api = { preview: vi.fn(async () => null), submit: vi.fn(), latest: vi.fn(async () => null), stored: vi.fn(async () => null) } as unknown as SubmitApi;
    const prepare = vi.fn(async () => true);
    render(<EditorSubmit lang="de" csrf="c" workflow="ra1" api={api} current={() => "{}"} prepare={prepare} saves={1} at={() => ({})} blocked="no_draft" />);
    const reason = screen.getByText("Es gibt keinen neuen Entwurf zum Einreichen.");
    expect(reason.hasAttribute("data-told")).toBe(false);
    const submit = screen.getByRole("button", { name: "Zur Prüfung einreichen" });
    expect(submit.getAttribute("title")).toBe("Es gibt keinen neuen Entwurf zum Einreichen.");
    expect(submit.getAttribute("aria-describedby")).toBe(reason.id);
    await user.click(submit);
    expect(reason.hasAttribute("data-told")).toBe(true);
    expect(prepare).not.toHaveBeenCalled();
  });
});
