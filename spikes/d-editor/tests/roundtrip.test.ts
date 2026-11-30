// Spike (d) rows 1-3: round trip without change (digest, comments) and the diff
// after each of four edits, for both approaches:
//   "document": edit Document nodes, render the whole Document again;
//   "source":   locate nodes via the Document, patch the source text (src/textedit.ts).
// Raw results are written to docs/m0/raw/d/roundtrip.json.
import { readFileSync, readdirSync, writeFileSync, mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import {
  flatten as flattenAll, findStep, insertStep, load, moveStep, renameStep, save, setScalar, steps, type Path,
} from "../src/doc";
import { lineDiff } from "../src/linediff";
import { insertStepText, moveStepText, renameStepText, setScalarText } from "../src/textedit";
import { comments, compare, digest } from "./api";

const CORPUS = resolve(import.meta.dirname, "../corpus");
const RAW = resolve(import.meta.dirname, "../../../docs/m0/raw/d");
const files = readdirSync(CORPUS).filter((f) => f.endsWith(".yaml")).sort();
const results: Record<string, unknown> = { unchanged: {}, edits: {} };

describe("row 1+2: round trip without change", () => {
  for (const file of files) {
    it(file, async () => {
      const original = readFileSync(resolve(CORPUS, file), "utf8");
      const doc = load(original);
      steps(doc); // build the editor model, as the editor does
      const documentSaved = save(doc);
      const sourceSaved = original; // source approach: no edit, no re-render
      const d = await compare(original, documentSaved);
      const s = await compare(original, sourceSaved);
      (results.unchanged as Record<string, unknown>)[file] = {
        document: { text_identical: documentSaved === original, ...d },
        source: { text_identical: sourceSaved === original, ...s },
      };
      expect(s.digest_saved).toBe(s.digest_original);
      expect(s.comments.equal).toBe(true);
    });
  }
});

interface Edit {
  name: "insert" | "move" | "rename" | "expression";
  doc: (text: string) => string;
  src: (text: string) => string;
  /** id of the step whose block may change; the insert adds "inserted". */
  block: string;
}

function editsFor(file: string, text: string): Edit[] {
  const doc = load(text);
  const top = steps(doc);
  const idx = (id: string) => top.findIndex((s) => s.id === id);
  const viaDoc = (fn: (d: ReturnType<typeof load>) => void) => (t: string) => {
    const d = load(t);
    fn(d);
    return save(d);
  };
  const seq: Path = ["spec", "steps"];
  const specs: Record<string, () => { insertAt: number; move: number[]; rename: string; exprPath: Path; exprStep: string }> = {
    "r1.yaml": () => ({ insertAt: idx("lookup"), move: [idx("feedback"), idx("send")], rename: "feedback",
      exprPath: [...findStep(doc, "send").path, "when"], exprStep: "send" }),
    "x1.yaml": () => ({ insertAt: 2, move: [idx("tell"), 1], rename: "tell",
      exprPath: [...findStep(doc, "gate").path, "rules", 0], exprStep: "gate" }),
    "big-500.yaml": () => ({ insertAt: 250, move: [10, 400], rename: "s7",
      exprPath: [...findStep(doc, "s50").path, "cases", 0, "when"], exprStep: "s50" }),
  };
  // Synthetic corpus: generic edits on the top-level sequence.
  const generic = () => {
    const withWhen = flattenAll(top).find((s) => s.when !== undefined) ?? top[0]!;
    return {
      insertAt: Math.min(1, top.length), move: [0, top.length - 1], rename: top[0]!.id,
      exprPath: [...withWhen.path, withWhen.when !== undefined ? "when" : "id"] as Path,
      exprStep: withWhen.id,
    };
  };
  const spec = (specs[file] ?? generic)();
  const newStep = { id: "inserted", type: "log@1", text: "inserted step" };
  const moved = top[spec.move[0]!]!.id;
  const newExpr = "${steps.classify.output.intent == 'offer'}";
  const all: Edit[] = [
    { name: "insert", block: "inserted",
      doc: viaDoc((d) => insertStep(d, seq, spec.insertAt, newStep)),
      src: (t) => insertStepText(t, seq, spec.insertAt, newStep) },
    { name: "move", block: moved,
      doc: viaDoc((d) => moveStep(d, seq, spec.move[0]!, spec.move[1]!)),
      src: (t) => moveStepText(t, seq, spec.move[0]!, spec.move[1]!) },
    { name: "rename", block: `${spec.rename}-renamed`,
      doc: viaDoc((d) => renameStep(d, spec.rename, `${spec.rename}-renamed`)),
      src: (t) => renameStepText(t, spec.rename, `${spec.rename}-renamed`) },
    { name: "expression", block: spec.exprStep,
      doc: viaDoc((d) => setScalar(d, spec.exprPath, newExpr)),
      src: (t) => setScalarText(t, spec.exprPath, newExpr) },
  ];
  // A move needs two items; an expression edit needs a step with `when`.
  return all.filter((e) => (e.name !== "move" || top.length > 1)
    && (e.name !== "expression" || spec.exprPath.at(-1) === "when" || specs[file] !== undefined));
}

/** Line numbers (0-based) of the top-level or nested step block with this id. */
function blockLines(text: string, id: string): Set<number> {
  const doc = load(text);
  const step = findStep(doc, id);
  const node = doc.getIn(step.path, true) as { range: [number, number, number] };
  const lineOf = (o: number) => text.slice(0, o).split("\n").length - 1;
  let first = lineOf(node.range[0]);
  const lines = text.split("\n");
  while (first > 0 && /^\s*#/.test(lines[first - 1]!)) first--; // leading comments belong to it
  const last = lineOf(Math.max(node.range[1] - 1, node.range[0]));
  return new Set(Array.from({ length: last - first + 1 }, (_, i) => first + i));
}

function locality(original: string, edited: string, edit: Edit) {
  const diff = lineDiff(original, edited);
  const oldBlock = edit.name === "insert" ? new Set<number>() : blockLines(original, edit.name === "rename" ? edit.block.replace(/-renamed$/, "") : edit.block);
  const newBlock = blockLines(edited, edit.block);
  const outsideOld = diff.removed.filter((l) => !oldBlock.has(l));
  const outsideNew = diff.added.filter((l) => !newBlock.has(l));
  // A move is only "local" if removing the moved block from both texts leaves them equal.
  let moveOnly: boolean | undefined;
  if (edit.name === "move") {
    const strip = (t: string, block: Set<number>) => t.split("\n").filter((_, i) => !block.has(i)).join("\n");
    moveOnly = strip(original, oldBlock) === strip(edited, newBlock);
  }
  return {
    removed: diff.removed.length,
    added: diff.added.length,
    removed_outside_block: outsideOld.length,
    added_outside_block: outsideNew.length,
    move_only: moveOnly,
    local: edit.name === "move" ? moveOnly === true : outsideOld.length + outsideNew.length === 0,
  };
}

describe("row 3: diff after one edit only touches the edited block", () => {
  for (const file of files) {
    for (const edit of editsFor(file, readFileSync(resolve(CORPUS, file), "utf8"))) {
      it(`${file} ${edit.name}`, async () => {
        const original = readFileSync(resolve(CORPUS, file), "utf8");
        const byDoc = edit.doc(original);
        const bySrc = edit.src(original);
        const sameMeaning = (await digest(byDoc)) === (await digest(bySrc));
        const before = (await comments(original)).map((c) => c[0]).sort();
        const afterSrc = (await comments(bySrc)).map((c) => c[0]).sort();
        const afterDoc = (await comments(byDoc)).map((c) => c[0]).sort();
        // Scalar edits must keep every comment at the same node path.
        const attachmentKept = edit.name === "rename" || edit.name === "expression"
          ? (await compare(original, bySrc)).comments.equal : undefined;
        const entry = {
          comment_attachment_kept_source: attachmentKept,
          digest_changed: (await digest(original)) !== (await digest(bySrc)),
          same_digest_document_vs_source: sameMeaning,
          comment_texts_kept: { document: JSON.stringify(before) === JSON.stringify(afterDoc),
            source: JSON.stringify(before) === JSON.stringify(afterSrc) },
          document: locality(original, byDoc, edit),
          source: locality(original, bySrc, edit),
        };
        ((results.edits as Record<string, unknown>)[file] ??= {}) as Record<string, unknown>;
        ((results.edits as Record<string, Record<string, unknown>>)[file]!)[edit.name] = entry;
        expect(sameMeaning).toBe(true);
        expect(entry.comment_texts_kept.source).toBe(true);
        expect(entry.source.local).toBe(true);
        if (attachmentKept !== undefined) expect(attachmentKept).toBe(true);
      });
    }
  }
});

afterAll(() => {
  mkdirSync(RAW, { recursive: true });
  writeFileSync(resolve(RAW, "roundtrip.json"), JSON.stringify(results, null, 2) + "\n");
});
