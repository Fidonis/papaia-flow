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
  // Answered here: the stand-in would keep a run the other specs then see.
  await page.route(/\/submissions$|\/api\/v1\/runs$/, (route) => route.fulfill({ status: 201, json: { run_id: 999, state: "queued" } }));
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
  await page.waitForTimeout(2700);
  expect(await sent(page)).toBe("7");
});

test("TEL-16 a form sent at once is sent and names no notice", async ({ page }) => {
  const on = { now: false };
  await open(page, "/forms/leave-request", on);
  await expect(page.getByRole("button", { name: "Senden" })).toBeVisible();
  on.now = true;
  await expect(notice(page)).toBeVisible();
  expect(await sent(page)).toBeUndefined();
});

test("TEL-16 a notice that is cut off does not count as shown", async ({ page }) => {
  await open(page, "/forms/leave-request");
  // Over the style of the element: the rules of the page refuse an added sheet.
  const cut = await notice(page).evaluate((e) => {
    (e as HTMLElement).style.blockSize = "12px";
    (e as HTMLElement).style.overflow = "hidden";
    return e.getBoundingClientRect().height;
  });
  expect(cut).toBeLessThan(40);
  await page.waitForTimeout(3000);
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

for (const size of [
  { width: 320, height: 640 },
  { width: 1024, height: 600 },
  { width: 1440, height: 900 },
]) {
  test(`TEL-16 a notice that comes up on a scrolled page lies below the header at ${size.width} x ${size.height}`, async ({ page }) => {
    await page.setViewportSize(size);
    const on = { now: false };
    await open(page, "/forms/leave-request", on);
    await expect(page.getByRole("button", { name: "Senden" })).toBeVisible();
    // Long enough to scroll, whatever the form holds.
    await page.evaluate(() => {
      const room = document.createElement("div");
      room.style.blockSize = "2000px";
      document.querySelector("main form")?.before(room);
      window.scrollTo(0, 1200);
    });
    on.now = true;
    const line = notice(page).getByText(LINE);
    await expect(line).toBeInViewport({ ratio: 1 });
    // Each line of the sentence on its own: between two of them lies the paragraph.
    const free = await line.evaluate((e) =>
      [...e.getClientRects()].every((r) => [r.left + 1, r.left + r.width / 2, r.right - 1].every((x) => e.contains(document.elementFromPoint(x, r.top + r.height / 2)))),
    );
    expect(free).toBe(true);
    mkdirSync(SHOTS, { recursive: true });
    await page.screenshot({ path: join(SHOTS, `scrolled-${size.width}.png`) });
    await page.waitForTimeout(2700);
    expect(await sent(page)).toBe("7");
  });
}

test("TEL-16 a notice something else covers does not count as shown", async ({ page }) => {
  await open(page, "/forms/leave-request");
  await expect(notice(page)).toBeVisible();
  await page.evaluate(() => {
    const over = document.createElement("div");
    over.style.cssText = "position: fixed; inset: 0; pointer-events: auto; z-index: 9999";
    over.id = "over";
    document.body.append(over);
  });
  // Away for less than the time it needs, just before the form is sent.
  await page.waitForTimeout(3000);
  await page.evaluate(() => document.getElementById("over")?.remove());
  expect(await sent(page)).toBeUndefined();
});

for (const size of SIZES) {
  test(`TEL-16 does not count while only what can be read is covered at ${size.width} x ${size.height}`, async ({ page }) => {
    await page.setViewportSize(size);
    await open(page, "/forms/leave-request");
    const line = notice(page).getByText(LINE);
    await expect(line).toBeVisible();
    // Over the words "kann gelesen werden" alone; the rest of the notice is free.
    await line.evaluate((e) => {
      const text = e.firstChild as Text;
      const words = document.createRange();
      words.setStart(text, text.data.indexOf("gelesen"));
      words.setEnd(text, text.data.indexOf("gelesen") + "gelesen".length);
      const r = words.getBoundingClientRect();
      const over = document.createElement("div");
      over.id = "over";
      over.style.cssText = `position: fixed; left: ${r.left}px; top: ${r.top}px; width: ${r.width}px; height: ${r.height}px; z-index: 9999; background: gray`;
      document.body.append(over);
    });
    await page.waitForTimeout(3000);
    await page.evaluate(() => document.getElementById("over")?.remove());
    expect(await sent(page)).toBeUndefined();
  });
}

test("TEL-16 once seen, the keyboard of a phone may cover it when the form is sent", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, "/forms/leave-request");
  await expect(notice(page)).toBeVisible();
  await page.waitForTimeout(2700);
  // Over the whole notice and nothing else, so that the form can still be sent.
  const covered = await notice(page).evaluate((e) => {
    const r = e.getBoundingClientRect();
    const keyboard = document.createElement("div");
    keyboard.style.cssText = `position: fixed; left: ${r.left}px; top: ${r.top}px; width: ${r.width}px; height: ${r.height}px; z-index: 9999; background: gray`;
    document.body.append(keyboard);
    return document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) === keyboard;
  });
  expect(covered).toBe(true);
  await page.waitForTimeout(1500);
  expect(await sent(page)).toBe("7");
});
