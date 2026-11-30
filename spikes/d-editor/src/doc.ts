// Document model of a definition: the `yaml` library's Document keeps comments
// and blank lines at its nodes, so edits are applied to Document nodes and the
// text is rendered from the same Document. No digest is computed here.
import { Document, isMap, isScalar, isSeq, parseDocument, visit, YAMLMap, YAMLSeq } from "yaml";

export type Path = (string | number)[];

export interface StepRef {
  id: string;
  type: string;
  when?: string;
  path: Path; // path of the step map inside the document
  seqPath: Path; // path of the sequence that holds it
  index: number;
  depth: number;
  children: StepRef[][]; // nested step lists (switch cases, branches, block bodies)
  childSeqPaths: Path[];
}

export const RENDER_OPTIONS = {
  lineWidth: 0, // never re-fold long lines
  minContentWidth: 0,
  flowCollectionPadding: false,
} as const;

export function load(text: string): Document {
  const doc = parseDocument(text, { uniqueKeys: true, prettyErrors: true, keepSourceTokens: true });
  if (doc.errors.length) throw new Error(doc.errors.map((e) => e.message).join("; "));
  visit(doc, {
    Alias() {
      throw new Error("aliases are not allowed");
    },
    Node(_, node) {
      if ("anchor" in node && node.anchor) throw new Error(`anchor &${node.anchor} is not allowed`);
    },
  });
  return doc;
}

export function save(doc: Document): string {
  return doc.toString(RENDER_OPTIONS);
}

const NESTED: [string, string | null][] = [
  ["steps", null],
  ["catch", null],
  ["cases", "steps"],
  ["branches", "steps"],
];

export function steps(doc: Document): StepRef[] {
  return readSeq(doc, ["spec", "steps"], 0);
}

function readSeq(doc: Document, seqPath: Path, depth: number): StepRef[] {
  const seq = doc.getIn(seqPath, true);
  if (!isSeq(seq)) return [];
  return seq.items.map((item, index) => {
    const path = [...seqPath, index];
    const map = item as YAMLMap;
    const children: StepRef[][] = [];
    const childSeqPaths: Path[] = [];
    for (const [key, inner] of NESTED) {
      const value = map.get(key, true);
      if (!isSeq(value)) continue;
      if (inner === null) {
        childSeqPaths.push([...path, key]);
        children.push(readSeq(doc, [...path, key], depth + 1));
      } else {
        value.items.forEach((_, i) => {
          childSeqPaths.push([...path, key, i, inner]);
          children.push(readSeq(doc, [...path, key, i, inner], depth + 1));
        });
      }
    }
    return {
      id: String(map.get("id")),
      type: String(map.get("type")),
      when: map.has("when") ? String(map.get("when")) : undefined,
      path,
      seqPath,
      index,
      depth,
      children,
      childSeqPaths,
    };
  });
}

export function flatten(list: StepRef[]): StepRef[] {
  return list.flatMap((s) => [s, ...s.children.flatMap(flatten)]);
}

export function findStep(doc: Document, id: string): StepRef {
  const hit = flatten(steps(doc)).find((s) => s.id === id);
  if (!hit) throw new Error(`step ${id} not found`);
  return hit;
}

function seqAt(doc: Document, path: Path): YAMLSeq {
  const seq = doc.getIn(path, true);
  if (!isSeq(seq)) throw new Error(`no sequence at ${path.join("/")}`);
  return seq;
}

/** Insert a new step map `{id, type, ...fields}` at `index` of the sequence at `seqPath`. */
export function insertStep(
  doc: Document,
  seqPath: Path,
  index: number,
  fields: Record<string, unknown>,
): void {
  const seq = seqAt(doc, seqPath);
  const node = doc.createNode(fields) as YAMLMap;
  seq.items.splice(index, 0, node);
}

/** Move a step inside its sequence; the node keeps its comments. */
export function moveStep(doc: Document, seqPath: Path, from: number, to: number): void {
  const seq = seqAt(doc, seqPath);
  const [node] = seq.items.splice(from, 1);
  seq.items.splice(to, 0, node);
}

/** Change a scalar in place so that quoting style and comments stay attached. */
export function setScalar(doc: Document, path: Path, value: string): void {
  const node = doc.getIn(path, true);
  if (isScalar(node)) {
    node.value = value;
    return;
  }
  doc.setIn(path, value);
}

export function renameStep(doc: Document, id: string, newId: string): void {
  setScalar(doc, [...findStep(doc, id).path, "id"], newId);
}

export function setWhen(doc: Document, id: string, expression: string): void {
  const step = findStep(doc, id);
  const map = doc.getIn(step.path, true);
  if (isMap(map) && map.has("when")) setScalar(doc, [...step.path, "when"], expression);
  else doc.setIn([...step.path, "when"], expression);
}

/** Line range [start, end) of the node at `path` in `text` rendered from `doc`. */
export function lineRange(doc: Document, path: Path, text: string): [number, number] {
  const node = doc.getIn(path, true) as { range?: [number, number, number] } | undefined;
  if (!node?.range) throw new Error(`no source range for ${path.join("/")}`);
  const lineOf = (offset: number) => text.slice(0, offset).split("\n").length - 1;
  return [lineOf(node.range[0]), lineOf(Math.max(node.range[1] - 1, node.range[0])) + 1];
}
