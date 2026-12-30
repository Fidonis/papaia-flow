// RA1 in the browser (FLO-04-A1, FLO-05-A2 in part; FL-04 no. 14; ADR 0166):
// Anna opens the editor from the library, creates a workflow, builds a trigger
// and three steps at insert points, names a step in its form, the draft is
// saved and reopens as it was. The API behind the gateway is the stand-in of
// e2e/server.py; flow-api's own checks of the save are its database tests.
import { expect, test, type Page } from "@playwright/test";

/** A picked block opens its settings; the test goes on in the canvas. */
async function closeSettings(page: Page): Promise<void> {
  const side = page.locator(".flow-editor-side");
  await expect(side).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(side).toBeHidden();
}

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

async function insert(page: Page, point: string, block: string): Promise<void> {
  await page.getByRole("button", { name: point }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: block }).click();
  await closeSettings(page);
}

test("RA1: Anna creates, configures, saves and reopens a workflow in the editor", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, "/workflows");
  await expect(page.getByRole("heading", { level: 1, name: "Abläufe" })).toBeVisible();
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await expect(page).toHaveURL(/\/workflows\/new$/);

  await page.getByLabel("Titel", { exact: true }).fill("Urlaubsantrag RA1");
  await expect(page.getByLabel("Kurzname", { exact: true })).toHaveValue("urlaubsantrag-ra1");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  await insert(page, "Auslöser einfügen", "Formular");
  await insert(page, "Schritt nach Formular einfügen", "Freigabe");
  await insert(page, "Schritt nach Freigabe einfügen", "Benachrichtigen");
  await insert(page, "Schritt nach Benachrichtigen einfügen", "Werte setzen");
  await expect(page.getByText(/^Gespeichert /)).toBeVisible({ timeout: 5000 });
  await expect(page).toHaveURL(/\/workflows\/urlaubsantrag-ra1\/edit$/);

  // Configure: the last step gets its name in its form.
  await page.getByRole("button", { name: "Aktionen für Werte setzen" }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  await page.getByLabel("Bezeichnung", { exact: true }).fill("Ergebnis festhalten");
  const saved = page.waitForResponse((r) => r.request().method() === "PUT" && r.url().endsWith("/workflows/urlaubsantrag-ra1/draft"));
  await page.getByRole("button", { name: "Übernehmen" }).click();
  expect((await saved).status()).toBe(200);
  await expect(page.getByText(/^Gespeichert /)).toBeVisible();

  // Reopen: the same workflow, its steps in the order they were inserted.
  await page.reload();
  await expect(page.getByRole("button", { name: "Aktionen für Ergebnis festhalten" })).toBeVisible();
  await page.getByRole("button", { name: "Gliederung", exact: true }).click();
  const outline = page.getByRole("region", { name: "Gliederung des Ablaufs" }).or(page.getByLabel("Gliederung des Ablaufs", { exact: true }));
  await expect(outline.first()).toContainText(/Formular[\s\S]*Freigabe[\s\S]*Benachrichtigen[\s\S]*Ergebnis festhalten/);
  await expect(page.getByText("Wird von")).toHaveCount(0);
});
