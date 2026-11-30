// Quick probe: plain load/save identity per corpus file with the yaml library.
import { readFileSync, readdirSync } from "node:fs";
import { parseDocument } from "yaml";
const dir = new URL("../corpus/", import.meta.url);
for (const f of readdirSync(dir).sort()) {
  const t = readFileSync(new URL(f, dir), "utf8");
  const out = parseDocument(t, { keepSourceTokens: true }).toString({ lineWidth: 0, minContentWidth: 0, flowCollectionPadding: false });
  const a = t.split("\n"), b = out.split("\n");
  const diff = a.map((l, i) => (l !== b[i] ? i + 1 : 0)).filter(Boolean);
  console.log(f, out === t ? "IDENTICAL" : `differs, first lines ${diff.slice(0, 5)}`);
}
