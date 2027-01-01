// The notice of debug (TEL-16, ADR 0246) in a browser: one short line that
// leaves room for the form, and it counts as seen only when it is really
// visible. Screenshots go to FLOW_E2E_SHOTS (default test-results/notice-shots).
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";

const SHOTS = process.env.FLOW_E2E_SHOTS ?? "test-results/notice-shots";
const SIZES = [
  { width: 320, height: 640 },
  { width: 390, height: 844 },
  { width: 1440, height: 900 },
] as const;
const LINE = "Debug ist an: Was eingegeben wird, kann gelesen werden.";

async function open(page: Page, path: string, on = { now: true }): Promise<void> {
  await page.route("**/api/v1/debug-notice?*", (route) =>
    route.fulfill({
      json: {
        notice: on.now ? { ids: [7], until: "2027-01-08T12:00:00+00:00", seconds_left: 3600, max_class: "internal" } : null,
        content: null,
        again_s: 1,
      },
    }),
  );
  await page.goto(path);
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

/** The notices the page names when it sends the form. */
async function sent(page: Page): Promise<string | undefined> {
  const waiting = page.waitForRequest((r) => r.method() === "POST" && /\/submissions$|\/api\/v1\/runs$/.test(r.url()));
  await page.evaluate(async () => {
    document.querySelectorAll("form")[0]?.setAttribute("novalidate", "");
  });
  await page.getByRole("button", { name: "Senden" }).click();
  return (await waiting).headers()["x-flow-debug-notice"];
}

const notice = (page: Page) => page.getByRole("region", { name: "Hinweis auf Debug" });

for (const size of SIZES) {
  test(`TEL-16 the notice leaves room for the form at ${size.width} x ${size.height}`, async ({ page }) => {
    await page.setViewportSize(size);
    await open(page, "/forms/leave-request");
    await expect(notice(page).getByText(LINE)).toBeVisible();
    mkdirSync(SHOTS, { recursive: true });
    await page.screenshot({ path: join(SHOTS, `form-${size.width}.png`) });
    const box = (await notice(page).boundingBox())!;
    expect(box.height).toBeLessThanOrEqual(size.height * 0.25);
    expect(box.x >= 0 && box.x + box.width <= size.width).toBe(true);
    const line = await notice(page).getByText(LINE).evaluate((e) => e.getBoundingClientRect().height / parseFloat(getComputedStyle(e).lineHeight));
    expect(Math.round(line)).toBeLessThanOrEqual(2);
    // Open, its details scroll in themselves and the page keeps its width.
    await notice(page).getByText("Was wird aufgezeichnet?").press("Enter");
    await expect(notice(page).getByText("nach 14 Tagen gelöscht")).toBeAttached();
    await page.screenshot({ path: join(SHOTS, `form-open-${size.width}.png`) });
    expect((await notice(page).boundingBox())!.height).toBeLessThanOrEqual(size.height * 0.7);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    // It stays in view while the page scrolls.
    await notice(page).getByText("Was wird aufgezeichnet?").press("Enter");
    await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
    await expect(notice(page).getByText(LINE)).toBeInViewport({ ratio: 1 });
  });
}

test("TEL-16 a form names the notice it showed", async ({ page }) => {
  await open(page, "/forms/leave-request");
  await expect(notice(page)).toBeVisible();
  await page.waitForTimeout(200);
  expect(await sent(page)).toBe("7");
});

test("TEL-16 a notice that is cut off does not count as shown", async ({ page }) => {
  await page.addInitScript(() => {
    document.addEventListener("DOMContentLoaded", () => {
      const style = document.createElement("style");
      style.textContent = "section[aria-label='Hinweis auf Debug'] { block-size: 12px; overflow: hidden; }";
      document.head.append(style);
    });
  });
  await open(page, "/forms/leave-request");
  await expect(notice(page)).toBeAttached();
  await page.waitForTimeout(200);
  expect(await sent(page)).toBeUndefined();
});

test("TEL-16 the notice comes up in an open page and goes with the end", async ({ page }) => {
  const on = { now: false };
  await open(page, "/forms/leave-request", on);
  await expect(page.getByRole("button", { name: "Senden" })).toBeVisible();
  await expect(notice(page)).toHaveCount(0);
  on.now = true;
  await expect(notice(page)).toBeVisible();
  on.now = false;
  await expect(notice(page)).toHaveCount(0);
});
