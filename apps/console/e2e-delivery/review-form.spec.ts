// The review page and the form page of a running delivery (FLO-07, FLO-27;
// FLOW-108). `make console-e2e-delivery` with the person of delivery.spec.ts
// and:
// - FLOW_DELIVERY_RELEASE: the id of a release a second person decided, and
//   FLOW_DELIVERY_REVIEWER_NAME: that person's display name in the directory;
// - FLOW_DELIVERY_FORM: a form without required fields whose workflow runs as
//   the person, who has granted no delegation of her runs.
// FLOW_DELIVERY_SHOTS keeps the screenshots (default
// test-results/delivery-shots).
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const USER = process.env.FLOW_DELIVERY_USER ?? "";
const PASSWORD = process.env.FLOW_DELIVERY_PASSWORD ?? "";
const RELEASE = process.env.FLOW_DELIVERY_RELEASE ?? "";
const REVIEWER = process.env.FLOW_DELIVERY_REVIEWER_NAME ?? "";
const FORM = process.env.FLOW_DELIVERY_FORM ?? "";
const SHOTS = process.env.FLOW_DELIVERY_SHOTS ?? "test-results/delivery-shots";

test.skip(!USER || !PASSWORD, "no person of the installation (FLOW_DELIVERY_USER, _PASSWORD)");

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await page.locator("#username").fill(USER);
  await page.locator("#password").fill(PASSWORD);
  await page.locator("#kc-login").click();
}

async function shoot(page: Page, name: string): Promise<void> {
  mkdirSync(SHOTS, { recursive: true });
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 844 });
    await page.screenshot({ path: join(SHOTS, `${name}-${width}.png`), fullPage: true });
  }
}

test("the review page names the reviewer by the display name", async ({ page }) => {
  test.skip(!/^[0-9]{1,18}$/.test(RELEASE) || !REVIEWER, "no decided release (FLOW_DELIVERY_RELEASE, _REVIEWER_NAME)");
  await signIn(page, `/tasks/releases/${RELEASE}`);
  const decisions = page.getByRole("list", { name: "Entscheidungen" });
  await expect(decisions).toContainText(`von ${REVIEWER}`);
  await shoot(page, "review-name");
});

test("a form without the delegation points to the grant page", async ({ page }) => {
  test.skip(!/^[a-z][a-z0-9-]{0,62}$/.test(FORM), "no form of a person run (FLOW_DELIVERY_FORM)");
  await signIn(page, `/forms/${FORM}`);
  await page.getByRole("button", { name: "Senden" }).click();
  const alert = page.locator('main .pk-alert[role="alert"]');
  await expect(alert).toContainText("„Vollmacht für Ihre Abläufe“");
  await expect(alert.getByRole("link", { name: "Vollmacht erteilen" })).toHaveAttribute("href", "/delegation");
  await shoot(page, "form-delegation");
});
