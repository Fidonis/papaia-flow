// The suite finds what it looks for: a fixture page with one planted
// violation per check (fixtures/planted.html), served at the console's origin,
// turns every check red once. The checks are the ones pages.spec.ts,
// keyboard.spec.ts and editor.spec.ts run on the console's pages.
import { readFileSync } from "node:fs";

import { expect, test, type Page } from "@playwright/test";

import { axeFindings, axeRun, collectMotion, landmarkFindings, layoutAt, tabThrough } from "./checks";

const PLANTED = "/_a11y/planted";
const html = readFileSync(new URL("./fixtures/planted.html", import.meta.url), "utf-8");

test.use({ reducedMotion: "reduce", viewport: { width: 1440, height: 900 } });

async function openPlanted(page: Page): Promise<void> {
  await page.route(`**${PLANTED}`, (route) => route.fulfill({ status: 200, contentType: "text/html; charset=utf-8", body: html }));
  await page.goto(PLANTED);
}

test("axe with the kit's baseline finds the image without text and the button without name", async ({ page }) => {
  await openPlanted(page);
  const found = axeFindings([await axeRun(page, PLANTED, "light", "rest")]);
  expect(found.some((f) => f.startsWith("critical image-alt"))).toBe(true);
  expect(found.some((f) => f.startsWith("critical button-name"))).toBe(true);
});

test("the structure checks find the missing skip link, main, h1 and language", async ({ page }) => {
  await openPlanted(page);
  const checks = (await landmarkFindings(page)).map((f) => f.check);
  expect(checks).toEqual(expect.arrayContaining(["skip-link", "main", "h1", "lang", "title"]));
});

test("the layout checks find sideways scrolling, cut and covered text", async ({ page }) => {
  await openPlanted(page);
  const found = await layoutAt(page, { width: 390, height: 844 });
  expect(found.some((f) => f.startsWith("page is 1000 px wide"))).toBe(true);
  expect(found.some((f) => f.startsWith("clipped: p.cut"))).toBe(true);
  expect(found.some((f) => f.startsWith('covered: p "Verdeckter Text"'))).toBe(true);
  expect(found.some((f) => f.startsWith("outside the window: div.wide"))).toBe(true);
});

test("the keyboard walk finds a missing, a thin and a pale outline, the order and the trap", async ({ page }) => {
  await openPlanted(page);
  const walk = await tabThrough(page);
  expect(walk.findings).toEqual(
    expect.arrayContaining([
      'button "Ohne Umriss": no focus outline',
      'button "Dünn": focus outline 1 px, at least 2 px',
      expect.stringMatching(/^button "Blass": focus outline contrast 1\.\d\d:1, at least 3:1$/),
      'button "Ohne Umriss": reached before the stop above it in the page',
    ]),
  );
  expect(walk.wrapped, "the trap keeps the focus").toBe(false);
});

test("the motion check finds a transition with reduced motion", async ({ page }) => {
  await openPlanted(page);
  expect(await page.evaluate(collectMotion)).toEqual(["button.slide: 1 s"]);
});
