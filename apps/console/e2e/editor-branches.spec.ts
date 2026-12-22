// If/else in the browser: Anna builds "Ist die Datei ein PDF? Dann den Text
// lesen, sonst mit Fehler beenden". The PDF lane rejoins the main line only
// at a later step: she drags the end of the lane onto that place, and the
// step it skips moves into "Sonst", which then ends the run with an error.
// Every change is saved; after a reload the stored draft has that shape. The
// API behind the gateway is the stand-in of e2e/server.py.
import { expect, test, type Page, type Response } from "@playwright/test";

async function signIn(page: Page, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: "Anna Albrecht" }).click();
}

type Step = { readonly id: string; readonly type: string; readonly [key: string]: unknown };
type Steps = readonly Step[];

function stepsOf(definition: string | undefined): Steps {
  const parsed = JSON.parse(definition ?? "{}") as { spec?: { steps?: Steps } };
  return parsed.spec?.steps ?? [];
}

/** Waits for the save of the draft whose steps satisfy the test. */
async function savedWith(page: Page, wanted: (steps: Steps) => boolean): Promise<void> {
  await page.waitForResponse((r) => {
    if (r.request().method() !== "PUT" || !/\/workflows\/[^/]+\/draft$/.test(r.url()) || r.status() !== 200) {
      return false;
    }
    const body = JSON.parse(r.request().postData() ?? "{}") as { definition?: string };
    return wanted(stepsOf(body.definition));
  });
}

/** Picks a block in the block choice of an insert point. */
async function insertAt(page: Page, point: string, block: string): Promise<void> {
  await page.getByRole("button", { name: point }).click();
  await page.getByRole("dialog", { name: "Baustein wählen" }).getByRole("button", { name: block, exact: true }).click();
}

const PDF = "${trigger.data.content_type == 'application/pdf'}";

test("Anna lets the PDF lane of an if/else rejoin later by drag and drop", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await signIn(page, "/workflows/new");
  await page.getByLabel("Titel").fill("PDF-Eingang");
  await page.getByLabel("Ordner").selectOption("/finanzen");
  await page.getByRole("button", { name: "Ablauf anlegen" }).click();

  await insertAt(page, "Auslöser einfügen", "Von Hand starten");

  // A new branch comes with "Wenn" and "Sonst"; its settings ask for the condition.
  let saved = savedWith(page, (s) => s[0]?.type === "switch@1" && Array.isArray(s[0].default));
  await insertAt(page, "Schritt nach Von Hand starten einfügen", "Verzweigung");
  await saved;
  const lanes = page.locator(".flow-editor-lane-name");
  await expect(lanes.filter({ hasText: "Fall 1: Bedingung fehlt" })).toBeVisible();
  await expect(lanes.filter({ hasText: /^Sonst$/ })).toBeVisible();
  const settings = page.locator(".flow-editor-side");
  await settings.getByRole("button", { name: "Als Text bearbeiten" }).click();
  await settings.getByLabel("Bedingung als Text").fill(PDF);
  saved = savedWith(page, (s) => (s[0]?.cases as { when: string }[] | undefined)?.[0]?.when === PDF);
  await settings.getByRole("button", { name: "Übernehmen" }).click();
  await saved;

  // "PDF-Text lesen" in the case; after the branch "Benachrichtigen", then "Zwischenergebnis ablegen".
  saved = savedWith(page, (s) => ((s[0]?.cases as { steps: Steps }[] | undefined)?.[0]?.steps.length ?? 0) === 1);
  await insertAt(page, "Schritt am Anfang von Zweig 1 in Verzweigung einfügen", "PDF-Text lesen");
  await saved;
  saved = savedWith(page, (s) => s.length === 2);
  await insertAt(page, "Schritt nach Verzweigung einfügen", "Benachrichtigen");
  await saved;
  saved = savedWith(page, (s) => s.length === 3);
  await insertAt(page, "Schritt nach Benachrichtigen einfügen", "Zwischenergebnis ablegen");
  await saved;

  // Every way ends visibly: the main line with its end.
  await expect(page.locator(".flow-editor-end")).toHaveText("Ende · erfolgreich");

  // The end of the PDF lane is dragged onto the place after "Benachrichtigen":
  // the lane rejoins there, and "Benachrichtigen" runs only in "Sonst".
  const caseEnd = page.locator('[data-focus="lane-end:/spec/steps/0/cases/0/steps"]');
  saved = savedWith(page, (s) => s.length === 2 && ((s[0]?.default as Steps | undefined)?.[0]?.type ?? "") === "notify@1");
  await caseEnd.dragTo(page.locator('[data-focus="point:/spec/steps:2"]'));
  await saved;
  await expect(page.getByRole("status").filter({ hasText: "läuft jetzt nur noch" })).toHaveText("„Benachrichtigen“ läuft jetzt nur noch im Zweig „Sonst“.");

  // "Sonst" ends the run with an error, through the menu at its end.
  saved = savedWith(page, (s) => ((s[0]?.default as Steps | undefined)?.at(-1)?.type ?? "") === "end@1");
  await page.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" }).click();
  await page.getByRole("menuitem", { name: "Ablauf hier mit Fehler beenden" }).click();
  await saved;
  await expect(page.locator(".flow-editor-step[data-end='failed']")).toContainText("Ablauf endet mit Fehler");
  // An ended lane has no end to drag any more, and the PDF lane cannot skip
  // steps that "Sonst" would then never run.
  await expect(page.getByRole("button", { name: "Wie geht es nach Zweig „Sonst“ weiter?" })).toHaveCount(0);

  // The stored draft has that shape after a reload.
  const loaded = page.waitForResponse((r: Response) => r.request().method() === "GET" && /\/workflows\/[^/]+\/draft$/.test(r.url()) && r.status() === 200);
  await page.reload();
  const stored = (await (await loaded).json()) as { definition: string };
  const steps = stepsOf(stored.definition);
  expect(steps.map((s) => s.type)).toEqual(["switch@1", "artifact.put@1"]);
  const branch = steps[0] as Step & { cases: { when: string; steps: Steps }[]; default: Steps };
  expect(branch.cases).toHaveLength(1);
  expect(branch.cases[0]?.when).toBe(PDF);
  expect(branch.cases[0]?.steps.map((s) => s.type)).toEqual(["docs/pdf_text@1"]);
  expect(branch.default.map((s) => s.type)).toEqual(["notify@1", "end@1"]);
  expect(branch.default[1]).toMatchObject({ type: "end@1", outcome: "failed" });
  await expect(page.locator(".flow-editor-step[data-end='failed']")).toContainText("Ablauf endet mit Fehler");
  await expect(page.locator(".flow-editor-end")).toHaveText("Ende · erfolgreich");
});
