// A workflow with a model step from the draft to the active version in the
// console alone (issue 262, ADR 0083) against the stand-in API of e2e/server.py
// (e2e/submission_stand_in.py): Anna submits her draft "einordnung"; Ben sees
// on the review page that the test-set run is missing, "Freigeben" stays shut
// and says why; Anna comes from the editor to the page and starts the run; the
// page follows it to its result; the first run fails one case, which is
// listed; the second passes; Ben approves as the reviewer and Dana for the
// data owner, as level H asks for, and she activates the version.
import { expect, test, type Browser, type Page } from "@playwright/test";

async function signIn(browser: Browser, who: string, path: string): Promise<Page> {
  const context = await browser.newContext({ locale: "de-DE", viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  await page.goto("/workflows");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: who }).click();
  await expect(page.getByRole("heading", { level: 1, name: "Abläufe" })).toBeVisible();
  // The first token after the start may be refused while the signing keys are fetched (issue 227).
  await expect.poll(async () => (await page.request.get("/api/v1/me/tasks")).status(), { timeout: 70000 }).toBe(200);
  await page.goto(path);
  return page;
}

test("a workflow with a model step goes from the draft to the active version in the browser", async ({ browser }) => {
  test.setTimeout(180000);
  const anna = await signIn(browser, "Anna Albrecht", "/workflows/einordnung/edit");
  await anna.getByRole("button", { name: "Zur Prüfung einreichen" }).click();
  await anna.getByRole("dialog").getByRole("button", { name: "Einreichen" }).click();
  await expect(anna.getByText(/^Eingereicht\. Wartet auf Prüfung/)).toBeVisible();

  // Ben reads what is missing before he clicks; he may not start the run.
  const ben = await signIn(browser, "Ben Berger", "/tasks");
  await ben.getByRole("link", { name: /Version von „einordnung“ freigeben/ }).click();
  const seen = ben.getByRole("article", { name: "Prüfsatz-Lauf des Modells" });
  await expect(seen).toContainText("Der Prüfsatz-Lauf fehlt noch. Er befragt das Modell mit allen 2 Prüffällen");
  await expect(seen).toContainText("Starten kann ihn, wer den Ablauf bearbeiten darf");
  await expect(seen.getByRole("button")).toHaveCount(0);
  await expect(ben.getByRole("button", { name: "Freigeben" })).toBeDisabled();
  await expect(ben.getByText("Freigeben geht erst, wenn der Prüfsatz-Lauf des Modells bestanden ist.")).toBeVisible();

  // Anna starts it; the page follows the run to its result by itself.
  await anna.getByRole("link", { name: "Zur Prüfseite" }).click();
  const run = anna.getByRole("article", { name: "Prüfsatz-Lauf des Modells" });
  await run.getByRole("button", { name: "Prüfsatz-Lauf starten" }).click();
  await expect(run).toContainText(/wartet darauf|Der Prüfsatz-Lauf läuft/);
  await expect(run.getByRole("button")).toHaveCount(0);
  await expect(run).toContainText("Nicht bestanden am", { timeout: 15000 });
  await expect(run.getByRole("list", { name: "Durchgefallene Prüffälle" }).getByRole("listitem")).toHaveCount(1);
  await expect(run).toContainText("Anfrage einordnen, Fall 2: frage");
  await expect(run).toContainText("Ein verlangter Text fehlt in der Antwort.");
  await run.getByRole("button", { name: "Prüfsatz-Lauf noch einmal starten" }).click();
  await expect(run).toContainText("Bestanden am", { timeout: 15000 });

  await ben.reload();
  await expect(ben.getByRole("button", { name: "Freigeben" })).toBeEnabled();
  await ben.getByRole("button", { name: "Freigeben" }).click();
  await ben.getByRole("dialog").getByRole("button", { name: "Freigeben" }).click();
  await expect(ben.getByRole("button", { name: "Freigeben" })).toHaveCount(0);

  const dana = await signIn(browser, "Dana", "/tasks");
  await dana.getByRole("link", { name: /Version von „einordnung“ freigeben \(Datenverantwortung\)/ }).click();
  await dana.getByRole("button", { name: "Freigeben" }).click();
  await dana.getByRole("dialog").getByRole("button", { name: "Freigeben" }).click();
  await expect(dana.getByRole("status").first()).toContainText("Geprüft, aber noch nicht aktiv");
  await dana.getByRole("button", { name: "Jetzt aktivieren" }).click();
  await dana.getByRole("dialog").getByRole("button", { name: "Jetzt aktivieren" }).click();
  await expect(dana.getByRole("status").first()).toContainText("Aktiv seit");
});
