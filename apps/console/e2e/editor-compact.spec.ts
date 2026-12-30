// The compact editor in the browser (ADR 0223, feedback 2026-12-29 round 2):
// it differs at a glance. Steps are slim lines, the canvas needs far less
// height, and the settings of a step put their labels left of the fields.
import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

async function insert(page: Page, point: string, block: string): Promise<void> {
  await page.getByRole("button", { name: point }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: block, exact: true }).click();
  const side = page.locator(".flow-editor-side");
  await expect(side).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(side).toBeHidden();
}

/** Height of the step cards as laid out (independent of the zoom of the canvas). */
async function cardHeights(page: Page): Promise<number[]> {
  return page.locator(".react-flow__node-step").evaluateAll((nodes) => nodes.map((n) => (n as HTMLElement).offsetHeight));
}

test("the compact editor draws slim lines and puts the labels beside the fields", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await signIn(page, "/workflows");
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill("Kompakt im Browser");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
  const accounts = page.getByLabel("Dienstkonto", { exact: true });
  if ((await accounts.count()) > 0) {
    await accounts.selectOption("svc-flow-office");
  }
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();
  await insert(page, "Auslöser einfügen", "Formular");
  await insert(page, "Schritt nach Formular einfügen", "Freigabe");
  await insert(page, "Schritt nach Freigabe einfügen", "Dokument ablegen");

  const plain = await cardHeights(page);
  await page.screenshot({ path: "test-results/compact-off.png" });
  await page.getByRole("button", { name: "Kompakt" }).click();
  await expect(page.locator(".flow-editor[data-compact]")).toHaveCount(1);
  await expect.poll(async () => Math.max(...(await cardHeights(page))), "height of a compact card").toBeLessThanOrEqual(32);
  expect(Math.max(...(await cardHeights(page)))).toBeLessThan(Math.min(...plain) * 0.65);
  await page.screenshot({ path: "test-results/compact-on.png" });

  await page.getByRole("button", { name: "Aktionen für Freigabe" }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  const form = page.getByRole("form", { name: "Einstellungen für Freigabe" });
  await expect(form).toBeVisible();
  // The label stands left of its field, on the same line.
  const field = form.locator(".flow-focus-main .pk-field").filter({ has: page.locator("input, select, textarea") }).first();
  const label = (await field.locator("label").first().boundingBox())!;
  const control = (await field.locator("input, select, textarea").first().boundingBox())!;
  expect(label.x + label.width, "label left of the field").toBeLessThanOrEqual(control.x + 1);
  expect(Math.abs(label.y - control.y), "label on the line of the field").toBeLessThan(control.height);
  // "Pflichtfeld" gives way to an asterisk after the label.
  for (const note of await form.locator(".flow-editor-required").all()) {
    await expect(note).toBeHidden();
  }
  await page.screenshot({ path: "test-results/compact-form.png" });
});
