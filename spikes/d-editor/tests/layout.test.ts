// Spike (d) row 5: computed layout for 500 steps within 1 s (Node; the browser
// measurement is in e2e/layout.spec.ts). Raw timings: docs/m0/raw/d/layout-node.json.
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { performance } from "node:perf_hooks";
import { expect, it } from "vitest";
import { flatten, load, steps } from "../src/doc";
import { derive, layout } from "../src/graph";

it("layout of 500 steps", () => {
  const text = readFileSync(resolve(import.meta.dirname, "../corpus/big-500.yaml"), "utf8");
  const runs: { parse_model_ms: number; derive_ms: number; layout_ms: number; total_ms: number }[] = [];
  let counts = { nodes: 0, edges: 0 };
  for (let i = 0; i < 25; i++) {
    const t0 = performance.now();
    const model = steps(load(text));
    const t1 = performance.now();
    const g = derive(model);
    const t2 = performance.now();
    const placed = layout(g.nodes, g.edges);
    const t3 = performance.now();
    counts = { nodes: placed.length, edges: g.edges.length };
    expect(flatten(model)).toHaveLength(500);
    runs.push({ parse_model_ms: t1 - t0, derive_ms: t2 - t1, layout_ms: t3 - t2, total_ms: t3 - t0 });
  }
  const sorted = (k: keyof (typeof runs)[number]) => runs.map((r) => r[k]).sort((a, b) => a - b);
  const summary = {
    runtime: `node ${process.version}`, runs: runs.length, ...counts,
    layout_ms: { median: sorted("layout_ms")[12], max: sorted("layout_ms").at(-1) },
    total_ms: { median: sorted("total_ms")[12], max: sorted("total_ms").at(-1) },
    note: "first run includes JIT warm-up",
    raw: runs,
  };
  writeFileSync(resolve(import.meta.dirname, "../../../docs/m0/raw/d/layout-node.json"), JSON.stringify(summary, null, 2) + "\n");
  expect(summary.total_ms.max!).toBeLessThanOrEqual(1000);
});
