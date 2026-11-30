// Source-preserving edits (second approach of spike (d)): the Document is used
// only to locate nodes (their source offsets come from the CST); the change is
// applied as a text patch, so every untouched byte, comment and blank line of
// the file stays as it was. The result is parsed again to validate it.
import { Document, isMap, isScalar, isSeq, Scalar, stringify } from "yaml";
import { findStep, load, type Path } from "./doc";

interface Range {
  start: number;
  end: number;
}

const lineStart = (text: string, offset: number) => text.lastIndexOf("\n", offset - 1) + 1;
const lineEnd = (text: string, offset: number) => {
  const i = text.indexOf("\n", offset);
  return i < 0 ? text.length : i + 1;
};

function nodeAt(doc: Document, path: Path) {
  const node = doc.getIn(path, true) as { range?: [number, number, number] } | undefined;
  if (!node?.range) throw new Error(`no source range at ${path.join("/")}`);
  return node;
}

/** Whole lines of a sequence item: its leading comment lines, the item, and a trailing comment on its last line. */
function itemLines(text: string, doc: Document, itemPath: Path): Range {
  const node = nodeAt(doc, itemPath);
  let start = lineStart(text, node.range![0]);
  // Leading full-line comments directly above (no blank line in between) belong to the item.
  for (;;) {
    if (start === 0) break;
    const prev = lineStart(text, start - 1);
    if (/^\s*#/.test(text.slice(prev, start))) start = prev;
    else break;
  }
  const end = lineEnd(text, Math.max(node.range![1] - 1, node.range![0]));
  return { start, end };
}

function itemIndent(text: string, doc: Document, itemPath: Path): string {
  const node = nodeAt(doc, itemPath);
  const ls = lineStart(text, node.range![0]);
  const prefix = text.slice(ls, node.range![0]);
  const m = prefix.match(/^(\s*)-\s*$/);
  if (!m) throw new Error(`item at ${itemPath.join("/")} does not start its line`);
  return m[1]!;
}

function renderScalar(node: Scalar, value: string): string {
  switch (node.type) {
    case "QUOTE_SINGLE":
      return `'${value.replace(/'/g, "''")}'`;
    case "PLAIN":
      if (/^[A-Za-z0-9_./@-]+$/.test(value)) return value;
      return JSON.stringify(value);
    default:
      return JSON.stringify(value);
  }
}

function patched(text: string, range: Range, replacement: string): string {
  const out = text.slice(0, range.start) + replacement + text.slice(range.end);
  load(out); // must still be a valid, strict definition
  return out;
}

export function setScalarText(text: string, path: Path, value: string): string {
  const doc = load(text);
  const node = doc.getIn(path, true);
  if (!isScalar(node) || !node.range) throw new Error(`no scalar at ${path.join("/")}`);
  return patched(text, { start: node.range[0], end: node.range[1] }, renderScalar(node, value));
}

export function renameStepText(text: string, id: string, newId: string): string {
  return setScalarText(text, [...findStep(load(text), id).path, "id"], newId);
}

export function setWhenText(text: string, id: string, expression: string): string {
  return setScalarText(text, [...findStep(load(text), id).path, "when"], expression);
}

export function insertStepText(
  text: string,
  seqPath: Path,
  index: number,
  fields: Record<string, unknown>,
): string {
  const doc = load(text);
  const seq = doc.getIn(seqPath, true);
  if (!isSeq(seq) || seq.items.length === 0) throw new Error("insert needs a non-empty sequence");
  const ref = Math.min(index, seq.items.length - 1);
  const indent = itemIndent(text, doc, [...seqPath, ref]);
  const body = stringify(fields, { lineWidth: 0 }).trimEnd().split("\n");
  const block = body.map((l, i) => (i === 0 ? `${indent}- ${l}` : `${indent}  ${l}`)).join("\n") + "\n";
  const lines = itemLines(text, doc, [...seqPath, ref]);
  const at = index < seq.items.length ? lines.start : lines.end;
  return patched(text, { start: at, end: at }, block);
}

export function moveStepText(text: string, seqPath: Path, from: number, to: number): string {
  const doc = load(text);
  const seq = doc.getIn(seqPath, true);
  if (!isSeq(seq) || !isMap(seq.items[from])) throw new Error("no item to move");
  const src = itemLines(text, doc, [...seqPath, from]);
  const block = text.slice(src.start, src.end);
  const without = text.slice(0, src.start) + text.slice(src.end);
  const doc2 = load(without);
  const seq2 = doc2.getIn(seqPath, true);
  if (!isSeq(seq2)) throw new Error("sequence vanished");
  if (to >= seq2.items.length) {
    const last = itemLines(without, doc2, [...seqPath, seq2.items.length - 1]);
    return patched(without, { start: last.end, end: last.end }, block);
  }
  const dst = itemLines(without, doc2, [...seqPath, to]);
  return patched(without, { start: dst.start, end: dst.start }, block);
}

/** Indentation of the first key of the block map at `mapPath`. */
function mapIndent(text: string, doc: Document, mapPath: Path): string {
  const map = doc.getIn(mapPath, true);
  if (!isMap(map) || map.flow || !map.items.length) throw new Error(`no block map at ${mapPath.join("/")}`);
  const key = map.items[0]!.key as { range?: [number, number, number] };
  const ls = lineStart(text, key.range![0]);
  const prefix = text.slice(ls, key.range![0]);
  return prefix.replace(/-/g, " ").replace(/\S/g, " ");
}

/** Add `key: value` to the end of the block map at `mapPath` (one new line, nothing else moves). */
export function addKeyText(text: string, mapPath: Path, key: string, value: unknown): string {
  const doc = load(text);
  const map = doc.getIn(mapPath, true);
  if (!isMap(map) || !map.range) throw new Error("no map");
  const indent = mapIndent(text, doc, mapPath);
  const rendered = stringify({ [key]: value }, { lineWidth: 0 }).trimEnd().split("\n");
  const block = rendered.map((l) => indent + l).join("\n") + "\n";
  const at = lineEnd(text, Math.max(map.range[1] - 1, map.range[0]));
  return patched(text, { start: at, end: at }, block);
}

/** Set `key` on a step: replace the scalar if present, else add a line. */
export function setStepFieldText(text: string, id: string, key: string, value: unknown): string {
  const doc = load(text);
  const step = findStep(doc, id);
  const map = doc.getIn(step.path, true);
  if (isMap(map) && map.has(key) && typeof value === "string") return setScalarText(text, [...step.path, key], value);
  return addKeyText(text, step.path, key, value);
}

/** Insert into an empty flow sequence such as `steps: []`: the `[]` becomes a block sequence. */
export function insertIntoEmptyText(text: string, seqPath: Path, fields: Record<string, unknown>): string {
  const doc = load(text);
  const seq = doc.getIn(seqPath, true);
  if (!isSeq(seq) || seq.items.length || !seq.range) throw new Error("not an empty sequence");
  const parentPath = seqPath.slice(0, -1);
  const keyIndent = mapIndent(text, doc, parentPath);
  const indent = keyIndent + "  ";
  const body = stringify(fields, { lineWidth: 0 }).trimEnd().split("\n");
  const block = body.map((l, i) => (i === 0 ? `${indent}- ${l}` : `${indent}  ${l}`)).join("\n");
  // Drop the space between the key's colon and `[]` as well.
  let start = seq.range[0];
  while (start > 0 && text[start - 1] === " ") start--;
  return patched(text, { start, end: seq.range[1] }, "\n" + block);
}

export function insertAnywhereText(text: string, seqPath: Path, index: number, fields: Record<string, unknown>): string {
  const seq = load(text).getIn(seqPath, true);
  if (isSeq(seq) && seq.items.length === 0) return insertIntoEmptyText(text, seqPath, fields);
  return insertStepText(text, seqPath, index, fields);
}
