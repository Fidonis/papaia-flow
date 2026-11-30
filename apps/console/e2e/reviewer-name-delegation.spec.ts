// The review page names the reviewer by the display name of the directory,
// and a form whose run needs the person's delegation points to the grant
// page (FLO-07, FLO-27; FLOW-108) against the stand-in API of e2e/server.py:
// release 23 of Anna was approved by Ben ("Ben Berger" in the directory);
// the form "antrag" starts a run as the person, and Anna has granted no
// delegation, so flow-api answers 409 FLOW-DELEGATION-REQUIRED. Screenshots
// at 1440 × 900 and 390 × 844 in both themes go to FLOW_E2E_SHOTS (default
// test-results/reviewer-shots).
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Browser, type Page } from "@playwright/test";

const SHOTS = process.env.FLOW_E2E_SHOTS ?? "test-results/reviewer-shots";
const SIZES = [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
] as const;
const THEMES = ["light", "dark"] as const;

async function signIn(browser: Browser, who: string, path: string, theme: "light" | "dark"): Promise<Page> {
  const context = await browser.newContext({ colorScheme: theme, locale: "de-DE", viewport: SIZES[0] });
  const page = await context.newPage();
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: who }).click();
  return page;
}

async function shoot(page: Page, name: string): Promise<void> {
  mkdirSync(SHOTS, { recursive: true });
  for (const size of SIZES) {
    await page.setViewportSize(size);
    await page.screenshot({ path: join(SHOTS, `${name}-${size.width}.png`), fullPage: true });
  }
  await page.setViewportSize(SIZES[0]);
}

for (const theme of THEMES) {
  test(`the review page names the reviewer by the display name (${theme})`, async ({ browser }) => {
    const page = await signIn(browser, "Anna Albrecht", "/tasks/releases/23", theme);
    const decisions = page.getByRole("list", { name: "Entscheidungen" });
    await expect(decisions).toContainText("Geprüft von Ben Berger");
    await expect(decisions).not.toContainText("u-ben");
    await shoot(page, `review-name-${theme}`);
    await page.context().close();
  });

  test(`a form without the delegation points to the grant page (${theme})`, async ({ browser }) => {
    const page = await signIn(browser, "Anna Albrecht", "/forms/antrag", theme);
    await expect(page.getByRole("heading", { name: "Antrag stellen" })).toBeVisible();
    await page.getByLabel(/Betreff/).fill("Messe");
    await page.getByLabel(/Betrag/).fill("120");
    await page.getByRole("button", { name: "Senden" }).click();
    const alert = page.getByRole("region", { name: "Antrag stellen" }).getByRole("alert");
    await expect(alert).toContainText("„Vollmacht für Ihre Abläufe“");
    await expect(alert).not.toContainText("Diese Seite gibt es nicht");
    await expect(alert.getByRole("link", { name: "Vollmacht erteilen" })).toHaveAttribute("href", "/delegation");
    // The entries stay for the second try after the grant.
    await expect(page.getByLabel(/Betreff/)).toHaveValue("Messe");
    await shoot(page, `form-delegation-${theme}`);
    await page.context().close();
  });
}

test("a refused form that is not a missing delegation keeps the old text", async ({ browser }) => {
  const page = await signIn(browser, "Ben Berger", "/forms/antrag", "light");
  await expect(page.getByRole("heading", { name: "Antrag stellen" })).toBeVisible();
  await page.getByLabel(/Betreff/).fill("Messe");
  await page.getByLabel(/Betrag/).fill("120");
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.getByRole("region", { name: "Antrag stellen" }).getByRole("alert")).toHaveText("Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.");
  await expect(page.getByRole("link", { name: "Vollmacht erteilen" })).toHaveCount(0);
  await page.context().close();
});
