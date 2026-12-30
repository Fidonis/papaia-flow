// The test run of a workflow (FLO-06; ADR 0179, ADR 0180) against the
// stand-ins of e2e/server.py: Anna starts the test run of "antrag-probe", the
// silent sign-in at flow-engine needs no second prompt, the reading step
// "lesen" is read in the target as Anna on a worker and shows its real
// output, and the writing step "ablegen" is only shown: the target files
// nothing.
import { expect, test, type Page } from "@playwright/test";

async function signIn(page: Page, person: string, path: string): Promise<void> {
  await page.goto(path);
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByRole("button", { name: person }).click();
}

async function seen(page: Page): Promise<{ calls: { action: string; sub?: string; aud?: string }[]; documents: number }> {
  return page.evaluate(async () => (await fetch("/api/v1/test/paperless", { credentials: "same-origin" })).json());
}

test("a reading step of the test run is read in Anna's name and nothing is filed", async ({ page }) => {
  await signIn(page, "Anna Albrecht", "/workflows/antrag-probe/test");
  await page.getByLabel("Beispieleingabe (JSON-Objekt)", { exact: true }).fill('{"nummer": "R-7"}');
  await page.getByRole("button", { name: "Probelauf starten" }).click();
  const table = page.getByRole("table");
  await expect(table).toBeVisible();
  const lesen = table.getByRole("row").filter({ hasText: "lesen" });
  await expect(lesen).toContainText("Gelesen in Ihrem Namen");
  await expect(lesen).toContainText("Antrag R-7");
  const ablegen = table.getByRole("row").filter({ hasText: "ablegen" });
  await expect(ablegen).toContainText("Nicht ausgeführt");
  await expect(ablegen).toContainText("Würde senden:");
  const target = await seen(page);
  expect(target.calls).toEqual([{ action: "search", sub: "u-anna", aud: "mcp-paperless" }]);
  expect(target.documents).toBe(0);
});

test("a failed read names the reason in plain words and stops the test run", async ({ page }) => {
  await signIn(page, "Anna Albrecht", "/workflows/antrag-probe/test");
  await page.getByLabel("Beispieleingabe (JSON-Objekt)", { exact: true }).fill('{"nummer": "R-0"}');
  await page.getByRole("button", { name: "Probelauf starten" }).click();
  const lesen = page.getByRole("table").getByRole("row").filter({ hasText: "lesen" });
  await expect(lesen).toContainText("Das Zielsystem hat keine Daten geliefert.");
  await expect(lesen).not.toContainText("FLOW-TRIAL-READ-FAILED");
  expect((await seen(page)).documents).toBe(0);
});
