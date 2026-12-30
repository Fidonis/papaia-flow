import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Editor } from "../../src/editor/Editor";
import { offsetOf, parseSource, sourceOf } from "../../src/editor/SourceView";
import type { Definition } from "../../src/editor/structure";
import { BLOCKS, fiveSteps } from "./fixtures";

afterEach(cleanup);

function open(initial: Definition, lockedBy: string | null = null) {
  const onChange = vi.fn<(definition: Definition) => void>();
  render(<Editor lang="de" initial={initial} blocks={BLOCKS} onChange={onChange} lockedBy={lockedBy} />);
  return { onChange };
}

function area(): HTMLTextAreaElement {
  return screen.getByRole("textbox", { name: "Definition als Text" }) as HTMLTextAreaElement;
}

describe("reading the text of the source view", () => {
  it("reads an object and refuses anything else", () => {
    expect(parseSource('{"a": 1}')).toEqual({ kind: "ok", definition: { a: 1 } });
    expect(parseSource("[1]")).toEqual({ kind: "not-object" });
    expect(parseSource("null")).toEqual({ kind: "not-object" });
  });

  it("names the line and column of a syntax error", () => {
    const found = parseSource('{\n  "a": 1,\n  "b": \n}');
    expect(found.kind).toBe("invalid");
    if (found.kind === "invalid") {
      expect(found.line).toBe(4);
      expect(found.column).toBeGreaterThan(0);
    }
  });

  it("writes JSON with two spaces and a final line break", () => {
    expect(sourceOf({ a: [1] })).toBe('{\n  "a": [\n    1\n  ]\n}\n');
  });
});

describe("the source view of the editor", () => {
  it("takes a text with an unknown block but says it has problems, never that it went well", () => {
    const initial = fiveSteps();
    open(initial);
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    const spec = initial.spec as { steps: Record<string, unknown>[] };
    const broken = { ...initial, spec: { ...spec, steps: [...spec.steps, { id: "weird", type: "gibtsnicht@1" }] } };
    fireEvent.change(area(), { target: { value: JSON.stringify(broken) } });
    fireEvent.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(screen.queryByText("Text in den Entwurf übernommen.")).toBeNull();
    expect(screen.getByText("Text übernommen. Der Entwurf hat noch Probleme; sie stehen unter dem Text unter „Probleme“.")).toBeTruthy();
  });

  it("shows the draft as text and puts a changed text into it, which undo takes back", () => {
    const initial = fiveSteps();
    const { onChange } = open(initial);
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    expect(screen.getByRole("button", { name: "Code-Ansicht" }).getAttribute("aria-pressed")).toBe("true");
    expect(JSON.parse(area().value)).toEqual(initial);
    const apply = screen.getByRole("button", { name: "Übernehmen" });
    expect(apply).toHaveProperty("disabled", true);

    const changed = { ...initial, metadata: { ...(initial.metadata as object), title: "Neu" } };
    fireEvent.change(area(), { target: { value: JSON.stringify(changed) } });
    fireEvent.click(apply);
    expect(onChange).toHaveBeenLastCalledWith(changed);
    // The five steps of the fixture miss required fields: the text is taken, its problems named.
    expect(screen.getByText(/^Text übernommen\. Der Entwurf hat noch Probleme/)).toBeTruthy();
    // The text shows the draft as it is now.
    expect(JSON.parse(area().value)).toEqual(changed);

    fireEvent.click(screen.getByRole("button", { name: "Rückgängig" }));
    expect(onChange).toHaveBeenLastCalledWith(initial);
    expect(JSON.parse(area().value)).toEqual(initial);
  });

  it("keeps the draft and names the place of an error in the text", () => {
    const { onChange } = open(fiveSteps());
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    fireEvent.change(area(), { target: { value: '{\n  "spec": \n}' } });
    fireEvent.click(screen.getByRole("button", { name: "Übernehmen" }));
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByText(/kein gültiges JSON: Zeile 3/)).toBeTruthy();
    expect(area().getAttribute("aria-invalid")).toBe("true");
    // The line numbers stand beside the text, and the caret goes to the error.
    expect(document.querySelector(".flow-source-lines")?.textContent).toBe("1\n2\n3");
    fireEvent.click(screen.getByRole("button", { name: "Zur Fehlerstelle" }));
    expect(document.activeElement).toBe(area());
    const parsed = parseSource('{\n  "spec": \n}');
    expect(parsed.kind === "invalid" ? area().selectionStart : -1).toBe(parsed.kind === "invalid" ? offsetOf(area().value, parsed.line, parsed.column) : 0);
    expect(offsetOf("ab\ncd\nef", 3, 2)).toBe(7);
    fireEvent.click(screen.getByRole("button", { name: "Verwerfen" }));
    expect(area().getAttribute("aria-invalid")).toBe("false");
  });

  it("applies with Ctrl+Enter", () => {
    const initial = fiveSteps();
    const { onChange } = open(initial);
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    const changed = { ...initial, metadata: { ...(initial.metadata as object), title: "Taste" } };
    fireEvent.change(area(), { target: { value: JSON.stringify(changed) } });
    fireEvent.keyDown(area(), { key: "Enter", ctrlKey: true });
    expect(onChange).toHaveBeenLastCalledWith(changed);
  });

  it("only reads while another person edits the draft", () => {
    open(fiveSteps(), "Ben");
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    expect(area().readOnly).toBe(true);
    expect(screen.queryByRole("button", { name: "Übernehmen" })).toBeNull();
    expect(screen.getByRole("button", { name: "Herunterladen" })).toBeTruthy();
  });

  it("keeps the compact choice while the source is open and after it", () => {
    window.localStorage.removeItem("flow.editor.compact");
    open(fiveSteps());
    fireEvent.click(screen.getByRole("button", { name: "Kompakt" }));
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    expect(screen.getByRole("textbox", { name: "Definition als Text" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Kompakt" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "Code-Ansicht" }));
    expect(screen.queryByRole("textbox", { name: "Definition als Text" })).toBeNull();
    expect(document.querySelector(".flow-editor")?.hasAttribute("data-compact")).toBe(true);
    window.localStorage.removeItem("flow.editor.compact");
  });
});
