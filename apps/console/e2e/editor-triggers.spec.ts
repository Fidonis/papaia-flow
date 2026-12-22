// The trigger of a workflow in the browser (ADR 0211): Anna adds a trigger,
// removes it, sees the insert point and the finding of a draft without a
// trigger, picks another one and replaces that through its menu. Every change
// is saved; the saved definition carries the trigger the canvas shows. The
// API behind the gateway is the stand-in of e2e/server.py.
import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

type Trigger = { readonly id: string; readonly type: string };

/** Waits for the save of the draft whose triggers satisfy the test. */
async function savedWith(page: Page, wanted: (triggers: readonly Trigger[]) => boolean): Promise<void> {
  await page.waitForResponse((r) => {
    if (r.request().method() !== "PUT" || !r.url().endsWith("/workflows/eingangspruefung/draft") || r.status() !== 200) {
      return false;
    }
    const body = JSON.parse(r.request().postData() ?? "{}") as { definition?: string };
    const definition = JSON.parse(body.definition ?? "{}") as { spec?: { triggers?: Trigger[] } };
    return wanted(definition.spec?.triggers ?? []);
  });
}

test("Anna removes the trigger of a workflow and replaces another one", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, "/workflows/new");
  await page.getByLabel("Titel").fill("Eingangsprüfung");
  await page.getByLabel("Ordner").selectOption("/finanzen");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  // A new draft has no trigger yet: the check says so.
  const finding = page.getByText("Kein Auslöser: Der Ablauf hat nichts, womit er startet.");
  await expect(finding).toBeVisible();

  let saved = savedWith(page, (t) => t.length === 1 && t[0]?.type === "form@1");
  await page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Formular", exact: true }).click();
  await saved;
  await expect(finding).toBeHidden();

  // Removed from its menu: nothing reads it, so nothing is asked.
  saved = savedWith(page, (t) => t.length === 0);
  await page.getByRole("button", { name: "Aktionen für Formular" }).click();
  const menu = page.getByRole("menu", { name: "Aktionen für Formular" });
  await expect(menu.getByRole("menuitem")).toHaveText(["Einstellungen …", "Auslöser ersetzen …", "Notiz …", "Auslöser entfernen"]);
  await menu.getByRole("menuitem", { name: "Auslöser entfernen" }).click();
  await saved;
  await expect(page.getByRole("button", { name: "Auslöser einfügen" })).toBeFocused();
  await expect(finding).toBeVisible();
  await expect(page.getByRole("button", { name: "Aktionen für Formular" })).toHaveCount(0);

  // Another trigger at the insert point.
  saved = savedWith(page, (t) => t.length === 1 && t[0]?.type === "manual@1");
  await page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Von Hand starten", exact: true }).click();
  await saved;
  await expect(finding).toBeHidden();

  // Replaced through its menu, in one change.
  saved = savedWith(page, (t) => t.length === 1 && t[0]?.type === "api@1");
  await page.getByRole("button", { name: "Aktionen für Von Hand starten" }).click();
  await page.getByRole("menuitem", { name: "Auslöser ersetzen …" }).click();
  await page
    .getByRole("dialog", { name: "Auslöser „Von Hand starten“ ersetzen" })
    .getByRole("button", { name: "Start über die Schnittstelle", exact: true })
    .click();
  await saved;
  await expect(page.getByRole("button", { name: "Aktionen für Start über die Schnittstelle" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Aktionen für Von Hand starten" })).toHaveCount(0);

  // The saved draft reopens with the new trigger.
  await page.reload();
  await expect(page.getByRole("button", { name: "Aktionen für Start über die Schnittstelle" })).toBeVisible();
});
