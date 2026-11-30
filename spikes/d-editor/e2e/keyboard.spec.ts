// Spike (d) row 4 (FA-28): R1 up to and including the `switch` built with the
// keyboard only. The test never uses the mouse; every input is page.keyboard.
import { expect, test } from "@playwright/test";
import { parse } from "yaml";

test("R1 up to the switch, keyboard only", async ({ page }) => {
  await page.goto("/?file=empty");
  // Reach the editor pane by Tab from the page start, as a keyboard user would.
  await page.keyboard.press("Tab");
  await expect(page.getByTestId("pane")).toBeFocused();
  const k = page.keyboard;

  // Trigger mail-in.
  await k.press("t");
  await k.type("mail/received@1");
  await k.press("Tab");
  await k.type("mail-in");
  await k.press("Tab");
  await k.type("sales-mailbox");
  await k.press("Enter");
  await expect(page.getByTestId("status")).toHaveText("trigger mail-in added");
  await expect(page.getByTestId("pane")).toBeFocused(); // the app returns focus to the pane

  // Step classify (llm@1): insert menu, type list, id.
  await k.press("a");
  await k.press("Enter"); // llm@1 is the first entry
  await k.type("classify");
  await k.press("Enter");
  await expect(page.getByTestId("status")).toHaveText("inserted classify");
  await expect(page.locator('.react-flow__node[data-id="classify"]')).toBeFocused();

  // Field system prompt on classify.
  await k.press("f");
  await k.type("system");
  await k.press("Tab");
  await k.type("Classify the request. Answer only in the schema.");
  await k.press("Enter");
  await expect(page.locator('.react-flow__node[data-id="classify"]')).toBeFocused();

  // Step route (switch@1) after classify, then its first case condition.
  await k.press("a");
  await k.press("ArrowDown");
  await k.press("Enter");
  await k.type("route");
  await k.press("Enter");
  await k.type("${steps.classify.output.intent == 'spam'}");
  await k.press("Enter");
  await expect(page.locator('.react-flow__node[data-id="route"]')).toBeFocused();

  // archive (mail/move@1) inside the first case of route.
  await k.press("a");
  await k.press("ArrowDown");
  await k.press("ArrowDown");
  await k.press("Enter");
  await k.type("archive");
  await k.press("Tab");
  await k.press("ArrowDown"); // position: inside route, list 1
  await k.press("Enter");
  await expect(page.locator('.react-flow__node[data-id="archive"]')).toBeFocused();

  // stop (end@1) after archive, inside the case.
  await k.press("a");
  for (let i = 0; i < 4; i++) await k.press("ArrowDown");
  await k.press("Enter");
  await k.type("stop");
  await k.press("Enter");
  await expect(page.locator('.react-flow__node[data-id="stop"]')).toBeFocused();

  // Navigate back to classify with Shift+Tab and rename nothing; save.
  await k.press("Control+s");
  await expect(page.getByTestId("digest")).toHaveText(/^sha256:[0-9a-f]{64}$/);

  const text = await page.getByTestId("text").inputValue();
  const def = parse(text) as {
    spec: { triggers: { id: string; type: string }[]; steps: { id: string; type: string; system?: string; cases?: { when: string; steps: { id: string; type: string }[] }[] }[] };
  };
  expect(def.spec.triggers[0]).toMatchObject({ id: "mail-in", type: "mail/received@1", connection: "sales-mailbox" });
  expect(def.spec.steps.map((s) => s.id)).toEqual(["classify", "route"]);
  expect(def.spec.steps[0]!.system).toContain("Classify");
  expect(def.spec.steps[1]!.cases![0]!.when).toBe("${steps.classify.output.intent == 'spam'}");
  expect(def.spec.steps[1]!.cases![0]!.steps.map((s) => [s.id, s.type])).toEqual([
    ["archive", "mail/move@1"],
    ["stop", "end@1"],
  ]);
  await test.info().attach("definition.yaml", { body: text, contentType: "text/yaml" });
  const fs = await import("node:fs");
  fs.writeFileSync(new URL("../../../docs/m0/raw/d/keyboard-r1.yaml", import.meta.url), text);
});
