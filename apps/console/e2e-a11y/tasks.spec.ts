// What a person does in the console, against e2e/server.py, which decides
// approvals and takes form submissions:
// - deciding a task and filling in a form at 390 px without sideways
//   scrolling (FLO-13-A2), the form's refused sends (PLT-75-A9) and the
//   messages afterwards (A10);
// - the leitweg of ui/pages.yaml with the keyboard only (A2): change the
//   language, read the terms;
// - the page without access in both themes (A1, A4).
import { expect, test, type Page } from "@playwright/test";

import { axeFindings, axeRun, landmarkFindings, layoutAt, steady, THEMES, type Theme } from "./checks";

const PHONE = { width: 390, height: 844 };
// Error messages stay; success messages stay at least 6 s (A10).
const LONGER_THAN_A_TOAST = 6500;
// e2e/server.py, started by playwright.a11y.config.ts.
const TASKS_URL = process.env.FLOW_A11Y_TASKS_URL ?? "http://localhost:63152";

test.use({ baseURL: TASKS_URL, reducedMotion: "reduce" });

async function signIn(page: Page, path: string, person: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: person }).click();
  await page.waitForURL((url) => url.pathname === path);
  await page.waitForLoadState("networkidle");
  await steady(page);
}

/** The page's own message (the frame keeps empty live regions of its own). */
function message(page: Page, role: "alert" | "status") {
  return page.locator(`#pk-main [role="${role}"].pk-alert`);
}

test.describe.serial("at 390 px", () => {
  test.use({ viewport: PHONE });

  test("Anna's refused decision is an alert that stays (A10)", async ({ page }) => {
    await signIn(page, "/tasks/approvals/7", "Anna Albrecht");
    expect(await layoutAt(page, PHONE)).toEqual([]);
    await page.getByRole("button", { name: "Genehmigen" }).click();
    await expect(message(page, "alert")).toContainText("Den eigenen Lauf geben Sie nicht frei.");
    await page.waitForTimeout(LONGER_THAN_A_TOAST);
    await expect(message(page, "alert")).toBeVisible();
    expect(await layoutAt(page, PHONE)).toEqual([]);
  });

  test("Ben decides a task without scrolling sideways; the success message stays (FLO-13-A2, A10)", async ({ page }) => {
    await signIn(page, "/tasks/approvals/7", "Ben Berger");
    expect(await layoutAt(page, PHONE), "before the decision").toEqual([]);
    await page.getByRole("button", { name: "Genehmigen" }).click();
    await expect(message(page, "status")).toContainText("Erledigt. Der Lauf geht weiter.");
    await page.waitForTimeout(LONGER_THAN_A_TOAST);
    await expect(message(page, "status")).toBeVisible();
    expect(await layoutAt(page, PHONE), "after the decision").toEqual([]);
  });

  test("Anna fills in a form: empty and wrong sends are explained at the fields, then a form is sent (FLO-13-A2, A9, A10)", async ({ page }) => {
    // The draft `antrag` of the stand-in has a required text and a number with a range.
    await signIn(page, "/forms/antrag", "Anna Albrecht");
    const subject = page.getByLabel("Betreff");
    const amount = page.getByLabel("Betrag");
    // Every field has a label bound to it; the required ones say so.
    await expect(subject).toHaveAttribute("required", "");
    await expect(page.getByLabel("Datum")).not.toHaveAttribute("required", "");
    expect(await layoutAt(page, PHONE), "the empty form").toEqual([]);

    // Empty: the focus is on the summary of the invalid fields; the message is bound to its field.
    await page.getByRole("button", { name: "Senden" }).click();
    const summary = page.locator("#pk-main .pk-error-summary");
    await expect(summary).toBeFocused();
    await expect(summary).toHaveAttribute("role", "alert");
    await expect(subject).toHaveAttribute("aria-invalid", "true");
    await expect(subject).toHaveAccessibleDescription("Bitte füllen Sie „Betreff“ aus.");

    // Wrong: a number outside its range names the range.
    await subject.fill("Fortbildung");
    await amount.fill("9000");
    await page.getByRole("button", { name: "Senden" }).click();
    await expect(summary).toBeFocused();
    await expect(amount).toHaveAccessibleDescription("„Betrag“ muss zwischen 1 und 5000 liegen.");
    await expect(subject).not.toHaveAttribute("aria-invalid", "true");
    expect(await layoutAt(page, PHONE), "the form with its messages").toEqual([]);

    // A form the stand-in takes: the success message stays.
    await page.goto("/forms/leave-request");
    await page.waitForLoadState("networkidle");
    await page.getByRole("button", { name: "Senden" }).click();
    await expect(message(page, "status")).toContainText("Stand des Laufs ansehen");
    await page.waitForTimeout(LONGER_THAN_A_TOAST);
    await expect(message(page, "status")).toBeVisible();
    expect(await layoutAt(page, PHONE), "the sent form").toEqual([]);
  });
});

