// RA1, RA2 and RA3 built in the browser with the catalogue and the generated
// forms only (FLO-05-A2, A5, A6; ADR 0168): no "Erweitert", no text view.
// RA1 form → approval → filing in K1; RA2 event of K1 → read in K1 → write
// to K2; RA3 schedule → read → notification. The stand-in API of
// e2e/server.py serves flow-api's catalogue (test/fixtures/catalogue.json)
// and checks every save with flow-api's own validation; the last save of each
// workflow must have no finding. One successful run of each is proven on the
// system test landscape (joint tickets), not here.
import { expect, test, type Locator, type Page } from "@playwright/test";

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

async function create(page: Page, title: string): Promise<void> {
  // From the library, as an author starts a new workflow.
  await signIn(page, "/workflows");
  await page.getByRole("link", { name: "Neuer Ablauf" }).click();
  await page.getByLabel("Titel", { exact: true }).fill(title);
  await page.getByLabel("Ordner", { exact: true }).selectOption("/personal");
  // Started by itself or waiting for a decision: under a service account.
  await page.getByRole("radio", { name: /Ein Dienstkonto/ }).check();
  // The list appears only when more than one account is usable.
  const accounts = page.getByLabel("Dienstkonto", { exact: true });
  if ((await accounts.count()) > 0) {
    await accounts.selectOption("svc-flow-office");
  }
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();
}

async function insert(page: Page, point: string, block: string): Promise<void> {
  await page.getByRole("button", { name: point }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: block, exact: true }).click();
  await closeSettings(page);
}

async function settings(page: Page, step: string): Promise<Locator> {
  await page.getByRole("button", { name: `Aktionen für ${step}` }).click();
  await page.getByRole("menuitem", { name: "Einstellungen …" }).click();
  return page.getByRole("form", { name: `Einstellungen für ${step}` });
}

/** Applies the form and returns the findings of flow-api's check of the save. */
async function apply(page: Page, form: Locator, workflow: string): Promise<string[]> {
  const saved = page.waitForResponse((r) => r.request().method() === "PUT" && r.url().endsWith(`/workflows/${workflow}/draft`));
  await form.getByRole("button", { name: "Übernehmen" }).click();
  const answer = await saved;
  expect(answer.status()).toBe(200);
  return ((await answer.json()) as { test_issues: string[] }).test_issues;
}

async function pick(form: Locator, button: string, value: string): Promise<void> {
  await form.getByRole("button", { name: button }).click();
  await form.getByRole("button", { name: value }).click();
}

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
});

test.afterEach(async ({ page }) => {
  // Built with the forms alone: the text view was never opened and no finding is left.
  await expect(page.locator(".flow-source")).toHaveCount(0);
  await expect(page.getByRole("region", { name: /Probleme/ })).toHaveCount(0);
});

test("RA1: form, approval and filing in K1, built with forms only", async ({ page }) => {
  await create(page, "Antrag RA1");
  await insert(page, "Auslöser einfügen", "Formular");
  await insert(page, "Schritt nach Formular einfügen", "Freigabe");
  await insert(page, "Schritt nach Freigabe einfügen", "Dokument ablegen");

  const approval = await settings(page, "Freigabe");
  await approval.getByLabel("Art von „Wer entscheidet“", { exact: true }).selectOption({ label: "Gruppe" });
  await approval.getByRole("combobox", { name: "Wer entscheidet", exact: true }).fill("flow-reviewer");
  await apply(page, approval, "antrag-ra1");

  const filing = await settings(page, "Dokument ablegen");
  await filing.getByRole("textbox", { name: "Titel" }).fill("Genehmigter Antrag");
  await filing.getByRole("textbox", { name: "Inhalt" }).fill("Der Antrag wurde genehmigt.");
  expect(await apply(page, filing, "antrag-ra1")).toEqual([]);
});

test("RA2: an event of K1, a read in K1 and a write to K2 with the value picker", async ({ page }) => {
  await create(page, "Archiv RA2");
  await insert(page, "Auslöser einfügen", "Dokument hinzugefügt");
  await insert(page, "Schritt nach Dokument hinzugefügt einfügen", "Dokument lesen");
  await insert(page, "Schritt nach Dokument lesen einfügen", "Eintrag speichern");

  const read = await settings(page, "Dokument lesen");
  await pick(read, "Wert für „Dokument“ wählen …", "Dokumentnummer (Beispiel: 88)");
  await expect(read.getByRole("textbox", { name: "Dokument" })).toHaveValue("Dokumentnummer");
  await apply(page, read, "archiv-ra2");

  const store = await settings(page, "Eintrag speichern");
  await store.getByRole("textbox", { name: "Sammlung" }).fill("archiv");
  await store.getByRole("textbox", { name: "Text" }).fill("Neu im Archiv:");
  await pick(store, "Wert in „Text“ einfügen …", "Titel (Beispiel: Angebot 2026-114)");
  await expect(store.getByRole("textbox", { name: "Text" })).toHaveValue("Neu im Archiv: ${trigger.data.title}");
  await expect(store.getByText("So sieht es mit Beispielwerten aus: Neu im Archiv: Angebot 2026-114")).toBeVisible();
  expect(await apply(page, store, "archiv-ra2")).toEqual([]);
});

test("RA3: weekdays 08:00 Europe/Berlin, a read and a notification", async ({ page }) => {
  await create(page, "Bericht RA3");
  await insert(page, "Auslöser einfügen", "Zeitplan");
  await insert(page, "Schritt nach Zeitplan einfügen", "Dokument lesen");
  await insert(page, "Schritt nach Dokument lesen einfügen", "Benachrichtigen");

  const schedule = await settings(page, "Zeitplan");
  await schedule.getByLabel("Wiederholung", { exact: true }).selectOption({ label: "werktags (Montag bis Freitag)" });
  await schedule.getByLabel("Uhrzeit", { exact: true }).fill("08:00");
  await schedule.getByRole("combobox", { name: "Zeitzone" }).fill("Europe/Berlin");
  await apply(page, schedule, "bericht-ra3");

  const read = await settings(page, "Dokument lesen");
  await read.getByRole("textbox", { name: "Dokument" }).fill("88");
  await apply(page, read, "bericht-ra3");

  const notify = await settings(page, "Benachrichtigen");
  await notify.getByLabel("Art von „Empfänger“", { exact: true }).selectOption({ label: "Gruppe" });
  await notify.getByRole("combobox", { name: "Empfänger", exact: true }).fill("office");
  await notify.getByRole("textbox", { name: "Nachricht" }).fill("Der Wochenbericht liegt bereit.");
  expect(await apply(page, notify, "bericht-ra3")).toEqual([]);

  // Reopened, the schedule form shows the rule it wrote.
  await page.reload();
  const again = await settings(page, "Zeitplan");
  await expect(again.getByLabel("Wiederholung", { exact: true })).toHaveValue("weekdays");
  await expect(again.getByLabel("Uhrzeit", { exact: true })).toHaveValue("08:00");
});
