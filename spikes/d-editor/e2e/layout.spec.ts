// Spike (d) row 5 in the browser: derive + dagre layout of the 500-step corpus
// file inside the editor, and the time until all 500 steps are in the DOM.
import { writeFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

test("layout of 500 steps in the browser", async ({ page, browserName }) => {
  const runs: { layout_ms: number; load_to_500_nodes_ms: number }[] = [];
  for (let i = 0; i < 5; i++) {
    const t0 = Date.now();
    await page.goto("/?file=big-500");
    await expect(page.locator(".react-flow__node")).toHaveCount(500, { timeout: 30000 });
    const loadMs = Date.now() - t0;
    const layoutMs = await page.evaluate(() => (window as unknown as { lastLayoutMs: number }).lastLayoutMs);
    runs.push({ layout_ms: layoutMs, load_to_500_nodes_ms: loadMs });
  }
  const version = page.context().browser()?.version();
  writeFileSync(
    new URL("../../../docs/m0/raw/d/layout-browser.json", import.meta.url),
    JSON.stringify({ browser: `${browserName} ${version}`, runs }, null, 2) + "\n",
  );
  for (const r of runs) expect(r.layout_ms).toBeLessThanOrEqual(1000);
});