/** Press Tab until the focus is on the element the test names; at most `limit` times. */
async function tabTo(page: Page, name: RegExp, limit = 40): Promise<void> {
  for (let i = 0; i < limit; i++) {
    await page.keyboard.press("Tab");
    const label = await page.evaluate(() => {
      const el = document.activeElement;
      return el ? (el.getAttribute("aria-label") ?? el.textContent ?? "").replace(/\s+/g, " ").trim() : "";
    });
    if (name.test(label)) return;
  }
  throw new Error(`no stop named ${name} within ${limit} presses of Tab`);
}

test.describe("the leitweg with the keyboard only (A2)", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test("change the language and back, read the terms", async ({ page }) => {
    await signIn(page, "/", "Anna Albrecht");
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());

    // change_language: account menu, "Sprache", "English"; the page comes back in English.
    await tabTo(page, /^Kontomenü/);
    await page.keyboard.press("Enter");
    await tabTo(page, /^Sprache/, 3);
    await page.keyboard.press("Enter");
    await tabTo(page, /^English/, 5);
    await page.keyboard.press("Enter");
    await page.waitForLoadState("networkidle");
    await expect(page.locator("html")).toHaveAttribute("lang", "en");
    expect(new URL(page.url()).pathname).toBe("/");

    // Back to German the same way, so the session keeps its language.
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await tabTo(page, /^Account menu/);
    await page.keyboard.press("Enter");
    await tabTo(page, /^Language/, 3);
    await page.keyboard.press("Enter");
    await tabTo(page, /^Deutsch/, 5);
    await page.keyboard.press("Enter");
    await page.waitForLoadState("networkidle");
    await expect(page.locator("html")).toHaveAttribute("lang", "de");

    // read_the_terms: account menu, "Hilfe".
    await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
    await tabTo(page, /^Kontomenü/);
    await page.keyboard.press("Enter");
    await tabTo(page, /^Hilfe/, 5);
    await page.keyboard.press("Enter");
    await page.waitForURL((url) => url.pathname === "/help");
    await expect(page.getByRole("heading", { level: 1, name: "Hilfe" })).toBeVisible();
  });
});

for (const theme of THEMES) {
  test(`the page without access, ${theme} theme (A1, A4)`, async ({ browser }) => {
    const context = await browser.newContext({
      baseURL: TASKS_URL,
      colorScheme: theme,
      locale: "de-DE",
      reducedMotion: "reduce",
      bypassCSP: true,
    });
    const page = await context.newPage();
    try {
      await signIn(page, "/admin/audit", "Ben Berger");
      await expect(page.getByText("Kein Zugang").first()).toBeVisible();
      await page.evaluate((t: Theme) => document.documentElement.setAttribute("data-theme", t), theme);
      expect(await landmarkFindings(page)).toEqual([]);
      expect(axeFindings([await axeRun(page, "/admin/audit", theme, "no access")])).toEqual([]);
    } finally {
      await context.close();
    }
  });
}
