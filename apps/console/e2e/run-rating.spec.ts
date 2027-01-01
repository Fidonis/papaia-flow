// The thumbs of a run (TEL-11, ADR 0245) in a browser: in one piece and with
// the keyboard from 320 pixels on, and no error on the page without them.
import { expect, test, type Page } from "@playwright/test";

async function open(page: Page, rateable: boolean): Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error") {
      errors.push(m.text());
    }
  });
  page.on("pageerror", (e) => errors.push(e.message));
  let rating: string | null = null;
  await page.route("**/api/v1/runs/*/rating", async (route) => {
    const request = route.request();
    if (request.method() === "PUT") {
      const sent = (request.postDataJSON() as { rating: string }).rating;
      rating = sent === "withdrawn" ? null : sent;
    }
    await route.fulfill({ json: { run_id: 4, rateable, rating } });
  });
  // The stand-in withholds the payload of this run; only who sees it rates it.
  await page.route("**/api/v1/runs/4", async (route) => {
    const answer = await route.fetch();
    await route.fulfill({ response: answer, json: { ...((await answer.json()) as object), payload_view: "full" } });
  });
  await page.goto("/runs/4");
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
  await expect(page.getByText("Erfolgreich").first()).toBeVisible();
  return errors;
}

for (const width of [320, 390, 1440]) {
  test(`TEL-11 the thumbs work with the keyboard and fit at ${width} pixels`, async ({ page }) => {
    await page.setViewportSize({ width, height: 844 });
    const errors = await open(page, true);
    const up = page.getByRole("button", { name: "Hilfreich", exact: true });
    await up.focus();
    await page.keyboard.press("Enter");
    await expect(up).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByText("Danke für Ihre Rückmeldung.")).toBeVisible();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    await expect(page.getByRole("button", { name: "Nicht hilfreich" })).toHaveAttribute("aria-pressed", "true");
    await page.getByRole("button", { name: "Hilfe zu „War das Ergebnis hilfreich?“" }).click();
    await expect(page.getByText("Flow merkt sich nicht, wer bewertet hat.", { exact: false })).toBeVisible();
    const row = await page.locator(".flow-run-rating").boundingBox();
    expect(row !== null && row.x >= 0 && row.x + row.width <= width).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({ path: `${process.env.FLOW_E2E_SHOTS ?? "test-results"}/run-rating-${width}.png` });
    expect(errors).toEqual([]);
  });
}

test("TEL-11 without the add-on the page has no thumbs and no error", async ({ page }) => {
  const errors = await open(page, false);
  await expect(page.locator(".flow-run-rating")).toHaveCount(0);
  expect(errors).toEqual([]);
});
