// The trigger of a workflow in the browser (ADR 0211): Anna adds a trigger,
// removes it, sees the insert point and the finding of a draft without a
// trigger, picks another one and replaces that through its menu. Every change
// is saved; the saved definition carries the trigger the canvas shows. Then a
// trigger whose data a step reads: the question before the replacement, its
// cancel, the finding after it, undo and the saved state after a reload. The
// API behind the gateway is the stand-in of e2e/server.py.
import { expect, test, type Page } from "@playwright/test";

/** A picked block opens its settings; the test goes on in the canvas. */
async function closeSettings(page: Page): Promise<void> {
  const side = page.locator(".flow-editor-side");
  await expect(side).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(side).toBeHidden();
}

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

type Trigger = { readonly id: string; readonly type: string };

/** Waits for the save of the draft whose triggers satisfy the test. */
async function savedWith(page: Page, wanted: (triggers: readonly Trigger[]) => boolean, workflow = "eingangspruefung"): Promise<void> {
  await page.waitForResponse((r) => {
    if (r.request().method() !== "PUT" || !r.url().endsWith(`/workflows/${workflow}/draft`) || r.status() !== 200) {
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
  await page.getByLabel("Titel", { exact: true }).fill("Eingangsprüfung");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/finanzen");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  // A new draft has no trigger yet: the check says so.
  const finding = page.getByText("Kein Auslöser: Der Ablauf hat nichts, womit er startet.");
  await expect(finding).toBeVisible();

  let saved = savedWith(page, (t) => t.length === 1 && t[0]?.type === "form@1");
  await page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Formular", exact: true }).click();
  await saved;
  await closeSettings(page);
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
  await closeSettings(page);
  await expect(finding).toBeHidden();

  // Replaced through its menu, in one change.
  saved = savedWith(page, (t) => t.length === 1 && t[0]?.type === "api@1");
  await page.getByRole("button", { name: "Aktionen für Von Hand starten" }).click();
  await page.getByRole("menuitem", { name: "Auslöser ersetzen …" }).click();
  await page
    .getByRole("dialog", { name: "Auslöser „Von Hand starten“ ersetzen: neuen Auslöser wählen" })
    .getByRole("button", { name: "Start über die Schnittstelle", exact: true })
    .click();
  await saved;
  await expect(page.getByRole("button", { name: "Aktionen für Start über die Schnittstelle" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Aktionen für Von Hand starten" })).toHaveCount(0);

  // The saved draft reopens with the new trigger.
  await page.reload();
  await expect(page.getByRole("button", { name: "Aktionen für Start über die Schnittstelle" })).toBeVisible();
});

test("Anna replaces a trigger whose data a step reads, cancels once, undoes it and finds it saved", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await signIn(page, "/workflows/new");
  await page.getByLabel("Titel", { exact: true }).fill("Archiv Eingang");
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
  // The list appears only when more than one account is usable.
  const accounts = page.getByLabel("Dienstkonto", { exact: true });
  if ((await accounts.count()) > 0) {
    await accounts.selectOption("svc-flow-office");
  }
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  await page.getByRole("button", { name: "Auslöser einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Dokument hinzugefügt", exact: true }).click();
  await closeSettings(page);
  await page.getByRole("button", { name: "Schritt nach Dokument hinzugefügt einfügen" }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: "Dokument lesen", exact: true }).click();
  await closeSettings(page);

  // The step reads the document number the trigger brings.
  await page.getByRole("button", { name: "Aktionen für Dokument lesen" }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  const read = page.getByRole("form", { name: "Einstellungen für Dokument lesen" });
  await read.getByRole("button", { name: "Wert für „Dokument“ wählen …" }).click();
  await read.getByRole("button", { name: "Dokumentnummer (Beispiel: 88)" }).click();
  let saved = savedWith(page, (t) => t[0]?.type === "paperless/document_added@1", "archiv-eingang");
  await read.getByRole("button", { name: "Übernehmen" }).click();
  await saved;

  const replace = async (): Promise<void> => {
    await page.getByRole("button", { name: "Aktionen für Dokument hinzugefügt" }).click();
    await page.getByRole("menuitem", { name: "Auslöser ersetzen …" }).click();
    await page.getByRole("dialog", { name: "Auslöser „Dokument hinzugefügt“ ersetzen: neuen Auslöser wählen" }).getByRole("button", { name: "Zeitplan", exact: true }).click();
  };
  const question = page.getByRole("dialog", { name: "Auslöser „Dokument hinzugefügt“ durch „Zeitplan“ ersetzen?" });
  const finding = page.getByText("Der Schritt „Dokument lesen“ verwendet einen Wert („Dokumentnummer aus dem Auslöser“), den es im Ablauf nicht mehr gibt.");

  // Asked first; cancelled, nothing changes.
  await replace();
  await expect(question).toContainText("1 Schritt verwendet einen Wert, den „Zeitplan“ nicht liefert (z. B. „Dokumentnummer“).");
  await expect(question.getByRole("button", { name: "Abbrechen" })).toBeFocused();
  await question.getByRole("button", { name: "Abbrechen" }).click();
  await expect(question).toBeHidden();
  await expect(page.getByRole("button", { name: "Aktionen für Dokument hinzugefügt" })).toBeVisible();
  await expect(finding).toBeHidden();

  // Confirmed: the step's read is named in the problem list.
  saved = savedWith(page, (t) => t[0]?.type === "schedule/cron@1", "archiv-eingang");
  await replace();
  await question.getByRole("button", { name: "Ersetzen" }).click();
  await saved;
  await expect(page.getByRole("button", { name: "Aktionen für Zeitplan" })).toBeVisible();
  await expect(finding).toBeVisible();

  // Undo brings the trigger back, the finding goes, and that is saved.
  saved = savedWith(page, (t) => t[0]?.type === "paperless/document_added@1", "archiv-eingang");
  await page.keyboard.press("Control+z");
  await saved;
  await expect(page.getByRole("button", { name: "Aktionen für Dokument hinzugefügt" })).toBeVisible();
  await expect(finding).toBeHidden();

  await page.reload();
  await expect(page.getByRole("button", { name: "Aktionen für Dokument hinzugefügt" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Aktionen für Zeitplan" })).toHaveCount(0);
  await expect(finding).toBeHidden();
});
