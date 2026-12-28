import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fitting, needOf } from "../../src/editor/fitting";
import { Palette } from "../../src/editor/Palette";
import type { BlockChoice, Definition } from "../../src/editor/structure";

afterEach(cleanup);

const FILE = { type: "object", required: ["ref"], properties: { ref: { type: "string" }, sha256: { type: "string" } } };
const MANUAL: BlockChoice = { type: "manual@1", kind: "trigger", name: "Manuell" };
const NEW_FILE: BlockChoice = { type: "files/new_file@1", kind: "trigger", name: "Neue Datei", output: { type: "object", properties: { path: { type: "string" } } } };
const READ_FILE: BlockChoice = { type: "files/read_file@1", kind: "step", name: "Datei lesen", effect: "read", schema: { type: "object", properties: { path: { type: "string" } } }, output: { type: "object", properties: { artifact: FILE } } };
const PDF: BlockChoice = { type: "docs/pdf_text@1", kind: "step", name: "PDF lesen", effect: "read", schema: { type: "object", properties: { artifact: FILE, content: { type: "string" } } } };
const XML: BlockChoice = { type: "docs/xml_read@1", kind: "step", name: "XML lesen", effect: "read", schema: { type: "object", properties: { artifact: FILE, text: { type: "string" } } } };
const WRITE: BlockChoice = { type: "files/write_file@1", kind: "step", name: "Datei schreiben", effect: "write", schema: { type: "object", properties: { artifact: FILE, text: { type: "string" }, path: { type: "string" } } } };
const SET: BlockChoice = { type: "set@1", kind: "step", name: "Wert setzen" };
const BLOCKS = [MANUAL, NEW_FILE, READ_FILE, PDF, XML, WRITE, SET];

function draft(trigger: string, ...steps: string[]): Definition {
  return { spec: { triggers: [{ id: "start", type: trigger }], steps: steps.map((type, i) => ({ id: `s${i + 1}`, type })) } };
}

const names = (blocks: readonly BlockChoice[]) => blocks.map((b) => b.name);

describe("which blocks fit the workflow as it stands", () => {
  it("reads the need of a block from the catalogue", () => {
    expect(needOf(PDF)).toBe("file");
    expect(needOf(XML)).toBe("data");
    // Writing a file, reading by a path and a block without settings stand anywhere.
    expect([WRITE, READ_FILE, SET, MANUAL].map(needOf)).toEqual([null, null, null, null]);
  });

  it("keeps file and data blocks for later in an empty workflow", () => {
    const { now, later } = fitting(BLOCKS, draft("manual@1"));
    expect(names(now)).toEqual(["Manuell", "Neue Datei", "Datei lesen", "Datei schreiben", "Wert setzen"]);
    expect(later.map((l) => [l.block.name, l.need])).toEqual([["PDF lesen", "file"], ["XML lesen", "data"]]);
  });

  it("offers a data block once a trigger or a step brings data, a file block once one brings a file", () => {
    // The path of a new file is data, no file yet.
    expect(fitting(BLOCKS, draft("files/new_file@1")).later.map((l) => l.block.name)).toEqual(["PDF lesen"]);
    expect(fitting(BLOCKS, draft("manual@1", "set@1")).later.map((l) => l.block.name)).toEqual(["PDF lesen"]);
    expect(fitting(BLOCKS, draft("manual@1", "files/read_file@1")).later).toEqual([]);
    // A start form with a field brings data.
    const form: Definition = { spec: { triggers: [{ id: "start", type: "manual@1", input_schema: { type: "object", properties: { note: { type: "string" } } } }], steps: [] } };
    expect(fitting(BLOCKS, form).later.map((l) => l.block.name)).toEqual(["PDF lesen"]);
  });
});

describe("the palette lists what does not fit yet below the rest", () => {
  it("says what is missing and still lets the block be taken", () => {
    const onPick = vi.fn();
    const { now, later } = fitting(BLOCKS, draft("manual@1"));
    render(<Palette lang="de" blocks={now} later={later} hidden={[]} onPick={onPick} />);
    const more = screen.getByText("Weitere Bausteine (2)").closest("details") as HTMLDetailsElement;
    expect(more.open).toBe(false);
    expect(within(more).getByText(/Diese Bausteine lesen eine Datei. Bisher bringt kein Auslöser und kein Schritt/)).toBeTruthy();
    expect(within(more).getByText(/verarbeiten Daten aus einem früheren Schritt/)).toBeTruthy();
    fireEvent.click(within(more).getByText("PDF lesen"));
    expect(onPick).toHaveBeenCalledWith(PDF);
    // The search finds such a block too and opens the list.
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "xml" } });
    expect(screen.getByText("Weitere Bausteine (1)")).toBeTruthy();
    expect(more.open).toBe(true);
    expect(screen.queryByText("Keine Bausteine gefunden.")).toBeNull();
  });

  it("shows no such list when everything fits", () => {
    const { now, later } = fitting(BLOCKS, draft("manual@1", "files/read_file@1"));
    render(<Palette lang="de" blocks={now} later={later} hidden={[]} onPick={() => undefined} />);
    expect(screen.queryByText(/Weitere Bausteine/)).toBeNull();
    expect(screen.getByText("PDF lesen")).toBeTruthy();
  });
});
