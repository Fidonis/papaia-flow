// The identity of a workflow in the browser (FL-14, "Weitere Einstellungen ›
// Identität"; FLO-27-A4/A5, FLO-28; ADR 0169): Anna chooses a service account
// flow-api lists for her, the draft is saved with it and reopens with it. The
// API behind the gateway is the stand-in of e2e/server.py; flow-api's own
// check of the account is in its database tests.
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

test("Anna names the identity of a workflow in the editor", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, "/workflows/new");
  await page.getByLabel("Titel", { exact: true }).fill("Rechnungseingang");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/finanzen");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();
  await page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Formular" }).click();
  await expect(page.getByText(/^Gespeichert /)).toBeVisible({ timeout: 5000 });
  await closeSettings(page);

  await page.getByText("Weitere Einstellungen").click();
  const identity = page.getByLabel("Identität", { exact: true });
  await expect(identity).toHaveValue("caller");
  await expect(identity.getByRole("option")).toHaveText([
    "Person, die den Lauf startet",
    "Ich, auch wenn er von selbst startet (meine Vollmacht)",
    "Dienstkonto svc-flow-forms",
    "Dienstkonto svc-flow-office",
  ]);
  const saved = page.waitForResponse((r) => r.request().method() === "PUT" && r.url().endsWith("/workflows/rechnungseingang/draft"));
  await identity.selectOption("svc-flow-forms");
  const answer = await saved;
  expect(answer.status()).toBe(200);
  expect(JSON.parse(answer.request().postData() ?? "{}").definition).toContain('"identity":"svc-flow-forms"');

  await page.reload();
  await page.getByText("Weitere Einstellungen").click();
  await expect(page.getByLabel("Identität", { exact: true })).toHaveValue("svc-flow-forms");
});
