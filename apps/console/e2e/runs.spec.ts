// The run list (FLOW-052, FLO-08) against the stand-in API of e2e/server.py:
// Anna started runs 2, 3 and 4, Ben run 5. flow-api shows each person only
// their runs; the page filters by state, workflow and start, and a sent form
// links to the run it started.
import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

function runLinks(page: Page) {
  return page.locator("table a[href^='/runs/']");
}

test("Anna sees her runs, not Ben's, under its own entry of the navigation", async ({ page }) => {
  await signIn(page, "/runs");
  await expect(page.getByRole("heading", { level: 1, name: "Läufe" })).toBeVisible();
  await expect(page.locator('nav.pk-nav a[aria-current="page"]')).toHaveAttribute("href", "/runs");
  await expect(runLinks(page)).toHaveCount(3);
  expect(await runLinks(page).evaluateAll((links) => links.map((a) => a.getAttribute("href")))).toEqual([
    "/runs/4",
    "/runs/3",
    "/runs/2",
  ]);
  // Who each run ran as comes from flow-api's answer: the stand-in's
  // directory has no display name, so flow-api's name for an unnamed person.
  await expect(page.locator("table tbody tr").first()).toContainText("Person u-anna");
  await expect(page.getByText("Nicht benannt")).toHaveCount(0);
  // Ben's run 5 is neither listed nor reachable by its address.
  await page.goto("/runs/5");
  await expect(page.getByText("Diese Seite gibt es nicht, oder Sie dürfen sie nicht sehen.").first()).toBeVisible();
});

test("the filters by state, workflow and start narrow the list and stay in the address", async ({ page }) => {
  await signIn(page, "/runs");
  await expect(runLinks(page)).toHaveCount(3);

  await page.getByLabel("Zustand", { exact: true }).selectOption("failed");
  await page.getByRole("button", { name: "Filter anwenden" }).click();
  await expect(page).toHaveURL(/\/runs\?state=failed$/);
  await expect(runLinks(page)).toHaveCount(2);

  await page.getByLabel("Ablauf", { exact: true }).selectOption("invoice-check");
  await page.getByRole("button", { name: "Filter anwenden" }).click();
  await expect(page).toHaveURL(/\/runs\?state=failed&workflow=invoice-check$/);
  await expect(runLinks(page)).toHaveCount(1);
  await expect(page.getByRole("link", { name: "Rechnungsprüfung" })).toHaveAttribute("href", "/runs/3");

  await page.getByRole("link", { name: "Filter zurücksetzen" }).click();
  await expect(runLinks(page)).toHaveCount(3);
  await page.getByLabel("Gestartet ab", { exact: true }).fill("2026-11-01");
  await page.getByLabel("Gestartet bis", { exact: true }).fill("2026-11-05");
  await page.getByRole("button", { name: "Filter anwenden" }).click();
  await expect(page).toHaveURL(/\/runs\?from=2026-11-01&to=2026-11-05$/);
  await expect(runLinks(page)).toHaveCount(1);
  await expect(page.getByRole("link", { name: "Rechnungsprüfung" })).toHaveAttribute("href", "/runs/3");

  await page.getByLabel("Zustand", { exact: true }).selectOption("succeeded");
  await page.getByRole("button", { name: "Filter anwenden" }).click();
  await expect(page.getByText("Kein Lauf passt zu den Filtern.")).toBeVisible();
});

test("a sent form links to its run, and the link opens the run view", async ({ page }) => {
  await signIn(page, "/forms/leave-request");
  await page.getByRole("button", { name: "Senden" }).click();
  const link = page.getByRole("link", { name: "Stand des Laufs ansehen" });
  await expect(link).toHaveAttribute("href", "/runs/6");
  await link.click();
  await expect(page).toHaveURL(/\/runs\/6$/);
  await expect(page.getByRole("heading", { level: 1, name: "Lauf" })).toBeVisible();
  await expect(page.getByText("Urlaubsantrag", { exact: true })).toBeVisible();
  await expect(page.getByText("Angemeldet als Anna Albrecht")).toHaveCount(0);
});

test("a form sent after the session ended keeps the entries and starts one run (issue 268)", async ({ page, context }) => {
  // Entries: the form with fields. Its run needs a delegation Anna has not
  // granted, so the stand-in starts nothing for it.
  await signIn(page, "/forms/antrag");
  await page.getByLabel(/Betreff/).fill("Messe");
  await page.getByLabel(/Betrag/).fill("120");
  await context.clearCookies();
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.getByText("Ihre Anmeldung ist abgelaufen.")).toBeVisible();
  await expect(page.getByText("Diese Seite gibt es nicht")).toHaveCount(0);
  await page.getByRole("button", { name: "Erneut anmelden" }).click();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
  await expect(page).toHaveURL(/\/forms\/antrag$/);
  await expect(page.getByLabel(/Betreff/)).toHaveValue("Messe");
  await expect(page.getByLabel(/Betrag/)).toHaveValue("120");
  expect(await page.evaluate(() => sessionStorage.length)).toBe(0);

  // One run: the refused send started none, the second starts one.
  await page.goto("/runs");
  await expect(runLinks(page).first()).toBeVisible(); // count once the list is there
  const before = await runLinks(page).count();
  await page.goto("/forms/leave-request");
  await expect(page.getByRole("button", { name: "Senden" })).toBeVisible();
  await context.clearCookies();
  await page.getByRole("button", { name: "Senden" }).click();
  await page.getByRole("button", { name: "Erneut anmelden" }).click();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
  await page.getByRole("button", { name: "Senden" }).click();
  await expect(page.getByRole("link", { name: "Stand des Laufs ansehen" })).toBeVisible();
  await page.goto("/runs");
  await expect(runLinks(page)).toHaveCount(before + 1);
});
