// Submit a draft for review in the browser (FL-06, FLO-07-A1, FLO-07-A5,
// FLO-27-A4, FL-36; FLOW-092) against the stand-in API of e2e/server.py
// (e2e/submission_stand_in.py): Anna changes her draft, opens "Zur Prüfung
// einreichen", sees level and slots, names a deputy for the writing
// workflow and submits; the status line names the waiting review; Ben finds
// it in his tasks; Anna's own review shows the fixed text; Ben, without the
// right to edit, sees the action disabled with its reason; the library row
// submits as well; the same walk by keyboard only. Screenshots of the action,
// the dialog at level T and at level H with the deputy and the disabled
// action at 1440 × 900 and 390 × 844 in both themes go to FLOW_E2E_SHOTS
// (default test-results/submit-shots). The stand-in keeps its releases for
// the run of the server, so the steps follow each other in one test.
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Browser, type Page } from "@playwright/test";

const SHOTS = process.env.FLOW_E2E_SHOTS ?? "test-results/submit-shots";
const SIZES = [
  { width: 1440, height: 900 },
  { width: 390, height: 844 },
] as const;
const THEMES = ["light", "dark"] as const;

async function signIn(browser: Browser, who: string, path: string, theme: "light" | "dark" = "light"): Promise<Page> {
  const context = await browser.newContext({ colorScheme: theme, locale: "de-DE", viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  await page.goto("/workflows");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: who }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Abläufe" })).toBeVisible();
  await page.goto(path);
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

const ACTION = { name: "Zur Prüfung einreichen" } as const;

test("Anna submits from the editor, Ben reviews, the library row submits too", async ({ browser }) => {
  test.setTimeout(120000);
  // Screenshots of the action and the dialogs in both themes, before anything is submitted.
  for (const theme of THEMES) {
    const anna = await signIn(browser, "Anna Albrecht", "/workflows/meldung/edit", theme);
    await expect(anna.getByRole("button", ACTION)).toBeVisible();
    // Testen opens the test run's fields in the editor itself.
    await expect(anna.getByRole("button", { name: "Testen" })).toHaveAttribute("aria-expanded", "false");
    await shoot(anna, `editor-action-${theme}`);
    await anna.getByRole("button", ACTION).click();
    const dialog = anna.getByRole("dialog", { name: "„meldung“ zur Prüfung einreichen" });
    await expect(dialog.getByText("Risikostufe T")).toBeVisible();
    await shoot(anna, `dialog-level-t-${theme}`);
    await dialog.getByRole("button", { name: "Abbrechen" }).click();
    await expect(anna.getByRole("button", ACTION)).toBeFocused();
    await anna.goto("/workflows/ablage/edit");
    await anna.getByRole("button", ACTION).click();
    const deputy = anna.getByRole("dialog").getByLabel("Vertretung (Personenkennung)", { exact: true });
    await expect(deputy).toBeVisible();
    await shoot(anna, `dialog-level-h-deputy-${theme}`);
    await anna.getByRole("dialog").getByRole("button", { name: "Abbrechen" }).click();
    const ben = await signIn(browser, "Ben Berger", "/workflows/meldung/edit", theme);
    await expect(ben.getByText("Sie dürfen diesen Ablauf nicht bearbeiten und darum nicht einreichen.")).toBeVisible();
    await shoot(ben, `disabled-action-${theme}`);
    await anna.context().close();
    await ben.context().close();
  }

  // Anna changes the writing workflow, sees level and slots, names a deputy and submits.
  const anna = await signIn(browser, "Anna Albrecht", "/workflows/ablage/edit");
  await anna.getByRole("button", { name: "Aktionen für Ende" }).click();
  await anna.getByRole("menuitem", { name: "Einstellungen …" }).click();
  await anna.getByLabel("Bezeichnung", { exact: true }).fill("Datei ablegen");
  await anna.getByRole("button", { name: "Übernehmen" }).click();
  const saved = anna.waitForRequest((r) => r.method() === "PUT" && r.url().endsWith("/workflows/ablage/draft"));
  await anna.getByRole("button", ACTION).click();
  await saved; // unsaved changes are saved before the dialog opens
  const dialog = anna.getByRole("dialog", { name: "„ablage“ zur Prüfung einreichen" });
  await expect(dialog.getByText("Risikostufe H")).toBeVisible();
  await expect(dialog.getByRole("list", { name: "Prüfstellen" })).toHaveText(/Prüfung\s*Datenverantwortung\s*Dienstkonto/);
  await expect(dialog.getByText("Schreibt in ein Zielsystem")).toBeVisible();
  const posted = anna.waitForRequest((r) => r.method() === "POST" && r.url().endsWith("/api/v1/releases"));
  await dialog.getByRole("button", { name: "Einreichen" }).click();
  await expect(dialog.getByText(/Nennen Sie eine Vertretung/)).toBeVisible();
  await dialog.getByLabel("Vertretung (Personenkennung)", { exact: true }).fill("u-dana");
  await dialog.getByLabel("Änderungsnotiz (freiwillig)", { exact: true }).fill("Ablage benannt");
  await dialog.getByRole("button", { name: "Einreichen" }).click();
  const body = JSON.parse((await posted).postData() ?? "{}") as Record<string, string>;
  expect(Object.keys(body).sort()).toEqual(["change_note", "definition", "deputy"]);
  expect((await posted).headers()["x-flow-csrf"]).toBeTruthy();
  await expect(anna.getByRole("status").filter({ hasText: "Wartet auf Prüfung durch eine Person mit der Rolle Flow-Prüfer" })).toBeVisible();
  await expect(anna.getByRole("button", ACTION)).toHaveAttribute("aria-disabled", "true");

  // Ben finds the review in his tasks; Anna's own review shows the fixed text.
  const ben = await signIn(browser, "Ben Berger", "/tasks");
  await ben.getByRole("link", { name: /Version von „ablage“ freigeben/ }).click();
  await expect(ben.getByRole("heading", { name: "Was ändert sich" })).toBeVisible();
  await expect(ben.getByRole("button", { name: "Freigeben" })).toBeVisible();
  const review = new URL(ben.url()).pathname;
  await anna.goto(review);
  await expect(anna.getByText("Sie können Ihre eigene Version nicht prüfen.")).toBeVisible();
  await expect(anna.getByRole("button", { name: "Freigeben" })).toHaveCount(0);

  // The library row submits the other draft by keyboard only.
  await anna.goto("/workflows");
  await expect(anna.getByRole("link", { name: "„Meldung“ bearbeiten" })).toBeVisible();
  await anna.locator('summary[aria-label="Weitere Aktionen für Meldung"]').focus();
  await anna.keyboard.press("Enter");
  await anna.keyboard.press("ArrowDown");
  await anna.keyboard.press("ArrowDown");
  await expect(anna.getByRole("button", ACTION).first()).toBeFocused();
  await anna.keyboard.press("Enter");
  const rowDialog = anna.getByRole("dialog", { name: "„Meldung“ zur Prüfung einreichen" });
  await expect(rowDialog.getByText("Risikostufe T")).toBeVisible();
  await expect(rowDialog.getByRole("button", { name: "Abbrechen" })).toBeFocused();
  await anna.keyboard.press("Tab");
  await anna.keyboard.press("Enter");
  await expect(anna.getByText(/^Eingereicht\. Wartet auf Prüfung durch /)).toBeVisible();
  // The row of the submitted draft now names why it cannot be submitted again.
  await expect(anna.getByText("Eine Version dieses Ablaufs wartet bereits auf Prüfung.").first()).toBeAttached();
});
